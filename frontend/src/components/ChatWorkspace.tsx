import { useId, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  HelpCircle,
  Info,
  Send,
  Wrench,
} from "lucide-react";
import type { ChatMessageEntry, Profile, ToolTraceEntry } from "../types/api";

interface ChatWorkspaceProps {
  profile: Profile | null;
  phase: string;
  messages: ChatMessageEntry[];
  lastTurnTraces: Record<string, ToolTraceEntry[]>;
  pendingQuestion: string | null;
  sending: boolean;
  error: string | null;
  onSendMessage: (message: string) => Promise<void>;
}

export function ChatWorkspace({
  profile,
  phase,
  messages,
  lastTurnTraces,
  pendingQuestion,
  sending,
  error,
  onSendMessage,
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
          </div>
        )}
      </div>

      <div className="chat-scroll" aria-live="polite" aria-relevant="additions">
        {messages.length === 0 && (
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

        {phase === "CLARIFY" && pendingQuestion && (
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
        <button type="submit" className="btn btn-primary" disabled={sending || !draft.trim()}>
          <Send aria-hidden="true" size={16} />
          <span>{sending ? "Sending…" : "Send"}</span>
        </button>
      </form>
    </section>
  );
}
