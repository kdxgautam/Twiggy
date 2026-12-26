import { useEffect, useId, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Menu, ShoppingBag, X } from "lucide-react";
import { api, AppApiError, getStoredToken, setStoredToken } from "./api/client";
import { streamThreadTurn } from "./api/sse";
import { AuthPanel } from "./components/AuthPanel";
import { CartPanel } from "./components/CartPanel";
import { CatalogueBrowser } from "./components/CatalogueBrowser";
import { ChatWorkspace, type StreamingToolStatus } from "./components/ChatWorkspace";
import { GroupOrderPage } from "./components/GroupOrderPage";
import { OrdersPanel } from "./components/OrdersPanel";
import { ProfileModal } from "./components/ProfileModal";
import { Sidebar, type AppView } from "./components/Sidebar";
import { useOrderLiveStream } from "./hooks/useOrderLiveStream";
import type {
  CartSnapshot,
  ChatMessageEntry,
  GroupOrderHostSession,
  HighValueApprovalResponse,
  PreviewOrderResponse,
  Profile,
  TimeOfDayResponse,
  ToolTraceEntry,
  UsualOrderResponse,
} from "./types/api";

export function App() {
  const queryClient = useQueryClient();
  const [token, setToken] = useState<string | null>(() => getStoredToken());
  const [view, setView] = useState<AppView>("chat");
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [preview, setPreview] = useState<PreviewOrderResponse | null>(null);
  const [hvApproval, setHvApproval] = useState<HighValueApprovalResponse | null>(null);
  const [cartBusy, setCartBusy] = useState<string | null>(null);
  const [cartError, setCartError] = useState<string | null>(null);
  const [chatSending, setChatSending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [streamingReply, setStreamingReply] = useState("");
  const [streamingTools, setStreamingTools] = useState<StreamingToolStatus[]>([]);
  const [optimisticUserMsg, setOptimisticUserMsg] = useState<{
    threadId: string | null;
    baseCount: number;
    message: ChatMessageEntry;
  } | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [lastTurnTraces, setLastTurnTraces] = useState<Record<string, ToolTraceEntry[]>>({});
  const [usualOrder, setUsualOrder] = useState<UsualOrderResponse | null>(null);
  const [usualLoading, setUsualLoading] = useState(false);
  const [timeOfDay, setTimeOfDay] = useState<TimeOfDayResponse | null>(null);
  const [timeOfDayLoading, setTimeOfDayLoading] = useState(false);
  const [groupSession, setGroupSession] = useState<GroupOrderHostSession | null>(null);
  const [groupShareToken, setGroupShareToken] = useState<string | null>(null);

  const sharedGroupMatch =
    typeof window !== "undefined"
      ? window.location.pathname.match(/^\/group\/([^/]+)\/?$/)
      : null;
  const publicShareToken = sharedGroupMatch ? decodeURIComponent(sharedGroupMatch[1]) : null;

  const turnAbortRef = useRef<AbortController | null>(null);
  const navDrawerRef = useRef<HTMLDialogElement>(null);
  const cartDrawerRef = useRef<HTMLDialogElement>(null);
  const navTitleId = useId();
  const cartTitleId = useId();

  function handleLogout() {
    turnAbortRef.current?.abort();
    turnAbortRef.current = null;
    setStoredToken(null);
    setToken(null);
    setActiveThreadId(null);
    setPreview(null);
    setHvApproval(null);
    setStreamingReply("");
    setStreamingTools([]);
    setOptimisticUserMsg(null);
    setSyncNotice(null);
    setLastTurnTraces({});
    setUsualOrder(null);
    setTimeOfDay(null);
    setGroupSession(null);
    setGroupShareToken(null);
    try {
      for (let i = window.sessionStorage.length - 1; i >= 0; i -= 1) {
        const key = window.sessionStorage.key(i);
        if (key?.startsWith("twiggy_group_share_")) {
          window.sessionStorage.removeItem(key);
        }
      }
    } catch {
      // ignore storage errors
    }
    queryClient.clear();
  }

  function handleAuthenticated(newToken: string) {
    setStoredToken(newToken);
    setToken(newToken);
    setView("chat");
  }

  const profileQuery = useQuery({
    queryKey: ["profile"],
    queryFn: () => api.getProfile(),
    enabled: Boolean(token),
    retry: false,
  });

  const cartQuery = useQuery({
    queryKey: ["cart"],
    queryFn: () => api.getCart(),
    enabled: Boolean(token) && !publicShareToken,
  });

  useEffect(() => {
    if (!token || publicShareToken) return;
    let cancelled = false;
    const syncGroup = async () => {
      try {
        const res = await api.getActiveGroupOrder();
        if (cancelled) return;
        setGroupSession(res.session);
        if (res.session) {
          try {
            const saved = window.sessionStorage.getItem(
              `twiggy_group_share_${res.session.session_id}`,
            );
            if (saved) setGroupShareToken(saved);
          } catch {
            // ignore storage errors
          }
          void queryClient.invalidateQueries({ queryKey: ["cart"] });
        }
      } catch {
        // non-fatal background sync
      }
    };
    void syncGroup();
    const timer = window.setInterval(() => {
      if (groupSession?.status === "OPEN") {
        void syncGroup();
      }
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [token, publicShareToken, groupSession?.status, queryClient]);

  const threadsQuery = useQuery({
    queryKey: ["threads"],
    queryFn: () => api.listThreads(),
    enabled: Boolean(token),
  });

  const ordersQuery = useQuery({
    queryKey: ["orders"],
    queryFn: () => api.listOrders(),
    enabled: Boolean(token),
  });

  const preferencesQuery = useQuery({
    queryKey: ["preferences"],
    queryFn: () => api.getPreferences(),
    enabled: Boolean(token),
  });

  const { liveByOrderId, connectedIds } = useOrderLiveStream(
    ordersQuery.data?.orders ?? [],
    Boolean(token),
  );

  const messagesQuery = useQuery({
    queryKey: ["thread-messages", activeThreadId],
    queryFn: () => api.getThreadMessages(activeThreadId!),
    enabled: Boolean(token) && Boolean(activeThreadId),
  });

  // Auto-select latest thread if none selected.
  useEffect(() => {
    const list = threadsQuery.data?.threads ?? [];
    if (!activeThreadId && list.length > 0) {
      setActiveThreadId(list[0].thread_id);
    }
  }, [activeThreadId, threadsQuery.data]);

  // Clear expired session automatically on 401.
  useEffect(() => {
    if (profileQuery.error instanceof AppApiError && profileQuery.error.status === 401) {
      handleLogout();
    }
  }, [profileQuery.error]);

  // Re-sync authoritative server snapshots when network reconnects.
  useEffect(() => {
    if (!token) return;
    function onOnline() {
      setSyncNotice("Connection restored — re-synced authoritative cart and order state.");
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
      void queryClient.invalidateQueries({ queryKey: ["cart"] });
      void queryClient.invalidateQueries({ queryKey: ["orders"] });
      if (activeThreadId) {
        void queryClient.invalidateQueries({ queryKey: ["thread-messages", activeThreadId] });
      }
    }
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, [token, activeThreadId, queryClient]);

  function notifyIfManualEditInvalidatesAgentPreview() {
    if (messagesQuery.data?.has_pending_confirmation) {
      setSyncNotice(
        "Your manual cart edit invalidated the pending agent preview. " +
          "Generate a new preview before placing the order.",
      );
    }
    if (activeThreadId) {
      void queryClient.invalidateQueries({ queryKey: ["thread-messages", activeThreadId] });
    }
  }

  function handleCancelTurn() {
    if (!turnAbortRef.current) return;
    turnAbortRef.current.abort();
    turnAbortRef.current = null;
    setChatSending(false);
    setStreamingReply("");
    setStreamingTools([]);
    setOptimisticUserMsg(null);
    setSyncNotice(
      "Stopped streaming and re-synced authoritative server state. " +
        "Any already-completed server actions were not rolled back.",
    );
    void queryClient.invalidateQueries({ queryKey: ["cart"] });
    void queryClient.invalidateQueries({ queryKey: ["orders"] });
    if (activeThreadId) {
      void queryClient.invalidateQueries({ queryKey: ["thread-messages", activeThreadId] });
    }
  }

  async function ensureThread(): Promise<string> {
    if (activeThreadId) return activeThreadId;
    const created = await api.createThread();
    setActiveThreadId(created.thread_id);
    await queryClient.invalidateQueries({ queryKey: ["threads"] });
    return created.thread_id;
  }

  async function handleNewThread() {
    const created = await api.createThread();
    setActiveThreadId(created.thread_id);
    setView("chat");
    setChatError(null);
    setOptimisticUserMsg(null);
    setSyncNotice(null);
    navDrawerRef.current?.close();
    await queryClient.invalidateQueries({ queryKey: ["threads"] });
  }

  async function handleSendMessage(message: string) {
    setChatError(null);
    setSyncNotice(null);
    setStreamingReply("");
    setStreamingTools([]);
    setOptimisticUserMsg({
      threadId: activeThreadId,
      baseCount: (messagesQuery.data?.messages ?? []).length,
      message: {
        role: "user",
        content: message,
        turn_id: `optimistic-${Date.now()}`,
      },
    });
    setChatSending(true);
    const controller = new AbortController();
    turnAbortRef.current = controller;

    const collectedTraces: ToolTraceEntry[] = [];
    let resolvedTurnId: string | null = null;
    let resolvedPhase: string | null = null;

    try {
      const tid = await ensureThread();
      setOptimisticUserMsg((prev) => (prev ? { ...prev, threadId: tid } : prev));
      await streamThreadTurn(
        tid,
        { message },
        {
          signal: controller.signal,
          onFrame: (frame) => {
            const data = (frame.data ?? {}) as Record<string, unknown>;
            if (frame.event === "tool_start") {
              const name = String(data.tool_name ?? "tool");
              setStreamingTools((prev) => [...prev, { tool_name: name, status: "running" }]);
            } else if (frame.event === "tool_end") {
              const entry = data as unknown as ToolTraceEntry;
              collectedTraces.push(entry);
              setStreamingTools((prev) => {
                const next = [...prev];
                const idx = next.findIndex(
                  (t) => t.tool_name === entry.tool_name && t.status === "running",
                );
                const updated: StreamingToolStatus = {
                  tool_name: entry.tool_name,
                  status: entry.is_error ? "error" : "done",
                  summary: entry.summary,
                };
                if (idx >= 0) {
                  next[idx] = updated;
                } else {
                  next.push(updated);
                }
                return next;
              });
            } else if (frame.event === "cart_snapshot") {
              queryClient.setQueryData(["cart"], data as unknown as CartSnapshot);
            } else if (frame.event === "message_delta") {
              const delta = String(data.delta ?? "");
              setStreamingReply((prev) => `${prev}${delta}`);
            } else if (frame.event === "approval_required") {
              setSyncNotice(
                "Orders above INR 2,000 require explicit second approval before placement.",
              );
            } else if (frame.event === "done") {
              resolvedTurnId = typeof data.turn_id === "string" ? data.turn_id : null;
              resolvedPhase = typeof data.phase === "string" ? data.phase : null;
            }
          },
        },
      );

      if (resolvedTurnId && collectedTraces.length > 0) {
        setLastTurnTraces((prev) => ({ ...prev, [resolvedTurnId!]: collectedTraces }));
      }
      if (resolvedPhase === "POST_ORDER") {
        setPreview(null);
        setHvApproval(null);
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["thread-messages", tid] }),
        queryClient.invalidateQueries({ queryKey: ["cart"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
      ]);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        // Handled explicitly in handleCancelTurn.
        return;
      }
      setChatError(err instanceof AppApiError ? err.message : "Could not send message.");
    } finally {
      if (turnAbortRef.current === controller) {
        turnAbortRef.current = null;
      }
      setChatSending(false);
      setStreamingReply("");
      setStreamingTools([]);
      setOptimisticUserMsg(null);
    }
  }

  async function handleAddToCart(dishId: string, replaceCart = false) {
    setCartError(null);
    const updated = await api.addCartItem({
      dish_id: dishId,
      quantity: 1,
      replace_cart: replaceCart,
      expected_cart_version: cartQuery.data?.cart_version,
    });
    queryClient.setQueryData(["cart"], updated);
    setHvApproval(null);
    notifyIfManualEditInvalidatesAgentPreview();
  }

  async function handleUpdateQty(dishId: string, quantity: number) {
    setCartError(null);
    setCartBusy(`qty-${dishId}`);
    try {
      const updated = await api.updateCartItem(dishId, {
        quantity,
        expected_cart_version: cartQuery.data?.cart_version,
      });
      queryClient.setQueryData(["cart"], updated);
      setHvApproval(null);
      notifyIfManualEditInvalidatesAgentPreview();
    } catch (err) {
      setCartError(err instanceof AppApiError ? `${err.code}: ${err.message}` : "Update failed.");
    } finally {
      setCartBusy(null);
    }
  }

  async function handleRemoveItem(dishId: string) {
    setCartError(null);
    setCartBusy(`rm-${dishId}`);
    try {
      const updated = await api.removeCartItem(dishId, cartQuery.data?.cart_version);
      queryClient.setQueryData(["cart"], updated);
      setHvApproval(null);
      notifyIfManualEditInvalidatesAgentPreview();
    } catch (err) {
      setCartError(err instanceof AppApiError ? `${err.code}: ${err.message}` : "Remove failed.");
    } finally {
      setCartBusy(null);
    }
  }

  async function handleClearCart() {
    setCartError(null);
    setCartBusy("clear");
    try {
      const updated = await api.clearCart(cartQuery.data?.cart_version);
      queryClient.setQueryData(["cart"], updated);
      setPreview(null);
      setHvApproval(null);
      notifyIfManualEditInvalidatesAgentPreview();
    } catch (err) {
      setCartError(err instanceof AppApiError ? `${err.code}: ${err.message}` : "Clear failed.");
    } finally {
      setCartBusy(null);
    }
  }

  async function handleStartGroupOrder() {
    setCartError(null);
    setCartBusy("group");
    try {
      const created = await api.createGroupOrder({
        restaurant_id: cartQuery.data?.restaurant?.id,
      });
      setGroupSession(created);
      if (created.share_token) {
        setGroupShareToken(created.share_token);
        try {
          window.sessionStorage.setItem(
            `twiggy_group_share_${created.session_id}`,
            created.share_token,
          );
        } catch {
          // ignore storage errors
        }
      }
    } catch (err) {
      setCartError(
        err instanceof AppApiError ? `${err.code}: ${err.message}` : "Could not start group order.",
      );
    } finally {
      setCartBusy(null);
    }
  }

  async function handleToggleGroupLock(locked: boolean) {
    if (!groupSession) return;
    setCartError(null);
    setCartBusy("group-lock");
    try {
      const updated = await api.setGroupOrderLock(groupSession.session_id, locked);
      setGroupSession(updated);
      await queryClient.invalidateQueries({ queryKey: ["cart"] });
    } catch (err) {
      setCartError(
        err instanceof AppApiError ? `${err.code}: ${err.message}` : "Could not update lock state.",
      );
    } finally {
      setCartBusy(null);
    }
  }

  async function handlePreviewOrder() {
    setCartError(null);
    setCartBusy("preview");
    try {
      if (groupSession && groupSession.status === "OPEN") {
        const locked = await api.setGroupOrderLock(groupSession.session_id, true);
        setGroupSession(locked);
      }
      const res = await api.previewOrder({
        expected_cart_version: cartQuery.data?.cart_version,
      });
      setPreview(res);
      setHvApproval(null);
      await queryClient.invalidateQueries({ queryKey: ["cart"] });
    } catch (err) {
      setCartError(err instanceof AppApiError ? `${err.code}: ${err.message}` : "Preview failed.");
    } finally {
      setCartBusy(null);
    }
  }

  async function handleApproveHighValue() {
    if (!preview) return;
    setCartError(null);
    setCartBusy("approve");
    try {
      const res = await api.approveHighValueOrder({
        confirmation_id: preview.confirmation_id,
        acknowledged_total_inr: preview.pricing.total_inr,
      });
      setHvApproval(res);
    } catch (err) {
      setCartError(
        err instanceof AppApiError ? `${err.code}: ${err.message}` : "Approval failed.",
      );
    } finally {
      setCartBusy(null);
    }
  }

  async function handlePlaceOrder() {
    if (!preview) return;
    setCartError(null);
    setCartBusy("place");
    try {
      await api.placeOrder({
        confirmation_id: preview.confirmation_id,
        idempotency_key: `web-${preview.confirmation_id.slice(-12)}`,
      });
      setPreview(null);
      setHvApproval(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["cart"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
        queryClient.invalidateQueries({ queryKey: ["preferences"] }),
      ]);
      setView("orders");
      cartDrawerRef.current?.close();
    } catch (err) {
      setCartError(
        err instanceof AppApiError ? `${err.code}: ${err.message}` : "Order placement failed.",
      );
    } finally {
      setCartBusy(null);
    }
  }

  async function handleCancelOrder(orderId: string) {
    await api.cancelOrder(orderId);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["orders"] }),
      queryClient.invalidateQueries({ queryKey: ["preferences"] }),
    ]);
  }

  async function handleClearPreferences() {
    const cleared = await api.clearPreferences();
    queryClient.setQueryData(["preferences"], cleared);
    setUsualOrder(null);
    void queryClient.invalidateQueries({ queryKey: ["restaurants"] });
  }

  async function handleSuggestUsual() {
    setUsualLoading(true);
    setChatError(null);
    try {
      const res = await api.getUsualOrder();
      setUsualOrder(res);
    } catch (err) {
      setChatError(
        err instanceof AppApiError ? err.message : "Could not check usual order suggestion.",
      );
    } finally {
      setUsualLoading(false);
    }
  }

  async function handleAddUsualToCart() {
    const suggestion = usualOrder?.suggestion;
    if (!suggestion) return;
    setCartError(null);
    try {
      let currentVersion = cartQuery.data?.cart_version;
      for (let idx = 0; idx < suggestion.items.length; idx += 1) {
        const item = suggestion.items[idx];
        const updated = await api.addCartItem({
          dish_id: item.dish_id,
          quantity: item.suggested_quantity,
          replace_cart: idx === 0,
          expected_cart_version: currentVersion,
        });
        currentVersion = updated.cart_version;
        queryClient.setQueryData(["cart"], updated);
      }
      setHvApproval(null);
      setUsualOrder(null);
      notifyIfManualEditInvalidatesAgentPreview();
    } catch (err) {
      setCartError(
        err instanceof AppApiError ? `${err.code}: ${err.message}` : "Could not add usual items.",
      );
    }
  }

  async function handleFetchTimeOfDay() {
    setTimeOfDayLoading(true);
    setChatError(null);
    try {
      const res = await api.getTimeOfDaySuggestions(5);
      setTimeOfDay(res);
    } catch (err) {
      setChatError(
        err instanceof AppApiError ? err.message : "Could not load mealtime suggestions.",
      );
    } finally {
      setTimeOfDayLoading(false);
    }
  }

  const activeOrderRaw = (ordersQuery.data?.orders ?? []).find((o) => {
    const current = liveByOrderId[o.order_id] ?? o;
    return current.status !== "DELIVERED" && current.status !== "CANCELLED";
  });
  const activeOrder = activeOrderRaw
    ? (liveByOrderId[activeOrderRaw.order_id] ?? activeOrderRaw)
    : null;
  const activeOrderLive = activeOrder ? Boolean(connectedIds[activeOrder.order_id]) : false;

  function handleProfileSaved(updated: Profile) {
    queryClient.setQueryData(["profile"], updated);
    setPreview(null);
    setHvApproval(null);
    void queryClient.invalidateQueries({ queryKey: ["cart"] });
    void queryClient.invalidateQueries({ queryKey: ["restaurants"] });
  }

  if (publicShareToken) {
    return <GroupOrderPage shareToken={publicShareToken} />;
  }

  if (!token) {
    return <AuthPanel onAuthenticated={handleAuthenticated} />;
  }

  const sidebarProps = {
    profile: profileQuery.data ?? null,
    view,
    threads: threadsQuery.data?.threads ?? [],
    activeThreadId,
    onSelectView: (v: AppView) => {
      setView(v);
      navDrawerRef.current?.close();
    },
    onSelectThread: (tid: string) => {
      setActiveThreadId(tid);
      setView("chat");
      navDrawerRef.current?.close();
    },
    onNewThread: () => void handleNewThread(),
    onOpenSettings: () => {
      navDrawerRef.current?.close();
      setSettingsOpen(true);
    },
    onLogout: handleLogout,
  };

  const groupShareUrl =
    groupShareToken && typeof window !== "undefined"
      ? `${window.location.origin}/group/${encodeURIComponent(groupShareToken)}`
      : null;

  const cartPanelProps = {
    cart: cartQuery.data,
    loading: cartQuery.isLoading,
    preview,
    hvApproval,
    busyAction: cartBusy,
    error: cartError,
    groupSession,
    groupShareUrl,
    onStartGroupOrder: handleStartGroupOrder,
    onToggleGroupLock: handleToggleGroupLock,
    onUpdateQty: handleUpdateQty,
    onRemoveItem: handleRemoveItem,
    onClearCart: handleClearCart,
    onPreview: handlePreviewOrder,
    onApproveHighValue: handleApproveHighValue,
    onPlaceOrder: handlePlaceOrder,
  };

  const cartCount = (cartQuery.data?.items ?? []).reduce((sum, i) => sum + i.quantity, 0);

  return (
    <>
      <a href="#main-content" className="skip-link visually-hidden">
        Skip to main content
      </a>

      <div className="app-shell">
        <aside className="sidebar" aria-label="Workspace navigation">
          <Sidebar {...sidebarProps} />
        </aside>

        <main className="main-pane" id="main-content" tabIndex={-1}>
          <header className="mobile-topbar">
            <button
              type="button"
              className="btn btn-sm"
              aria-label="Open navigation menu"
              onClick={() => navDrawerRef.current?.showModal()}
            >
              <Menu aria-hidden="true" size={18} />
              <span>Menu</span>
            </button>
            <strong style={{ color: "var(--brand)" }}>Twiggy Genie</strong>
            <button
              type="button"
              className="btn btn-sm"
              aria-label={`Open cart (${cartCount} items)`}
              onClick={() => cartDrawerRef.current?.showModal()}
            >
              <ShoppingBag aria-hidden="true" size={18} />
              <span className="nums">{cartCount}</span>
            </button>
          </header>

          {view === "chat" && (() => {
            const serverMessages = messagesQuery.data?.messages ?? [];
            const showOptimistic =
              optimisticUserMsg !== null &&
              (optimisticUserMsg.threadId === activeThreadId ||
                optimisticUserMsg.threadId === null) &&
              serverMessages.length <= optimisticUserMsg.baseCount;
            const displayedMessages = showOptimistic
              ? [...serverMessages, optimisticUserMsg.message]
              : serverMessages;
            return (
              <ChatWorkspace
                profile={profileQuery.data ?? null}
                phase={messagesQuery.data?.phase ?? "INTAKE"}
                messages={displayedMessages}
              lastTurnTraces={lastTurnTraces}
              pendingQuestion={messagesQuery.data?.pending_question ?? null}
              sending={chatSending}
              streamingReply={streamingReply}
              streamingTools={streamingTools}
              syncNotice={syncNotice}
              error={chatError}
              activeOrder={activeOrder}
              activeOrderLive={activeOrderLive}
              hasPreferenceHistory={Boolean(preferencesQuery.data?.has_history)}
              usualOrder={usualOrder}
              usualLoading={usualLoading}
              timeOfDay={timeOfDay}
              timeOfDayLoading={timeOfDayLoading}
              threadId={activeThreadId}
              onOpenOrders={() => setView("orders")}
              onSuggestUsual={handleSuggestUsual}
              onAddUsualToCart={handleAddUsualToCart}
              onDismissUsual={() => setUsualOrder(null)}
              onFetchTimeOfDay={handleFetchTimeOfDay}
              onDismissTimeOfDay={() => setTimeOfDay(null)}
              onQuickAddDish={(dishId) => handleAddToCart(dishId, true)}
              onVoiceSessionEnded={() => {
                void queryClient.invalidateQueries({ queryKey: ["cart"] });
                if (activeThreadId) {
                  void queryClient.invalidateQueries({
                    queryKey: ["thread-messages", activeThreadId],
                  });
                }
              }}
                onSendMessage={handleSendMessage}
                onCancelTurn={handleCancelTurn}
              />
            );
          })()}

          {view === "browse" && <CatalogueBrowser onAddToCart={handleAddToCart} />}

          {view === "orders" && (
            <OrdersPanel
              orders={ordersQuery.data?.orders ?? []}
              liveByOrderId={liveByOrderId}
              connectedIds={connectedIds}
              loading={ordersQuery.isLoading}
              error={ordersQuery.error ? "Failed to load orders." : null}
              onRefresh={() => void queryClient.invalidateQueries({ queryKey: ["orders"] })}
              onCancelOrder={handleCancelOrder}
            />
          )}
        </main>

        <aside className="cart-pane" aria-label="Live cart and checkout">
          <CartPanel {...cartPanelProps} />
        </aside>
      </div>

      {/* Mobile navigation drawer */}
      <dialog ref={navDrawerRef} className="drawer-left" aria-labelledby={navTitleId}>
        <div className="drawer-header">
          <h1 id={navTitleId} style={{ fontSize: "1rem" }}>
            Navigation
          </h1>
          <button
            type="button"
            className="btn btn-icon btn-sm"
            aria-label="Close navigation menu"
            onClick={() => navDrawerRef.current?.close()}
          >
            <X aria-hidden="true" size={18} />
          </button>
        </div>
        <div style={{ padding: "1rem", flex: 1, overflowY: "auto" }}>
          <Sidebar {...sidebarProps} />
        </div>
      </dialog>

      {/* Mobile cart drawer */}
      <dialog ref={cartDrawerRef} className="drawer-right" aria-labelledby={cartTitleId}>
        <div className="drawer-header">
          <h1 id={cartTitleId} style={{ fontSize: "1rem" }}>
            Live Cart
          </h1>
          <button
            type="button"
            className="btn btn-icon btn-sm"
            aria-label="Close cart drawer"
            onClick={() => cartDrawerRef.current?.close()}
          >
            <X aria-hidden="true" size={18} />
          </button>
        </div>
        <div style={{ padding: "1rem", flex: 1, overflowY: "auto" }}>
          <CartPanel {...cartPanelProps} />
        </div>
      </dialog>

      <ProfileModal
        open={settingsOpen}
        profile={profileQuery.data ?? null}
        preferences={preferencesQuery.data ?? null}
        onClearPreferences={handleClearPreferences}
        onClose={() => setSettingsOpen(false)}
        onSaved={handleProfileSaved}
      />
    </>
  );
}
export default App;
