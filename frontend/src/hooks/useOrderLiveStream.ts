import { useEffect, useRef, useState } from "react";
import { streamOrderEvents } from "../api/sse";
import type { OrderDetail, OrderEventEntry, OrderSseEventPayload } from "../types/api";

const TERMINAL_STATUSES = new Set(["DELIVERED", "CANCELLED"]);

export function mergeOrderSnapshot(
  prev: OrderDetail | null,
  incoming: OrderDetail,
): OrderDetail {
  if (!prev || prev.order_id !== incoming.order_id) {
    return incoming;
  }
  const bySeq = new Map<number, OrderEventEntry>();
  for (const ev of prev.events) bySeq.set(ev.sequence, ev);
  for (const ev of incoming.events) bySeq.set(ev.sequence, ev);
  const events = Array.from(bySeq.values()).sort((a, b) => a.sequence - b.sequence);
  return {
    ...incoming,
    events,
  };
}

export function applyOrderEvent(
  prev: OrderDetail,
  ev: OrderSseEventPayload,
): OrderDetail {
  if (prev.order_id !== ev.order_id) return prev;
  const bySeq = new Map<number, OrderEventEntry>();
  for (const existing of prev.events) bySeq.set(existing.sequence, existing);
  bySeq.set(ev.sequence, {
    sequence: ev.sequence,
    from_status: ev.from_status,
    to_status: ev.to_status,
    actor_type: ev.actor_type,
    reason: ev.reason,
    occurred_at: ev.occurred_at,
  });
  const events = Array.from(bySeq.values()).sort((a, b) => a.sequence - b.sequence);
  const latest = events[events.length - 1];
  const latestStatus = latest ? latest.to_status : ev.status;
  return {
    ...prev,
    status: latestStatus,
    cancellable: ev.cancellable && (latestStatus === "PLACED" || latestStatus === "ACCEPTED"),
    events,
  };
}

/**
 * Subscribe to live order lifecycle SSE updates for active non-terminal orders.
 * Reconnects automatically with `Last-Event-ID` on `resync` or transient drops.
 */
export function useOrderLiveStream(
  orders: OrderDetail[],
  enabled: boolean,
): {
  liveByOrderId: Record<string, OrderDetail>;
  connectedIds: Record<string, boolean>;
} {
  const [liveByOrderId, setLiveByOrderId] = useState<Record<string, OrderDetail>>({});
  const [connectedIds, setConnectedIds] = useState<Record<string, boolean>>({});
  const ordersRef = useRef<OrderDetail[]>(orders);
  ordersRef.current = orders;

  // Build stable key of active non-terminal order IDs to avoid tearing down SSE on status updates.
  const activeKey = orders
    .filter((o) => {
      const latest = liveByOrderId[o.order_id] ?? o;
      return !TERMINAL_STATUSES.has(latest.status);
    })
    .map((o) => o.order_id)
    .sort()
    .join(",");

  useEffect(() => {
    if (!enabled || !activeKey) {
      setConnectedIds({});
      return;
    }

    const activeIds = activeKey.split(",").filter(Boolean);
    const controllers: AbortController[] = [];
    let cancelled = false;

    for (const orderId of activeIds) {
      const initial = ordersRef.current.find((o) => o.order_id === orderId);
      let lastSeq = initial?.events.length
        ? Math.max(...initial.events.map((e) => e.sequence))
        : 0;

      const controller = new AbortController();
      controllers.push(controller);

      const runLoop = async () => {
        let backoffMs = 500;
        while (!cancelled && !controller.signal.aborted) {
          let terminalReached = false;
          try {
            setConnectedIds((prev) => ({ ...prev, [orderId]: true }));
            await streamOrderEvents(orderId, {
              afterSequence: lastSeq,
              signal: controller.signal,
              onFrame: (frame) => {
                if (cancelled) return;
                const frameId = frame.id ? Number.parseInt(frame.id, 10) : NaN;
                if (Number.isFinite(frameId) && frameId > lastSeq) {
                  lastSeq = frameId;
                }
                if (frame.event === "order_snapshot") {
                  const snap = frame.data as OrderDetail;
                  if (snap?.events?.length) {
                    const maxS = Math.max(...snap.events.map((e) => e.sequence));
                    if (maxS > lastSeq) lastSeq = maxS;
                  }
                  setLiveByOrderId((prev) => ({
                    ...prev,
                    [orderId]: mergeOrderSnapshot(prev[orderId] ?? null, snap),
                  }));
                } else if (frame.event === "order_event") {
                  const ev = frame.data as OrderSseEventPayload;
                  if (ev.sequence > lastSeq) lastSeq = ev.sequence;
                  setLiveByOrderId((prev) => {
                    const base = prev[orderId] ?? ordersRef.current.find((o) => o.order_id === orderId);
                    if (!base) return prev;
                    return {
                      ...prev,
                      [orderId]: applyOrderEvent(base, ev),
                    };
                  });
                } else if (frame.event === "terminal") {
                  const data = frame.data as { status?: string; final_sequence?: number };
                  if (typeof data.final_sequence === "number" && data.final_sequence > lastSeq) {
                    lastSeq = data.final_sequence;
                  }
                  setLiveByOrderId((prev) => {
                    const base = prev[orderId] ?? ordersRef.current.find((o) => o.order_id === orderId);
                    if (!base) return prev;
                    return {
                      ...prev,
                      [orderId]: {
                        ...base,
                        status: data.status ?? base.status,
                        cancellable: false,
                      },
                    };
                  });
                  terminalReached = true;
                }
              },
            });
            backoffMs = 500;
            if (terminalReached) {
              break;
            }
          } catch (err) {
            if (controller.signal.aborted || (err instanceof DOMException && err.name === "AbortError")) {
              break;
            }
            setConnectedIds((prev) => ({ ...prev, [orderId]: false }));
            await new Promise((resolve) => setTimeout(resolve, backoffMs));
            backoffMs = Math.min(5000, backoffMs * 2);
          } finally {
            if (terminalReached || controller.signal.aborted) {
              setConnectedIds((prev) => ({ ...prev, [orderId]: false }));
            }
          }
        }
      };

      void runLoop();
    }

    return () => {
      cancelled = true;
      for (const c of controllers) c.abort();
    };
  }, [enabled, activeKey]);

  return { liveByOrderId, connectedIds };
}
