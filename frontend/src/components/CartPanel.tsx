import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Minus,
  Plus,
  ShieldCheck,
  ShoppingBag,
  Trash2,
} from "lucide-react";
import type {
  CartSnapshot,
  HighValueApprovalResponse,
  PreviewOrderResponse,
} from "../types/api";

interface CartPanelProps {
  cart: CartSnapshot | undefined;
  loading: boolean;
  preview: PreviewOrderResponse | null;
  hvApproval: HighValueApprovalResponse | null;
  busyAction: string | null;
  error: string | null;
  onUpdateQty: (dishId: string, quantity: number) => Promise<void>;
  onRemoveItem: (dishId: string) => Promise<void>;
  onClearCart: () => Promise<void>;
  onPreview: () => Promise<void>;
  onApproveHighValue: () => Promise<void>;
  onPlaceOrder: () => Promise<void>;
}

export function CartPanel({
  cart,
  loading,
  preview,
  hvApproval,
  busyAction,
  error,
  onUpdateQty,
  onRemoveItem,
  onClearCart,
  onPreview,
  onApproveHighValue,
  onPlaceOrder,
}: CartPanelProps) {
  const items = cart?.items ?? [];
  const hasItems = items.length > 0;
  const isStale = Boolean(preview && cart && preview.cart_version !== cart.cart_version);
  const needsHv = Boolean(preview?.requires_high_value_approval);
  const hvApproved = Boolean(
    hvApproval &&
      preview &&
      hvApproval.confirmation_id === preview.confirmation_id &&
      hvApproval.status === "HIGH_VALUE_APPROVED",
  );
  const canPlace = Boolean(preview && !isStale && (!needsHv || hvApproved));

  let stateLabel = "Draft Cart";
  let stateClass = "badge";
  if (preview && !isStale) {
    if (needsHv && !hvApproved) {
      stateLabel = "High-Value Approval Required (>₹2,000)";
      stateClass = "badge badge-accent";
    } else if (needsHv && hvApproved) {
      stateLabel = "High-Value Approved";
      stateClass = "badge badge-brand";
    } else {
      stateLabel = "Previewed";
      stateClass = "badge badge-brand";
    }
  } else if (isStale) {
    stateLabel = "Preview Stale";
    stateClass = "badge badge-danger";
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
          <ShoppingBag aria-hidden="true" size={18} />
          <h2 style={{ fontSize: "1.05rem" }}>Live Cart</h2>
        </div>
        <span className={stateClass}>{stateLabel}</span>
      </div>

      {cart && (
        <p className="hint nums">
          Cart v{cart.cart_version} · Diet: <strong>{cart.constraints.effective_diet}</strong>
          {cart.constraints.effective_excluded_allergens.length > 0
            ? ` · No ${cart.constraints.effective_excluded_allergens.join(", ")}`
            : ""}
        </p>
      )}

      {error && (
        <div className="banner banner-error" role="alert">
          <AlertCircle aria-hidden="true" size={17} style={{ flexShrink: 0 }} />
          <span>{error}</span>
        </div>
      )}

      {loading && <p className="hint">Loading authoritative cart…</p>}

      {!loading && !hasItems && (
        <div className="empty-state">
          <ShoppingBag aria-hidden="true" size={24} />
          <p>Your cart is empty.</p>
          <p className="hint">Ask Genie or browse the menu to add eligible dishes.</p>
        </div>
      )}

      {hasItems && cart && (
        <>
          {cart.restaurant && (
            <div
              style={{
                background: "var(--surface-muted)",
                padding: "0.65rem 0.75rem",
                borderRadius: "var(--radius-sm)",
                border: "1px solid var(--border)",
              }}
            >
              <strong>{cart.restaurant.name}</strong>
              <p className="hint">
                {cart.restaurant.cuisine} · {cart.restaurant.city} · {cart.restaurant.open_hours}
              </p>
              {cart.eta && (
                <p className="hint nums" style={{ display: "flex", alignItems: "center", gap: "0.3rem" }}>
                  <Clock aria-hidden="true" size={13} />
                  ETA {cart.eta.estimated_eta_minutes} min (prep {cart.eta.prep_minutes} + travel{" "}
                  {cart.eta.travel_minutes})
                  {cart.eta.using_city_centroid ? " · approx. centroid" : ""}
                </p>
              )}
            </div>
          )}

          <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
            {items.map((item) => (
              <div key={item.dish_id} className="cart-item">
                <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                  <div>
                    <strong>{item.name}</strong>
                    <p className="hint nums">
                      ₹{item.unit_price_inr.toFixed(2)} each · {item.dish_id}
                    </p>
                  </div>
                  <strong className="nums">₹{item.line_total_inr.toFixed(2)}</strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div className="qty-controls">
                    <button
                      type="button"
                      className="btn btn-icon btn-sm"
                      aria-label={`Decrease quantity of ${item.name}`}
                      disabled={busyAction !== null || item.quantity <= 1}
                      onClick={() => void onUpdateQty(item.dish_id, item.quantity - 1)}
                    >
                      <Minus aria-hidden="true" size={14} />
                    </button>
                    <span className="nums" style={{ minWidth: "1.6rem", textAlign: "center" }}>
                      {item.quantity}
                    </span>
                    <button
                      type="button"
                      className="btn btn-icon btn-sm"
                      aria-label={`Increase quantity of ${item.name}`}
                      disabled={busyAction !== null || item.quantity >= 50}
                      onClick={() => void onUpdateQty(item.dish_id, item.quantity + 1)}
                    >
                      <Plus aria-hidden="true" size={14} />
                    </button>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    aria-label={`Remove ${item.name} from cart`}
                    disabled={busyAction !== null}
                    onClick={() => void onRemoveItem(item.dish_id)}
                  >
                    <Trash2 aria-hidden="true" size={14} />
                    <span>Remove</span>
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="summary-lines nums">
            <span>Subtotal</span>
            <span>₹{cart.pricing.subtotal_inr.toFixed(2)}</span>
            <span>Delivery fee (simulated)</span>
            <span>₹{cart.pricing.delivery_fee_inr.toFixed(2)}</span>
            <span>Tax (simulated)</span>
            <span>₹{cart.pricing.tax_inr.toFixed(2)}</span>
            <span className="summary-total">Total</span>
            <span className="summary-total">₹{cart.pricing.total_inr.toFixed(2)}</span>
          </div>

          {isStale && (
            <div className="banner banner-warn" role="alert">
              <AlertTriangle aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
              <span>
                Your cart changed after the last preview. Generate a new preview before placing
                the order.
              </span>
            </div>
          )}

          {preview && !isStale && (
            <div className="banner banner-ok" role="status" style={{ flexDirection: "column", gap: "0.3rem" }}>
              <span style={{ display: "flex", alignItems: "center", gap: "0.35rem" }}>
                <ShieldCheck aria-hidden="true" size={16} />
                <strong>Preview valid until</strong>
              </span>
              <span className="nums" style={{ fontSize: "0.82rem" }}>
                {new Date(preview.expires_at).toLocaleTimeString()} · Cart v{preview.cart_version} ·
                Total ₹{preview.pricing.total_inr.toFixed(2)}
              </span>
            </div>
          )}

          {preview && !isStale && needsHv && !hvApproved && (
            <div className="banner banner-warn" role="alert" style={{ flexDirection: "column", gap: "0.5rem" }}>
              <span>
                <strong>Orders above ₹2,000 require explicit second approval.</strong>
              </span>
              <button
                type="button"
                className="btn btn-accent"
                disabled={busyAction !== null}
                onClick={() => void onApproveHighValue()}
              >
                <CheckCircle2 aria-hidden="true" size={16} />
                <span>
                  {busyAction === "approve"
                    ? "Approving…"
                    : `Approve high-value total ₹${preview.pricing.total_inr.toFixed(2)}`}
                </span>
              </button>
            </div>
          )}

          <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
            <button
              type="button"
              className="btn"
              disabled={busyAction !== null}
              onClick={() => void onPreview()}
            >
              {busyAction === "preview"
                ? "Generating preview…"
                : preview && !isStale
                  ? "Refresh Preview"
                  : "Preview Order"}
            </button>

            <button
              type="button"
              className="btn btn-primary"
              disabled={!canPlace || busyAction !== null}
              onClick={() => void onPlaceOrder()}
            >
              {busyAction === "place"
                ? "Placing simulated order…"
                : "Place Simulated Order"}
            </button>

            <button
              type="button"
              className="btn btn-sm"
              disabled={busyAction !== null}
              onClick={() => void onClearCart()}
            >
              Clear cart
            </button>
          </div>

          <p className="hint">{cart.allergen_disclaimer}</p>
        </>
      )}
    </div>
  );
}
