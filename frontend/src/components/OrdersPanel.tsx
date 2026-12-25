import { useState } from "react";
import { AlertCircle, CheckCircle2, ReceiptText, RefreshCw, XCircle } from "lucide-react";
import type { OrderDetail } from "../types/api";

interface OrdersPanelProps {
  orders: OrderDetail[];
  liveByOrderId?: Record<string, OrderDetail>;
  connectedIds?: Record<string, boolean>;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
  onCancelOrder: (orderId: string) => Promise<void>;
}

const LIFECYCLE_STEPS = [
  { key: "PLACED", label: "Placed" },
  { key: "ACCEPTED", label: "Accepted" },
  { key: "PREPARING", label: "Preparing" },
  { key: "OUT_FOR_DELIVERY", label: "On the way" },
  { key: "DELIVERED", label: "Delivered" },
] as const;

export function OrdersPanel({
  orders,
  liveByOrderId = {},
  connectedIds = {},
  loading,
  error,
  onRefresh,
  onCancelOrder,
}: OrdersPanelProps) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function handleCancel(orderId: string) {
    setActionError(null);
    setBusyId(orderId);
    try {
      await onCancelOrder(orderId);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Could not cancel order.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section className="panel-scroll" aria-label="Order history and timeline">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: "0.75rem", flexWrap: "wrap" }}>
        <div>
          <h1 style={{ fontSize: "1.3rem" }}>Orders &amp; Lifecycle Timeline</h1>
          <p className="hint">
            Live SSE simulated lifecycle. Cancellation is allowed strictly before PREPARING.
          </p>
        </div>
        <button type="button" className="btn btn-sm" onClick={onRefresh}>
          <RefreshCw aria-hidden="true" size={14} />
          <span>Refresh</span>
        </button>
      </div>

      {(error || actionError) && (
        <div className="banner banner-error" role="alert">
          <AlertCircle aria-hidden="true" size={18} />
          <span>{actionError ?? error}</span>
        </div>
      )}

      {loading && <p className="hint">Loading orders…</p>}

      {!loading && orders.length === 0 && (
        <div className="empty-state">
          <ReceiptText aria-hidden="true" size={26} style={{ opacity: 0.65 }} />
          <strong style={{ color: "var(--text)", fontSize: "0.92rem" }}>
            No simulated orders placed yet
          </strong>
          <p className="hint">Preview and confirm a cart to track its lifecycle timeline here.</p>
        </div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
        {orders.map((rawOrder) => {
          const order = liveByOrderId[rawOrder.order_id] ?? rawOrder;
          const isLive = Boolean(connectedIds[order.order_id]);
          const isCancelled = order.status === "CANCELLED";
          const isTerminal = order.status === "DELIVERED" || isCancelled;
          const activeIdx = LIFECYCLE_STEPS.findIndex((s) => s.key === order.status);

          return (
            <article key={order.order_id} className="card">
              <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
                <div>
                  <h2 style={{ fontSize: "1.06rem" }} className="nums">
                    {order.order_number}
                  </h2>
                  <p className="hint">
                    {order.restaurant.name} · {order.restaurant.city} ·{" "}
                    {new Date(order.placed_at).toLocaleString()}
                  </p>
                </div>
                <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }} aria-live="polite">
                  {isLive && !isTerminal && (
                    <span className="badge badge-brand">
                      <span className="live-dot" aria-hidden="true" />
                      Live
                    </span>
                  )}
                  <span
                    className={`badge ${
                      isCancelled
                        ? "badge-danger"
                        : order.status === "DELIVERED"
                          ? "badge-brand"
                          : "badge-accent"
                    }`}
                  >
                    {order.status}
                  </span>
                </div>
              </div>

              {!isCancelled ? (
                <ol className="order-stepper" aria-label="Order progress">
                  {LIFECYCLE_STEPS.map((step, idx) => {
                    const cls =
                      activeIdx >= 0 && idx < activeIdx
                        ? "order-step order-step-done"
                        : idx === activeIdx
                          ? order.status === "DELIVERED"
                            ? "order-step order-step-done"
                            : "order-step order-step-current"
                          : "order-step";
                    return (
                      <li key={step.key} className={cls}>
                        <div className="order-step-bar" aria-hidden="true" />
                        <span>{step.label}</span>
                      </li>
                    );
                  })}
                </ol>
              ) : (
                <div className="banner banner-error" style={{ padding: "0.45rem 0.7rem" }}>
                  <XCircle aria-hidden="true" size={15} />
                  <span>This simulated order was cancelled.</span>
                </div>
              )}

              <div className="receipt-box">
                <div className="summary-lines nums">
                  {order.items.map((item) => (
                    <span key={item.dish_id} style={{ display: "contents" }}>
                      <span>
                        {item.quantity}x {item.name}
                      </span>
                      <span>₹{item.line_total_inr.toFixed(2)}</span>
                    </span>
                  ))}
                  <span className="summary-total">Total</span>
                  <span className="summary-total">₹{order.pricing.total_inr.toFixed(2)}</span>
                </div>
              </div>

              <div>
                <h3 style={{ fontSize: "0.78rem", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--text-faint)", marginBlockEnd: "0.4rem" }}>
                  Event timeline
                </h3>
                <ol className="timeline">
                  {order.events.map((ev) => (
                    <li key={ev.sequence}>
                      {ev.to_status === "CANCELLED" ? (
                        <XCircle aria-hidden="true" size={14} color="var(--danger)" />
                      ) : (
                        <CheckCircle2 aria-hidden="true" size={14} color="var(--brand)" />
                      )}
                      <strong>{ev.to_status}</strong>
                      <span className="hint nums">
                        {new Date(ev.occurred_at).toLocaleTimeString()}
                      </span>
                    </li>
                  ))}
                </ol>
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem", paddingTop: "0.25rem", borderTop: "1px solid var(--surface-muted)" }}>
                <span className="hint" style={{ fontSize: "0.76rem" }}>
                  {order.simulation_notice}
                </span>
                {order.status === "DELIVERED" ? (
                  <span className="badge">Delivered</span>
                ) : (
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    disabled={!order.cancellable || busyId === order.order_id}
                    onClick={() => void handleCancel(order.order_id)}
                  >
                    {busyId === order.order_id
                      ? "Cancelling…"
                      : order.cancellable
                        ? "Cancel order"
                        : "Cannot cancel"}
                  </button>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
