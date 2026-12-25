import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  AlertCircle,
  CheckCircle2,
  ChevronRight,
  Clock,
  HelpCircle,
  History,
  Info,
  Loader2,
  Send,
  ShieldAlert,
  Sparkles,
  Square,
  User,
} from "lucide-react";
import {
  getDishId,
  type ChatMessageEntry,
  type OrderDetail,
  type Profile,
  type TimeOfDayResponse,
  type ToolTraceEntry,
  type UsualOrderResponse,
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

const STARTER_PROMPTS = [
  {
    title: "Spicy veg under ₹300",
    subtitle: "Delivered fast with your allergen rules",
    prompt: "Find a veg dish under INR 300",
  },
  {
    title: "Hinglish order",
    subtitle: "Ask naturally in code-mixed Hindi + English",
    prompt: "Bina peanut kuch tasty aur budget friendly dikhao",
  },
  {
    title: "Light meal suggestion",
    subtitle: "Filtered strictly to your diet profile",
    prompt: "Suggest a light lunch under INR 350",
  },
  {
    title: "Ask Genie to help",
    subtitle: "Test clarifying question behavior",
    prompt: "something nice",
  },
];

const TOOL_META: Record<string, { past: string; live: string; boilerplate?: boolean }> = {
  get_profile: {
    past: "Checked dietary & allergen profile",
    live: "Checking your dietary profile…",
    boilerplate: true,
  },
  view_cart: {
    past: "Checked live cart",
    live: "Checking your cart…",
    boilerplate: true,
  },
  search_restaurants: {
    past: "Searched restaurants",
    live: "Searching restaurants…",
  },
  get_menu: {
    past: "Browsed restaurant menu",
    live: "Browsing menu…",
  },
  add_to_cart: {
    past: "Added item to cart",
    live: "Adding item to cart…",
  },
  update_cart_item: {
    past: "Updated cart quantity",
    live: "Updating quantity…",
  },
  remove_from_cart: {
    past: "Removed item from cart",
    live: "Removing item…",
  },
  replace_cart_item: {
    past: "Swapped dish in cart",
    live: "Swapping dish…",
  },
  clear_cart: {
    past: "Cleared cart",
    live: "Clearing cart…",
  },
  preview_order: {
    past: "Prepared order preview",
    live: "Preparing order preview…",
  },
  approve_high_value_order: {
    past: "Verified >₹2,000 approval",
    live: "Verifying high-value approval…",
  },
  place_order: {
    past: "Placed simulated order",
    live: "Placing simulated order…",
  },
  track_order: {
    past: "Checked order status",
    live: "Checking order status…",
  },
  cancel_order: {
    past: "Cancelled order",
    live: "Cancelling order…",
  },
  suggest_usual_order: {
    past: "Checked usual order",
    live: "Checking your usual order…",
  },
  suggest_time_of_day: {
    past: "Loaded mealtime picks",
    live: "Loading mealtime picks…",
  },
  get_preference_memory: {
    past: "Checked taste preferences",
    live: "Checking preferences…",
  },
};

function extractContextChips(toolName: string, args: Record<string, unknown> | undefined): string[] {
  if (!args) return [];
  const chips: string[] = [];
  if (typeof args.query === "string" && args.query.trim()) {
    chips.push(`"${args.query.trim()}"`);
  }
  if (typeof args.cuisine === "string" && args.cuisine.trim()) {
    chips.push(args.cuisine.trim());
  }
  if (typeof args.diet === "string" && args.diet.trim()) {
    chips.push(args.diet.trim());
  }
  if (typeof args.max_price_inr === "number") {
    chips.push(`≤ ₹${args.max_price_inr}`);
  }
  if (typeof args.max_eta_minutes === "number") {
    chips.push(`≤ ${args.max_eta_minutes} min`);
  }
  if (typeof args.spice_min === "number" && args.spice_min > 0) {
    chips.push(`spice ${args.spice_min}+`);
  }
  if (typeof args.restaurant_id === "string" && args.restaurant_id.trim()) {
    chips.push(args.restaurant_id.trim());
  }
  if (typeof args.dish_id === "string" && args.dish_id.trim()) {
    chips.push(args.dish_id.trim());
  }
  if (typeof args.quantity === "number") {
    chips.push(`qty ${args.quantity}`);
  }
  if (typeof args.order_id === "string" && args.order_id.trim()) {
    chips.push(args.order_id.trim());
  }
  if (toolName === "approve_high_value_order" && typeof args.acknowledged_total_inr === "number") {
    chips.push(`₹${args.acknowledged_total_inr.toFixed(0)}`);
  }
  return chips;
}

function renderInlineBold(text: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={idx}>{part.slice(2, -2)}</strong>;
    }
    return part;
  });
}

function renderMessageBody(content: string): ReactNode {
  const blocks = content
    .split(/\n{2,}/)
    .map((b) => b.trim())
    .filter(Boolean);
  if (blocks.length === 0) return null;

  return (
    <div className="msg-body">
      {blocks.map((block, bIdx) => {
        const lines = block.split("\n").map((l) => l.trim()).filter(Boolean);
        const nodes: ReactNode[] = [];
        let i = 0;
        while (i < lines.length) {
          if (/^[-*•]\s+/.test(lines[i])) {
            const items: string[] = [];
            while (i < lines.length && /^[-*•]\s+/.test(lines[i])) {
              items.push(lines[i].replace(/^[-*•]\s+/, ""));
              i += 1;
            }
            nodes.push(
              <ul key={`ul-${bIdx}-${i}`}>
                {items.map((item, idx) => (
                  <li key={idx}>{renderInlineBold(item)}</li>
                ))}
              </ul>,
            );
          } else if (/^\d+\.\s+/.test(lines[i])) {
            const items: string[] = [];
            while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
              items.push(lines[i].replace(/^\d+\.\s+/, ""));
              i += 1;
            }
            nodes.push(
              <ol key={`ol-${bIdx}-${i}`}>
                {items.map((item, idx) => (
                  <li key={idx}>{renderInlineBold(item)}</li>
                ))}
              </ol>,
            );
          } else {
            const paraLines: string[] = [];
            while (
              i < lines.length &&
              !/^[-*•]\s+/.test(lines[i]) &&
              !/^\d+\.\s+/.test(lines[i])
            ) {
              paraLines.push(lines[i]);
              i += 1;
            }
            nodes.push(
              <p key={`p-${bIdx}-${i}`}>
                {paraLines.map((line, lIdx) => (
                  <span key={lIdx}>
                    {lIdx > 0 && <br />}
                    {renderInlineBold(line)}
                  </span>
                ))}
              </p>,
            );
          }
        }
        return <div key={bIdx}>{nodes}</div>;
      })}
    </div>
  );
}

function isUserVisibleTrace(entry: ToolTraceEntry): boolean {
  return entry.is_error || !TOOL_META[entry.tool_name]?.boilerplate;
}

function summarizeTurnActivity(traces: ToolTraceEntry[]): { headline: string; hasError: boolean } {
  const hasError = traces.some((t) => t.is_error);
  const meaningful = traces.filter((t) => !TOOL_META[t.tool_name]?.boilerplate);
  const source = meaningful.length > 0 ? meaningful : traces;

  const seen = new Set<string>();
  const labels: string[] = [];
  for (const t of source) {
    const label = TOOL_META[t.tool_name]?.past ?? t.tool_name.replaceAll("_", " ");
    if (!seen.has(label)) {
      seen.add(label);
      labels.push(label);
    }
  }

  if (hasError) {
    const errStep = traces.find((t) => t.is_error);
    const errLabel = errStep?.error_code
      ? `Safety check blocked ${errStep.tool_name.replaceAll("_", " ")}`
      : "Action blocked by guardrail";
    return { headline: errLabel, hasError: true };
  }

  if (labels.length === 1) {
    return { headline: labels[0], hasError: false };
  }
  if (labels.length === 2) {
    const second = labels[1].charAt(0).toLowerCase() + labels[1].slice(1);
    return { headline: `${labels[0]} & ${second}`, hasError: false };
  }
  return {
    headline: `${labels[0]}, ${labels[1].charAt(0).toLowerCase() + labels[1].slice(1)} + ${labels.length - 2} more`,
    hasError: false,
  };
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
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (messages.length === 0 && !sending) return;
    bottomRef.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  }, [messages.length, streamingReply, streamingTools.length, sending]);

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
        <div className="workspace-header-row">
          <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap" }}>
            <h1 style={{ fontSize: "1.18rem" }}>Genie Ordering Chat</h1>
            <span className="badge" style={{ fontFamily: "var(--font-mono)", fontSize: "0.7rem" }}>
              {phase}
            </span>
          </div>
          {profile && (
            <div className="chip-row">
              {onSuggestUsual && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={usualLoading}
                  onClick={() => void onSuggestUsual()}
                >
                  <History aria-hidden="true" size={14} />
                  <span>{usualLoading ? "Checking…" : "Suggest my usual"}</span>
                </button>
              )}
              {onFetchTimeOfDay && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={timeOfDayLoading}
                  onClick={() => void onFetchTimeOfDay()}
                >
                  <Clock aria-hidden="true" size={14} />
                  <span>{timeOfDayLoading ? "Loading…" : "Mealtime picks"}</span>
                </button>
              )}
            </div>
          )}
        </div>

        <div className="workspace-header-row">
          <p className="hint">
            Allergen metadata only · Simulated ETA &amp; orders · Always confirms before ordering
          </p>
        </div>
      </div>

      {activeOrder && (
        <div
          className="banner banner-ok"
          role="status"
          aria-live="polite"
          style={{
            margin: "0.7rem 1.35rem 0",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
          }}
        >
          <span className="nums" style={{ display: "inline-flex", alignItems: "center", gap: "0.5rem" }}>
            {activeOrderLive && (
              <span className="badge badge-brand" style={{ background: "#ffffff" }}>
                <span className="live-dot" aria-hidden="true" />
                Live
              </span>
            )}
            <strong>{activeOrder.order_number}</strong>
            <span>· {activeOrder.restaurant.name} ·</span>
            <span className="badge badge-accent">{activeOrder.status}</span>
          </span>
          {onOpenOrders && (
            <button type="button" className="btn btn-sm" onClick={onOpenOrders}>
              View timeline
            </button>
          )}
        </div>
      )}

      {timeOfDay && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{ margin: "0.7rem 1.35rem 0" }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", flexWrap: "wrap" }}>
              <h2 style={{ fontSize: "0.95rem", textTransform: "capitalize" }}>
                {timeOfDay.meal_slot.replace("_", " ")} picks ({timeOfDay.timezone})
              </h2>
              {timeOfDay.weather && (
                <span className="badge badge-brand nums">{timeOfDay.weather.label}</span>
              )}
            </div>
            {onDismissTimeOfDay && (
              <button type="button" className="btn btn-sm btn-ghost" onClick={onDismissTimeOfDay}>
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
            <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
              {timeOfDay.suggestions.map((rest) => {
                const topDish = rest.top_dishes[0];
                const topDishId = topDish ? getDishId(topDish) : "";
                return (
                  <div
                    key={rest.restaurant_id}
                    className="dish-row"
                    style={{ paddingBlock: "0.45rem", alignItems: "center" }}
                  >
                    <span className="nums" style={{ fontSize: "0.86rem" }}>
                      <strong>{rest.name}</strong> · {rest.cuisine} · ~{rest.estimated_eta_minutes}m
                      {topDish ? ` · ${topDish.name} (₹${topDish.price_inr.toFixed(0)})` : ""}
                    </span>
                    {topDishId && onQuickAddDish && (
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => void onQuickAddDish(topDishId)}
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

      {usualOrder && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{ margin: "0.7rem 1.35rem 0" }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
            <h2 style={{ fontSize: "0.95rem" }}>
              {usualOrder.available && usualOrder.suggestion
                ? `Usual from ${usualOrder.suggestion.restaurant.name}`
                : "Usual order suggestion"}
            </h2>
            {onDismissUsual && (
              <button type="button" className="btn btn-sm btn-ghost" onClick={onDismissUsual}>
                Dismiss
              </button>
            )}
          </div>
          {usualOrder.available && usualOrder.suggestion ? (
            <>
              <div className="receipt-box">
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
          <div className="welcome-panel">
            <div className="welcome-icon">
              <Sparkles aria-hidden="true" size={24} />
            </div>
            <div>
              <h2 style={{ fontSize: "1.3rem" }}>What are you craving today?</h2>
              <p className="hint" style={{ maxWidth: "48ch", marginTop: "0.3rem" }}>
                Ask in English or Hinglish. I filter strictly by your diet and allergen profile,
                show every MCP tool call, and always ask before placing an order.
              </p>
            </div>
            <div className="prompt-grid">
              {STARTER_PROMPTS.map((item) => (
                <button
                  key={item.title}
                  type="button"
                  className="prompt-card"
                  onClick={() => void onSendMessage(item.prompt)}
                >
                  <strong>{item.title}</strong>
                  <span>{item.subtitle}</span>
                </button>
              ))}
            </div>
            {hasPreferenceHistory && onSuggestUsual && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={usualLoading}
                onClick={() => void onSuggestUsual()}
              >
                <History aria-hidden="true" size={14} />
                <span>Suggest my usual</span>
              </button>
            )}
          </div>
        )}

        {messages.map((msg, idx) => {
          const isUser = msg.role === "user";
          const rawTraces = !isUser ? lastTurnTraces[msg.turn_id] ?? [] : [];
          const traces = rawTraces.filter(isUserVisibleTrace);
          return (
            <div
              key={`${msg.turn_id}-${msg.role}-${idx}`}
              className={`msg-row ${isUser ? "msg-row-user" : ""}`}
            >
              {!isUser && (
                <span className="msg-avatar msg-avatar-genie" aria-hidden="true">
                  <Sparkles size={14} />
                </span>
              )}
              <article
                className={`message-card ${isUser ? "message-user" : "message-assistant"}`}
              >
                <div className="message-meta">
                  <span>{isUser ? "You" : "Twiggy Genie"}</span>
                </div>
                {isUser ? (
                  <p style={{ whiteSpace: "pre-wrap" }}>{msg.content}</p>
                ) : (
                  renderMessageBody(msg.content)
                )}
                {traces.length > 0 && (() => {
                  const activity = summarizeTurnActivity(traces);
                  const totalMs = traces.reduce(
                    (sum, t) => sum + (typeof t.duration_ms === "number" ? t.duration_ms : 0),
                    0,
                  );
                  const totalDur = totalMs > 0 ? `${totalMs.toFixed(0)} ms` : null;
                  return (
                    <details
                      className={`activity-drawer ${activity.hasError ? "activity-drawer-error" : ""}`}
                      aria-label="Tool execution trace"
                    >
                      <summary className="activity-summary">
                        {activity.hasError ? (
                          <ShieldAlert aria-hidden="true" size={14} className="activity-icon-err" />
                        ) : (
                          <CheckCircle2 aria-hidden="true" size={14} className="activity-icon-ok" />
                        )}
                        <span className="activity-headline">{activity.headline}</span>
                        <span className="activity-count nums">
                          {traces.length} {traces.length === 1 ? "step" : "steps"}
                          {totalDur ? ` · ${totalDur}` : ""}
                        </span>
                        <ChevronRight aria-hidden="true" size={14} className="activity-chevron" />
                      </summary>

                      <ol className="activity-steps">
                        {traces.map((t, tIdx) => {
                          const meta = TOOL_META[t.tool_name];
                          const label = meta?.past ?? t.tool_name.replaceAll("_", " ");
                          const chips = extractContextChips(t.tool_name, t.arguments);
                          const hasArgs = t.arguments && Object.keys(t.arguments).length > 0;
                          const dur =
                            typeof t.duration_ms === "number" && t.duration_ms > 0
                              ? `${t.duration_ms.toFixed(0)} ms`
                              : null;
                          return (
                            <li
                              key={`${t.tool_name}-${tIdx}`}
                              className={`activity-step ${t.is_error ? "activity-step-error" : ""}`}
                            >
                              <span className="activity-dot" aria-hidden="true" />
                              <div className="activity-step-body">
                                <div className="activity-step-head">
                                  <span className="activity-step-title">{label}</span>
                                  <code className="activity-tool-tag">{t.tool_name}</code>
                                  {dur && <span className="activity-step-dur nums">{dur}</span>}
                                </div>
                                {chips.length > 0 && (
                                  <div className="activity-chips">
                                    {chips.map((chip, cIdx) => (
                                      <span key={`${chip}-${cIdx}`} className="activity-chip nums">
                                        {chip}
                                      </span>
                                    ))}
                                  </div>
                                )}
                                {t.summary && (
                                  <p className="activity-step-result">{t.summary}</p>
                                )}
                                {hasArgs && (
                                  <details className="activity-payload">
                                    <summary>View raw MCP args</summary>
                                    <pre className="trace-json">
                                      {JSON.stringify(t.arguments, null, 2)}
                                    </pre>
                                  </details>
                                )}
                              </div>
                            </li>
                          );
                        })}
                      </ol>
                    </details>
                  );
                })()}
              </article>
              {isUser && (
                <span className="msg-avatar msg-avatar-user" aria-hidden="true">
                  <User size={14} />
                </span>
              )}
            </div>
          );
        })}

        {sending && (
          <div className="msg-row">
            <span className="msg-avatar msg-avatar-genie" aria-hidden="true">
              <Loader2 size={14} className="spin" />
            </span>
            <article className="message-card message-assistant" aria-label="Streaming response">
              <div className="message-meta">
                <span>Twiggy Genie is responding…</span>
              </div>
              {streamingReply && renderMessageBody(streamingReply)}
              {(() => {
                const visibleStreaming = streamingTools.filter(
                  (t) => t.status === "error" || !TOOL_META[t.tool_name]?.boilerplate,
                );
                if (visibleStreaming.length === 0) return null;
                return (
                <div className="activity-live" aria-label="Live tool trace">
                  {visibleStreaming.map((t, idx) => {
                    const meta = TOOL_META[t.tool_name];
                    const liveText =
                      t.status === "running"
                        ? (meta?.live ?? `Running ${t.tool_name.replaceAll("_", " ")}…`)
                        : (meta?.past ?? t.tool_name.replaceAll("_", " "));
                    return (
                      <div
                        key={`${t.tool_name}-${idx}`}
                        className={`activity-live-row ${t.status === "error" ? "activity-step-error" : ""}`}
                      >
                        {t.status === "running" ? (
                          <Loader2 aria-hidden="true" size={13} className="spin" />
                        ) : t.status === "error" ? (
                          <AlertCircle aria-hidden="true" size={13} />
                        ) : (
                          <CheckCircle2 aria-hidden="true" size={13} color="var(--brand)" />
                        )}
                        <span>{liveText}</span>
                        {t.summary && t.status !== "running" && (
                          <span className="hint">— {t.summary}</span>
                        )}
                      </div>
                    );
                  })}
                </div>
                );
              })()}
            </article>
          </div>
        )}

        {!sending &&
          phase === "CLARIFY" &&
          pendingQuestion &&
          (() => {
            const lastAssistant = [...messages]
              .reverse()
              .find((m) => m.role === "assistant");
            return (
              !lastAssistant ||
              lastAssistant.content.trim() !== pendingQuestion.trim()
            );
          })() && (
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

        <div ref={bottomRef} />
      </div>

      <div className="composer-wrap">
        <VoiceControl threadId={threadId} onSessionEnded={onVoiceSessionEnded} />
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
            <button type="button" className="btn btn-danger btn-sm" onClick={onCancelTurn}>
              <Square aria-hidden="true" size={13} />
              <span>Stop</span>
            </button>
          ) : (
            <button type="submit" className="btn btn-primary btn-sm" disabled={!draft.trim()}>
              <Send aria-hidden="true" size={14} />
              <span>Send</span>
            </button>
          )}
        </form>
        <div className="composer-hint">
          <span>Enter to send · Shift+Enter for new line</span>
          <span>English &amp; Hinglish supported</span>
        </div>
      </div>
    </section>
  );
}
