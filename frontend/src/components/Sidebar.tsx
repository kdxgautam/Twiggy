import {
  Leaf,
  LogOut,
  MapPin,
  MessageSquare,
  Plus,
  ReceiptText,
  Settings,
  ShieldCheck,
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
      <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", paddingInline: "0.2rem" }}>
        <span className="brand-icon-sm">
          <Leaf aria-hidden="true" size={17} />
        </span>
        <div style={{ display: "flex", flexDirection: "column", lineHeight: 1.15 }}>
          <strong style={{ fontFamily: "var(--font-display)", fontSize: "1.02rem", color: "var(--text)" }}>
            Twiggy Genie
          </strong>
          <span className="hint" style={{ fontSize: "0.72rem" }}>
            AI Food Concierge
          </span>
        </div>
      </div>

      {profile && (
        <div className="profile-summary-card">
          <div style={{ display: "flex", alignItems: "center", gap: "0.35rem", color: "var(--brand)" }}>
            <ShieldCheck aria-hidden="true" size={14} />
            <span className="sidebar-section-label" style={{ color: "var(--brand)" }}>
              Active Guardrails
            </span>
          </div>
          <div className="chip-row">
            <span className="badge badge-brand">{profile.diet}</span>
            {profile.default_address?.city && (
              <span className="badge">
                <MapPin aria-hidden="true" size={11} />
                {profile.default_address.city}
              </span>
            )}
            {profile.default_budget_inr && (
              <span className="badge nums">₹{profile.default_budget_inr} cap</span>
            )}
          </div>
          {profile.canonical_allergens.length > 0 && (
            <p className="hint" style={{ fontSize: "0.75rem" }}>
              Excludes: {profile.canonical_allergens.map((a) => a.replace("_", " ")).join(", ")}
            </p>
          )}
          <button
            type="button"
            className="btn btn-sm"
            style={{ width: "100%", marginTop: "0.1rem" }}
            onClick={onOpenSettings}
          >
            <Settings aria-hidden="true" size={14} />
            <span>Profile settings</span>
          </button>
        </div>
      )}

      <nav aria-label="Primary" style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
        <span className="sidebar-section-label" style={{ paddingInline: "0.55rem" }}>
          Workspace
        </span>
        <ul className="nav-list">
          <li>
            <button
              type="button"
              className="btn nav-btn"
              aria-current={view === "chat" ? "page" : undefined}
              onClick={() => onSelectView("chat")}
            >
              <MessageSquare aria-hidden="true" size={16} />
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
              <UtensilsCrossed aria-hidden="true" size={16} />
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
              <ReceiptText aria-hidden="true" size={16} />
              <span>Orders</span>
            </button>
          </li>
        </ul>
      </nav>

      <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem", flex: 1, minHeight: 0 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            paddingInline: "0.55rem",
          }}
        >
          <h2 className="sidebar-section-label">Conversations</h2>
          <button type="button" className="btn btn-sm" style={{ minHeight: "28px", padding: "0.2rem 0.55rem" }} onClick={onNewThread}>
            <Plus aria-hidden="true" size={13} />
            <span>New</span>
          </button>
        </div>
        {threads.length === 0 ? (
          <p className="hint" style={{ paddingInline: "0.55rem" }}>
            No conversations yet.
          </p>
        ) : (
          <ul
            className="thread-list"
            aria-label="Saved conversations"
            style={{ overflowY: "auto", flex: 1 }}
          >
            {threads.map((t, idx) => (
              <li key={t.thread_id}>
                <button
                  type="button"
                  className="btn thread-btn"
                  aria-current={activeThreadId === t.thread_id ? "true" : undefined}
                  onClick={() => onSelectThread(t.thread_id)}
                >
                  <MessageSquare aria-hidden="true" size={13} />
                  <span>Chat {threads.length - idx}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div style={{ paddingTop: "0.65rem", borderTop: "1px solid var(--border)" }}>
        <button type="button" className="btn btn-ghost btn-sm" style={{ width: "100%", justifyContent: "flex-start" }} onClick={onLogout}>
          <LogOut aria-hidden="true" size={15} />
          <span>Sign out</span>
        </button>
      </div>
    </div>
  );
}
