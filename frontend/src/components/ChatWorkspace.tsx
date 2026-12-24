import { useId, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  HelpCircle,
  Info,
  Loader2,
  Send,
  Square,
  Wrench,
} from "lucide-react";
import type {
  ChatMessageEntry,
  OrderDetail,
  Profile,
  TimeOfDayResponse,
  ToolTraceEntry,
  UsualOrderResponse,
} from "../types/api";
import { VoiceControl } from "./VoiceControl";

export interface StreamingToolStatus {
  tool_name: string;
  status: "running" | "done" | "error";
  summary?: string;
}

interface ChatWorkspaceProps {
  profile: Profile | null;
  phase: string;
  messages: ChatMessageEntry[];
  lastTurnTraces: Record<string, ToolTraceEntry[]>;
  pendingQuestion: string | null;
  sending: boolean;
  streamingReply: string;
  streamingTools: StreamingToolStatus[];
  syncNotice: string | null;
  error: string | null;
  activeOrder?: OrderDetail | null;
  activeOrderLive?: boolean;
  hasPreferenceHistory?: boolean;
  usualOrder?: UsualOrderResponse | null;
  usualLoading?: boolean;
  timeOfDay?: TimeOfDayResponse | null;
  timeOfDayLoading?: boolean;
  threadId?: string | null;
  onOpenOrders?: () => void;
  onSuggestUsual?: () => Promise<void>;
  onAddUsualToCart?: () => Promise<void>;
  onDismissUsual?: () => void;
  onFetchTimeOfDay?: () => Promise<void>;
  onDismissTimeOfDay?: () => void;
  onQuickAddDish?: (dishId: string) => Promise<void>;
  onVoiceSessionEnded?: () => void;
  onSendMessage: (message: string) => Promise<void>;
  onCancelTurn: () => void;
}

export function ChatWorkspace({
  profile,
  phase,
  messages,
  lastTurnTraces,
  pendingQuestion,
  sending,
  streamingReply,
  streamingTools,
  syncNotice,
  error,
  activeOrder = null,
  activeOrderLive = false,
  hasPreferenceHistory = false,
  usualOrder = null,
  usualLoading = false,
  timeOfDay = null,
  timeOfDayLoading = false,
  threadId = null,
  onOpenOrders,
  onSuggestUsual,
  onAddUsualToCart,
  onDismissUsual,
  onFetchTimeOfDay,
  onDismissTimeOfDay,
  onQuickAddDish,
  onVoiceSessionEnded,
  onSendMessage,
  onCancelTurn,
}: ChatWorkspaceProps) {
  const [draft, setDraft] = useState("");
  const inputId = useId();

  async function submit() {
    const trimmed = draft.trim();
    if (!trimmed || sending) return;
    setDraft("");
    await onSendMessage(trimmed);
  }

  async function handleFormSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    await submit();
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  }

  return (
    <section
      aria-label="Genie chat"
      style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}
    >
      <div className="workspace-header">
        <div>
          <h1 style={{ fontSize: "1.2rem" }}>Genie Ordering Chat</h1>
          <p className="hint">
            Allergen metadata only · Simulated ETA &amp; orders · Phase:{" "}
            <strong>{phase}</strong>
          </p>
        </div>
        {profile && (
          <div className="chip-row" aria-label="Active profile constraints">
            <span className="badge badge-brand">{profile.diet}</span>
            {profile.canonical_allergens.map((alg) => (
              <span key={alg} className="badge badge-accent">
                No {alg.replace("_", " ")}
              </span>
            ))}
            {onSuggestUsual && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={usualLoading}
                onClick={() => void onSuggestUsual()}
              >
                {usualLoading ? "Checking…" : "Suggest my usual"}
              </button>
            )}
            {onFetchTimeOfDay && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={timeOfDayLoading}
                onClick={() => void onFetchTimeOfDay()}
              >
                {timeOfDayLoading ? "Loading…" : "Mealtime picks"}
              </button>
            )}
            <VoiceControl threadId={threadId} onSessionEnded={onVoiceSessionEnded} />
          </div>
        )}
      </div>

      {timeOfDay && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{ margin: "0.6rem 1.25rem 0" }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
            <h2 style={{ fontSize: "0.95rem" }}>
              {timeOfDay.meal_slot.replace("_", " ")} picks ({timeOfDay.timezone})
            </h2>
            {onDismissTimeOfDay && (
              <button type="button" className="btn btn-sm" onClick={onDismissTimeOfDay}>
                Dismiss
              </button>
            )}
          </div>
          <p className="hint">{timeOfDay.greeting}</p>
          {timeOfDay.suggestions.length === 0 ? (
            <p className="hint">
              No eligible suggestions right now ({timeOfDay.blocked_reason ?? "none matched"}).
            </p>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
              {timeOfDay.suggestions.map((rest) => {
                const topDish = rest.top_dishes[0];
                return (
                  <div
                    key={rest.restaurant_id}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: "0.5rem",
                      flexWrap: "wrap",
                    }}
                  >
                    <span className="nums">
                      <strong>{rest.name}</strong> · {rest.cuisine} · ~{rest.estimated_eta_minutes}m
                      {topDish ? ` · ${topDish.name} (₹${topDish.price_inr.toFixed(0)})` : ""}
                    </span>
                    {topDish && onQuickAddDish && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void onQuickAddDish(topDish.dish_id)}
                      >
                        Add to cart
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          <p className="hint">
            Freshly filtered by your profile diet, allergens, and availability. Never auto-orders.
          </p>
        </div>
      )}

      {activeOrder && (
        <div
          className="banner banner-warn"
          role="status"
          aria-live="polite"
          style={{
            margin: "0.6rem 1.25rem 0",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
          }}
        >
          <span className="nums">
            {activeOrderLive && (
              <span className="badge badge-brand" style={{ marginInlineEnd: "0.4rem" }}>
                Live
              </span>
            )}
            <strong>{activeOrder.order_number}</strong> · {activeOrder.restaurant.name} ·{" "}
            <strong>{activeOrder.status}</strong>
          </span>
          {onOpenOrders && (
            <button type="button" className="btn btn-sm" onClick={onOpenOrders}>
              View timeline
            </button>
          )}
        </div>
      )}

      {usualOrder && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{ margin: "0.6rem 1.25rem 0" }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
            <h2 style={{ fontSize: "0.95rem" }}>
              {usualOrder.available && usualOrder.suggestion
                ? `Usual from ${usualOrder.suggestion.restaurant.name}`
                : "Usual order suggestion"}
            </h2>
            {onDismissUsual && (
              <button type="button" className="btn btn-sm" onClick={onDismissUsual}>
                Dismiss
              </button>
            )}
          </div>
          {usualOrder.available && usualOrder.suggestion ? (
            <>
              <div className="summary-lines nums">
                {usualOrder.suggestion.items.map((item) => (
                  <span key={item.dish_id} style={{ display: "contents" }}>
                    <span>
                      {item.suggested_quantity}x {item.name}
                    </span>
                    <span>₹{item.line_total_inr.toFixed(2)}</span>
                  </span>
                ))}
                <span className="summary-total">Estimated subtotal</span>
                <span className="summary-total">
                  ₹{usualOrder.suggestion.estimated_subtotal_inr.toFixed(2)}
                </span>
              </div>
              {usualOrder.suggestion.skipped_items.length > 0 && (
                <p className="hint">
                  Skipped under current profile rules:{" "}
                  {usualOrder.suggestion.skipped_items.map((s) => s.name).join(", ")}.
                </p>
              )}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
                <span className="hint">
                  Freshly checked against current diet, allergens, and availability. Does
                  not auto-order.
                </span>
                {onAddUsualToCart && (
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={() => void onAddUsualToCart()}
                  >
                    Add to cart
                  </button>
                )}
              </div>
            </>
          ) : (
            <p className="hint">
              No usual suggestion available ({usualOrder.reason ?? "no history"}).
            </p>
          )}
        </div>
      )}

      <div className="chat-scroll" aria-live="polite" aria-relevant="additions">
        {syncNotice && (
          <div className="banner banner-warn" role="status">
            <Info aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
            <span>{syncNotice}</span>
          </div>
        )}

        {messages.length === 0 && !sending && (
          <div className="empty-state">
            <Info aria-hidden="true" size={24} />
            <p>
              Ask Twiggy Genie to search safe restaurants, add items to your cart, preview
              totals, or track and cancel simulated orders.
            </p>
            <div className="chip-row">
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void onSendMessage("Find a veg dish under INR 300")}
              >
                Veg under ₹300
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => void onSendMessage("something nice")}
              >
                Suggest something
              </button>
              {hasPreferenceHistory && onSuggestUsual && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={usualLoading}
                  onClick={() => void onSuggestUsual()}
                >
                  Suggest my usual
                </button>
              )}
            </div>
          </div>
        )}

        {messages.map((msg, idx) => {
          const traces = msg.role === "assistant" ? lastTurnTraces[msg.turn_id] ?? [] : [];
          return (
            <article
              key={`${msg.turn_id}-${msg.role}-${idx}`}
              className={`message-card ${
                msg.role === "user" ? "message-user" : "message-assistant"
              }`}
            >
              <div className="message-meta">
                <span>{msg.role === "user" ? "You" : "Twiggy Genie"}</span>
              </div>
              <p style={{ whiteSpace: "pre-wrap" }}>{msg.content}</p>
              {traces.length > 0 && (
                <div className="trace-list" aria-label="Tool execution trace">
                  {traces.map((t, tIdx) => (
                    <div
                      key={`${t.tool_name}-${tIdx}`}
                      className={`trace-item ${t.is_error ? "trace-item-error" : ""}`}
                    >
                      {t.is_error ? (
                        <AlertCircle aria-hidden="true" size={14} />
                      ) : (
                        <CheckCircle2 aria-hidden="true" size={14} />
                      )}
                      <Wrench aria-hidden="true" size={13} />
                      <strong>{t.tool_name}</strong>
                      <span>{t.summary}</span>
                    </div>
                  ))}
                </div>
              )}
            </article>
          );
        })}

        {sending && (
          <article className="message-card message-assistant" aria-label="Streaming response">
            <div className="message-meta">
              <Loader2 aria-hidden="true" size={13} className="spin" />
              <span>Twiggy Genie is responding…</span>
            </div>
            {streamingReply && <p style={{ whiteSpace: "pre-wrap" }}>{streamingReply}</p>}
            {streamingTools.length > 0 && (
              <div className="trace-list" aria-label="Live tool trace">
                {streamingTools.map((t, idx) => (
                  <div
                    key={`${t.tool_name}-${idx}`}
                    className={`trace-item ${t.status === "error" ? "trace-item-error" : ""}`}
                  >
                    {t.status === "running" ? (
                      <Loader2 aria-hidden="true" size={14} className="spin" />
                    ) : t.status === "error" ? (
                      <AlertCircle aria-hidden="true" size={14} />
                    ) : (
                      <CheckCircle2 aria-hidden="true" size={14} />
                    )}
                    <Wrench aria-hidden="true" size={13} />
                    <strong>{t.tool_name}</strong>
                    <span>{t.summary ?? (t.status === "running" ? "Running…" : "Done")}</span>
                  </div>
                ))}
              </div>
            )}
          </article>
        )}

        {!sending && phase === "CLARIFY" && pendingQuestion && (
          <div className="banner banner-warn" role="status">
            <HelpCircle aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
            <span>
              <strong>Clarification needed:</strong> {pendingQuestion}
            </span>
          </div>
        )}

        {error && (
          <div className="banner banner-error" role="alert">
            <AlertCircle aria-hidden="true" size={18} style={{ flexShrink: 0 }} />
            <span>{error}</span>
          </div>
        )}
      </div>

      <form className="composer" onSubmit={handleFormSubmit}>
        <label htmlFor={inputId} className="visually-hidden">
          Message Twiggy Genie
        </label>
        <textarea
          id={inputId}
          rows={1}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask for a dish, edit quantity, or confirm your preview…"
          disabled={sending}
        />
        {sending ? (
          <button type="button" className="btn btn-danger" onClick={onCancelTurn}>
            <Square aria-hidden="true" size={15} />
            <span>Stop</span>
          </button>
        ) : (
          <button type="submit" className="btn btn-primary" disabled={!draft.trim()}>
            <Send aria-hidden="true" size={16} />
            <span>Send</span>
          </button>
        )}
      </form>
    </section>
  );
}
