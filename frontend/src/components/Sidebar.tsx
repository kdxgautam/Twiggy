import {
  Leaf,
  LogOut,
  MessageSquare,
  Plus,
  ReceiptText,
  Settings,
  UtensilsCrossed,
} from "lucide-react";
import type { Profile, ThreadSummary } from "../types/api";

export type AppView = "chat" | "browse" | "orders";

interface SidebarProps {
  profile: Profile | null;
  view: AppView;
  threads: ThreadSummary[];
  activeThreadId: string | null;
  onSelectView: (view: AppView) => void;
  onSelectThread: (threadId: string) => void;
  onNewThread: () => void;
  onOpenSettings: () => void;
  onLogout: () => void;
}

export function Sidebar({
  profile,
  view,
  threads,
  activeThreadId,
  onSelectView,
  onSelectThread,
  onNewThread,
  onOpenSettings,
  onLogout,
}: SidebarProps) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem", height: "100%" }}>
      <div className="brand-mark">
        <Leaf aria-hidden="true" size={20} />
        <span>Twiggy Genie</span>
      </div>

      {profile && (
        <div
          style={{
            background: "var(--surface)",
            border: "1px solid var(--border)",
            borderRadius: "var(--radius-sm)",
            padding: "0.7rem",
            display: "flex",
            flexDirection: "column",
            gap: "0.45rem",
          }}
        >
          <div className="chip-row">
            <span className="badge badge-brand">{profile.diet}</span>
            {profile.default_address?.city && (
              <span className="badge">{profile.default_address.city}</span>
            )}
            {profile.default_budget_inr && (
              <span className="badge nums">₹{profile.default_budget_inr} cap</span>
            )}
          </div>
          {profile.canonical_allergens.length > 0 && (
            <p className="hint">
              Excludes: {profile.canonical_allergens.map((a) => a.replace("_", " ")).join(", ")}
            </p>
          )}
          <button type="button" className="btn btn-sm" onClick={onOpenSettings}>
            <Settings aria-hidden="true" size={15} />
            <span>Profile settings</span>
          </button>
        </div>
      )}

      <nav aria-label="Primary">
        <ul className="nav-list">
          <li>
            <button
              type="button"
              className="btn nav-btn"
              aria-current={view === "chat" ? "page" : undefined}
              onClick={() => onSelectView("chat")}
            >
              <MessageSquare aria-hidden="true" size={17} />
              <span>Genie Chat</span>
            </button>
          </li>
          <li>
            <button
              type="button"
              className="btn nav-btn"
              aria-current={view === "browse" ? "page" : undefined}
              onClick={() => onSelectView("browse")}
            >
              <UtensilsCrossed aria-hidden="true" size={17} />
              <span>Browse Menu</span>
            </button>
          </li>
          <li>
            <button
              type="button"
              className="btn nav-btn"
              aria-current={view === "orders" ? "page" : undefined}
              onClick={() => onSelectView("orders")}
            >
              <ReceiptText aria-hidden="true" size={17} />
              <span>Orders</span>
            </button>
          </li>
        </ul>
      </nav>

      <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem", flex: 1 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <h2 style={{ fontSize: "0.85rem", color: "var(--text-muted)" }}>Conversations</h2>
          <button type="button" className="btn btn-sm" onClick={onNewThread}>
            <Plus aria-hidden="true" size={14} />
            <span>New</span>
          </button>
        </div>
        {threads.length === 0 ? (
          <p className="hint">No conversations yet.</p>
        ) : (
          <ul className="thread-list" aria-label="Saved conversations">
            {threads.map((t, idx) => (
              <li key={t.thread_id}>
                <button
                  type="button"
                  className="btn thread-btn"
                  aria-current={activeThreadId === t.thread_id ? "true" : undefined}
                  onClick={() => onSelectThread(t.thread_id)}
                >
                  <MessageSquare aria-hidden="true" size={14} />
                  <span>Chat {threads.length - idx}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <button type="button" className="btn btn-sm" onClick={onLogout}>
        <LogOut aria-hidden="true" size={15} />
        <span>Sign out</span>
      </button>
    </div>
  );
}
