import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Copy,
  Lock,
  Minus,
  Plus,
  ShieldCheck,
  ShoppingBag,
  Trash2,
  Unlock,
  Users,
} from "lucide-react";
import { useState } from "react";
import type {
  CartSnapshot,
  GroupOrderHostSession,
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
  groupSession?: GroupOrderHostSession | null;
  groupShareUrl?: string | null;
  onStartGroupOrder?: () => Promise<void>;
  onToggleGroupLock?: (locked: boolean) => Promise<void>;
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
  groupSession = null,
  groupShareUrl = null,
  onStartGroupOrder,
  onToggleGroupLock,
  onUpdateQty,
  onRemoveItem,
  onClearCart,
  onPreview,
  onApproveHighValue,
  onPlaceOrder,
}: CartPanelProps) {
  const [copiedLink, setCopiedLink] = useState(false);

  async function handleCopyShareUrl() {
    if (!groupShareUrl) return;
    try {
      await navigator.clipboard.writeText(groupShareUrl);
      setCopiedLink(true);
      window.setTimeout(() => setCopiedLink(false), 2000);
    } catch {
      // clipboard API unavailable
    }
  }
  const items = cart?.items ?? [];
  const hasItems = items.length > 0;
  const itemCount = items.reduce((sum, i) => sum + i.quantity, 0);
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
    <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.4rem", flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
          <ShoppingBag aria-hidden="true" size={18} color="var(--brand)" />
          <h2 style={{ fontSize: "1.06rem" }}>Live Cart</h2>
          {itemCount > 0 && <span className="badge badge-brand nums">{itemCount}</span>}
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
          <ShoppingBag aria-hidden="true" size={26} style={{ opacity: 0.65 }} />
          <strong style={{ color: "var(--text)", fontSize: "0.92rem" }}>Your cart is empty</strong>
          <p className="hint">Ask Genie or browse the menu to add eligible dishes.</p>
        </div>
      )}

      {hasItems && cart && (
        <>
          {cart.restaurant && (
            <div className="cart-restaurant-banner">
              <strong style={{ fontSize: "0.95rem" }}>{cart.restaurant.name}</strong>
              <p className="hint">
                {[cart.restaurant.cuisine, cart.restaurant.city, cart.restaurant.open_hours]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              {cart.eta && (
                <p className="hint nums" style={{ display: "flex", alignItems: "center", gap: "0.3rem", marginTop: "0.15rem" }}>
                  <Clock aria-hidden="true" size={12} />
                  ETA {cart.eta.estimated_eta_minutes} min (prep {cart.eta.prep_minutes} + travel{" "}
                  {cart.eta.travel_minutes})
                  {cart.eta.using_city_centroid ? " · approx. centroid" : ""}
                </p>
              )}
              {onStartGroupOrder && (
                <div style={{ marginTop: "0.55rem", display: "flex", flexDirection: "column", gap: "0.4rem" }}>
                  {!groupSession ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={busyAction !== null}
                      onClick={() => void onStartGroupOrder()}
                    >
                      <Users aria-hidden="true" size={13} />
                      <span>{busyAction === "group" ? "Creating link…" : "Share group order link"}</span>
                    </button>
                  ) : (
                    <div
                      style={{
                        border: "1px solid var(--border)",
                        borderRadius: "10px",
                        padding: "0.55rem 0.65rem",
                        background: "var(--surface)",
                        display: "flex",
                        flexDirection: "column",
                        gap: "0.4rem",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.4rem" }}>
                        <span style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem", fontSize: "0.8rem", fontWeight: 600 }}>
                          <Users aria-hidden="true" size={13} color="var(--brand)" />
                          Group order
                        </span>
                        <span className={`badge ${groupSession.status === "OPEN" ? "badge-brand" : "badge-accent"}`}>
                          {groupSession.status}
                        </span>
                      </div>
                      {groupSession.splits.length > 0 && (
                        <div style={{ display: "flex", gap: "0.3rem", flexWrap: "wrap" }}>
                          {groupSession.splits.map((s, idx) => (
                            <span key={`${s.participant_name}-${idx}`} className="badge nums" style={{ fontSize: "0.72rem" }}>
                              {s.participant_name}: ₹{s.subtotal_inr.toFixed(0)}
                            </span>
                          ))}
                        </div>
                      )}
                      {groupShareUrl && (
                        <div style={{ display: "flex", gap: "0.35rem", alignItems: "center" }}>
                          <input
                            type="text"
                            readOnly
                            className="input"
                            aria-label="Group order share link"
                            value={groupShareUrl}
                            style={{ fontSize: "0.74rem", padding: "0.25rem 0.45rem" }}
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void handleCopyShareUrl()}
                          >
                            <Copy aria-hidden="true" size={12} />
                            <span>{copiedLink ? "Copied" : "Copy"}</span>
                          </button>
                        </div>
                      )}
                      {onToggleGroupLock && (
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost"
                          disabled={busyAction !== null}
                          onClick={() => void onToggleGroupLock(groupSession.status === "OPEN")}
                        >
                          {groupSession.status === "OPEN" ? (
                            <>
                              <Lock aria-hidden="true" size={12} />
                              <span>Lock friend edits</span>
                            </>
                          ) : (
                            <>
                              <Unlock aria-hidden="true" size={12} />
                              <span>Unlock friend edits</span>
                            </>
                          )}
                        </button>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
            {items.map((item) => (
              <div key={item.dish_id} className="cart-item">
                <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                  <div style={{ minWidth: 0 }}>
                    <strong style={{ fontSize: "0.9rem" }}>{item.name}</strong>
                    <p className="hint nums" style={{ fontSize: "0.76rem" }}>
                      ₹{item.unit_price_inr.toFixed(2)} each · {item.dish_id}
                    </p>
                  </div>
                  <strong className="nums" style={{ fontSize: "0.92rem", whiteSpace: "nowrap" }}>
                    ₹{item.line_total_inr.toFixed(2)}
                  </strong>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div className="qty-controls">
                    <button
                      type="button"
                      className="btn"
                      aria-label={`Decrease quantity of ${item.name}`}
                      disabled={busyAction !== null || item.quantity <= 1}
                      onClick={() => void onUpdateQty(item.dish_id, item.quantity - 1)}
                    >
                      <Minus aria-hidden="true" size={13} />
                    </button>
                    <span className="nums" style={{ minWidth: "1.5rem", textAlign: "center", fontWeight: 700, fontSize: "0.85rem" }}>
                      {item.quantity}
                    </span>
                    <button
                      type="button"
                      className="btn"
                      aria-label={`Increase quantity of ${item.name}`}
                      disabled={busyAction !== null || item.quantity >= 50}
                      onClick={() => void onUpdateQty(item.dish_id, item.quantity + 1)}
                    >
                      <Plus aria-hidden="true" size={13} />
                    </button>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    style={{ color: "var(--danger)" }}
                    aria-label={`Remove ${item.name} from cart`}
                    disabled={busyAction !== null}
                    onClick={() => void onRemoveItem(item.dish_id)}
                  >
                    <Trash2 aria-hidden="true" size={13} />
                    <span>Remove</span>
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="receipt-box">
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
            <div className="banner banner-ok" role="status" style={{ flexDirection: "column", gap: "0.25rem" }}>
              <span style={{ display: "flex", alignItems: "center", gap: "0.35rem" }}>
                <ShieldCheck aria-hidden="true" size={15} />
                <strong>Preview valid until</strong>
              </span>
              <span className="nums" style={{ fontSize: "0.8rem" }}>
                {new Date(preview.expires_at).toLocaleTimeString()} · Cart v{preview.cart_version} ·
                Total ₹{preview.pricing.total_inr.toFixed(2)}
              </span>
            </div>
          )}

          {preview && !isStale && needsHv && !hvApproved && (
            <div className="banner banner-warn" role="alert" style={{ flexDirection: "column", gap: "0.55rem" }}>
              <span>
                <strong>Orders above ₹2,000 require explicit second approval.</strong>
              </span>
              <button
                type="button"
                className="btn btn-accent"
                style={{ width: "100%" }}
                disabled={busyAction !== null}
                onClick={() => void onApproveHighValue()}
              >
                <CheckCircle2 aria-hidden="true" size={15} />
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
              style={{ width: "100%" }}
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
              style={{ width: "100%", minHeight: "44px" }}
              disabled={!canPlace || busyAction !== null}
              onClick={() => void onPlaceOrder()}
            >
              {busyAction === "place"
                ? "Placing simulated order…"
                : "Place Simulated Order"}
            </button>

            <button
              type="button"
              className="btn btn-sm btn-ghost"
              style={{ width: "100%" }}
              disabled={busyAction !== null}
              onClick={() => void onClearCart()}
            >
              Clear cart
            </button>
          </div>

          <p className="hint" style={{ fontSize: "0.75rem" }}>
            {cart.allergen_disclaimer}
          </p>
        </>
      )}
    </div>
  );
}
