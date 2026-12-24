import { useState } from "react";
import { AlertCircle, CheckCircle2, RefreshCw, XCircle } from "lucide-react";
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
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <h1 style={{ fontSize: "1.2rem" }}>Orders &amp; Lifecycle Timeline</h1>
          <p className="hint">
            Simulated lifecycle only. Cancellation is allowed strictly before PREPARING.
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
          <p>No simulated orders placed yet.</p>
          <p className="hint">Preview and confirm a cart to see its lifecycle timeline here.</p>
        </div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
        {orders.map((rawOrder) => {
          const order = liveByOrderId[rawOrder.order_id] ?? rawOrder;
          const isLive = Boolean(connectedIds[order.order_id]);
          const isTerminal = order.status === "DELIVERED" || order.status === "CANCELLED";
          return (
          <article key={order.order_id} className="card">
            <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}>
              <div>
                <h2 style={{ fontSize: "1.05rem" }} className="nums">
                  {order.order_number}
                </h2>
                <p className="hint">
                  {order.restaurant.name} · {order.restaurant.city} ·{" "}
                  {new Date(order.placed_at).toLocaleString()}
                </p>
              </div>
              <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }} aria-live="polite">
                {isLive && !isTerminal && (
                  <span className="badge badge-brand">Live</span>
                )}
                <span
                  className={`badge ${
                    order.status === "CANCELLED"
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

            <div>
              <h3 style={{ fontSize: "0.85rem", color: "var(--text-muted)", marginBlockEnd: "0.35rem" }}>
                Status timeline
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

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
              <span className="hint">{order.simulation_notice}</span>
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
            </div>
          </article>
          );
        })}
      </div>
    </section>
  );
}
