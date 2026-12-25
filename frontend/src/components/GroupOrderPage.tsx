import { useCallback, useEffect, useState } from "react";
import { AlertCircle, Lock, Plus, Trash2, Users } from "lucide-react";
import { api, AppApiError } from "../api/client";
import type { GroupOrderPublicView } from "../types/api";

interface GroupOrderPageProps {
  shareToken: string;
}

const NAME_STORAGE_KEY = "twiggy_group_guest_name";

function participantTokenKey(shareToken: string): string {
  return `twiggy_group_token_${shareToken.slice(0, 12)}`;
}

function fmtInr(amount: number): string {
  return Number.isInteger(amount) ? `₹${amount}` : `₹${amount.toFixed(2)}`;
}

export function GroupOrderPage({ shareToken }: GroupOrderPageProps) {
  const [view, setView] = useState<GroupOrderPublicView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [guestName, setGuestName] = useState<string>(() => {
    try {
      return window.localStorage.getItem(NAME_STORAGE_KEY) ?? "";
    } catch {
      return "";
    }
  });
  const [participantToken, setParticipantToken] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(participantTokenKey(shareToken));
    } catch {
      return null;
    }
  });

  const refresh = useCallback(async () => {
    try {
      const data = await api.getPublicGroupOrder(shareToken, participantToken);
      setView(data);
      setError(null);
    } catch (err) {
      setError(
        err instanceof AppApiError ? err.message : "Could not load this group order link.",
      );
    } finally {
      setLoading(false);
    }
  }, [shareToken, participantToken]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => {
      void refresh();
    }, 4000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  function handleNameChange(value: string) {
    setGuestName(value);
    try {
      window.localStorage.setItem(NAME_STORAGE_KEY, value);
    } catch {
      // ignore storage errors
    }
  }

  async function handleAdd(dishId: string) {
    const clean = guestName.trim();
    if (!clean) {
      setError("Please enter your name before adding dishes.");
      return;
    }
    setBusyId(dishId);
    setError(null);
    try {
      const updated = await api.addPublicGroupOrderItem(
        shareToken,
        { participant_name: clean, dish_id: dishId, quantity: 1 },
        participantToken,
      );
      if (updated.participant_token) {
        setParticipantToken(updated.participant_token);
        try {
          window.localStorage.setItem(
            participantTokenKey(shareToken),
            updated.participant_token,
          );
        } catch {
          // ignore storage errors
        }
      }
      setView(updated);
    } catch (err) {
      setError(err instanceof AppApiError ? err.message : "Could not add dish.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleRemove(entryId: string) {
    if (!participantToken) return;
    setBusyId(entryId);
    setError(null);
    try {
      const updated = await api.removePublicGroupOrderItem(
        shareToken,
        entryId,
        participantToken,
      );
      setView(updated);
    } catch (err) {
      setError(err instanceof AppApiError ? err.message : "Could not remove item.");
    } finally {
      setBusyId(null);
    }
  }

  const isLocked = view?.status !== "OPEN";

  return (
    <main
      style={{
        maxWidth: "980px",
        margin: "0 auto",
        padding: "1.5rem 1rem 3rem",
        display: "flex",
        flexDirection: "column",
        gap: "1rem",
      }}
    >
      <header className="card" style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <Users aria-hidden="true" size={20} color="var(--brand)" />
            <h1 style={{ fontSize: "1.25rem", margin: 0 }}>
              {view ? `${view.restaurant.name} · Group Order` : "Twiggy Group Order"}
            </h1>
          </div>
          {view && (
            <span className={`badge ${view.status === "OPEN" ? "badge-brand" : "badge-accent"}`}>
              {view.status === "OPEN" ? "Open for items" : view.status}
            </span>
          )}
        </div>

        {view && (
          <p className="hint" style={{ margin: 0 }}>
            {view.restaurant.cuisine} · {view.restaurant.city} · Host rules enforced:{" "}
            <strong>{view.policy.diet}</strong>
            {view.policy.excluded_allergens.length > 0
              ? ` · No ${view.policy.excluded_allergens.join(", ")}`
              : ""}
          </p>
        )}

        <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap", marginTop: "0.2rem" }}>
          <label htmlFor="guest-name-input" style={{ fontSize: "0.86rem", fontWeight: 600 }}>
            Your name
          </label>
          <input
            id="guest-name-input"
            type="text"
            className="input"
            placeholder="e.g. Rohan"
            value={guestName}
            maxLength={40}
            onChange={(e) => handleNameChange(e.target.value)}
            style={{ maxWidth: "240px" }}
          />
          {isLocked && view && (
            <span className="hint" style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
              <Lock aria-hidden="true" size={14} />
              Host locked editing before checkout.
            </span>
          )}
        </div>
      </header>

      {error && (
        <div className="banner banner-error" role="alert">
          <AlertCircle aria-hidden="true" size={17} style={{ flexShrink: 0 }} />
          <span>{error}</span>
        </div>
      )}

      {loading && <p className="hint">Loading shared group order…</p>}

      {view && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(290px, 1fr))", gap: "1rem", alignItems: "start" }}>
          <section className="card" style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
            <h2 style={{ fontSize: "1rem", margin: 0 }}>Eligible Menu</h2>
            <p className="hint" style={{ margin: 0 }}>
              Filtered automatically to the host&apos;s dietary &amp; allergen rules.
            </p>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
              {view.dishes.map((dish) => (
                <div key={dish.id} className="dish-row" style={{ alignItems: "center" }}>
                  <div style={{ minWidth: 0 }}>
                    <strong style={{ fontSize: "0.89rem" }}>{dish.name}</strong>
                    <p className="hint nums" style={{ margin: 0, fontSize: "0.78rem" }}>
                      {fmtInr(dish.price_inr)} · {dish.veg_type}
                      {dish.allergens.length > 0 ? ` · ${dish.allergens.join(", ")}` : ""}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={isLocked || busyId !== null}
                    onClick={() => void handleAdd(dish.id)}
                  >
                    <Plus aria-hidden="true" size={13} />
                    <span>{busyId === dish.id ? "Adding…" : "Add"}</span>
                  </button>
                </div>
              ))}
            </div>
          </section>

          <section className="card" style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h2 style={{ fontSize: "1rem", margin: 0 }}>Group Basket</h2>
              <strong className="nums">{fmtInr(view.total_inr)}</strong>
            </div>

            {view.splits.length > 0 && (
              <div style={{ display: "flex", gap: "0.35rem", flexWrap: "wrap" }}>
                {view.splits.map((s, idx) => (
                  <span key={`${s.participant_name}-${idx}`} className="badge nums">
                    {s.participant_name}: {fmtInr(s.subtotal_inr)} ({s.item_count})
                  </span>
                ))}
              </div>
            )}

            {view.entries.length === 0 ? (
              <p className="hint">No items yet — add the first dish from the menu!</p>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
                {view.entries.map((entry) => (
                  <div key={entry.id} className="cart-item" style={{ padding: "0.6rem 0.75rem" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", alignItems: "center" }}>
                      <div>
                        <strong style={{ fontSize: "0.87rem" }}>
                          {entry.quantity}× {entry.dish_name}
                        </strong>
                        <p className="hint" style={{ margin: 0, fontSize: "0.76rem" }}>
                          Added by <strong>{entry.participant_name}</strong>
                        </p>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                        <span className="nums" style={{ fontWeight: 600, fontSize: "0.86rem" }}>
                          {fmtInr(entry.line_total_inr)}
                        </span>
                        {entry.is_mine && !isLocked && (
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost"
                            style={{ color: "var(--danger)" }}
                            aria-label={`Remove ${entry.dish_name}`}
                            disabled={busyId !== null}
                            onClick={() => void handleRemove(entry.id)}
                          >
                            <Trash2 aria-hidden="true" size={13} />
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}

            <p className="hint" style={{ fontSize: "0.74rem", margin: 0 }}>
              Only the host can lock the basket and place the simulated order. Updates every 4s.
            </p>
          </section>
        </div>
      )}
    </main>
  );
}
