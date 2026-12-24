import { useEffect, useId, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Menu, ShoppingBag, X } from "lucide-react";
import { api, AppApiError, getStoredToken, setStoredToken } from "./api/client";
import { AuthPanel } from "./components/AuthPanel";
import { CartPanel } from "./components/CartPanel";
import { CatalogueBrowser } from "./components/CatalogueBrowser";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { OrdersPanel } from "./components/OrdersPanel";
import { ProfileModal } from "./components/ProfileModal";
import { Sidebar, type AppView } from "./components/Sidebar";
import type {
  HighValueApprovalResponse,
  PreviewOrderResponse,
  Profile,
  ToolTraceEntry,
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
  const [lastTurnTraces, setLastTurnTraces] = useState<Record<string, ToolTraceEntry[]>>({});

  const navDrawerRef = useRef<HTMLDialogElement>(null);
  const cartDrawerRef = useRef<HTMLDialogElement>(null);
  const navTitleId = useId();
  const cartTitleId = useId();

  function handleLogout() {
    setStoredToken(null);
    setToken(null);
    setActiveThreadId(null);
    setPreview(null);
    setHvApproval(null);
    setLastTurnTraces({});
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
    enabled: Boolean(token),
  });

  const threadsQuery = useQuery({
    queryKey: ["threads"],
    queryFn: () => api.listThreads(),
    enabled: Boolean(token),
  });

  const ordersQuery = useQuery({
    queryKey: ["orders"],
    queryFn: () => api.listOrders(),
    enabled: Boolean(token) && view === "orders",
  });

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
    navDrawerRef.current?.close();
    await queryClient.invalidateQueries({ queryKey: ["threads"] });
  }

  async function handleSendMessage(message: string) {
    setChatError(null);
    setChatSending(true);
    try {
      const tid = await ensureThread();
      const result = await api.sendThreadTurn(tid, { message });
      setLastTurnTraces((prev) => ({ ...prev, [result.turn_id]: result.tool_trace }));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["thread-messages", tid] }),
        queryClient.invalidateQueries({ queryKey: ["cart"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
      ]);
      if (result.phase === "POST_ORDER") {
        setPreview(null);
        setHvApproval(null);
      }
    } catch (err) {
      setChatError(err instanceof AppApiError ? err.message : "Could not send message.");
    } finally {
      setChatSending(false);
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
    } catch (err) {
      setCartError(err instanceof AppApiError ? `${err.code}: ${err.message}` : "Clear failed.");
    } finally {
      setCartBusy(null);
    }
  }

  async function handlePreviewOrder() {
    setCartError(null);
    setCartBusy("preview");
    try {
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
    await queryClient.invalidateQueries({ queryKey: ["orders"] });
  }

  function handleProfileSaved(updated: Profile) {
    queryClient.setQueryData(["profile"], updated);
    setPreview(null);
    setHvApproval(null);
    void queryClient.invalidateQueries({ queryKey: ["cart"] });
    void queryClient.invalidateQueries({ queryKey: ["restaurants"] });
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

  const cartPanelProps = {
    cart: cartQuery.data,
    loading: cartQuery.isLoading,
    preview,
    hvApproval,
    busyAction: cartBusy,
    error: cartError,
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

          {view === "chat" && (
            <ChatWorkspace
              profile={profileQuery.data ?? null}
              phase={messagesQuery.data?.phase ?? "INTAKE"}
              messages={messagesQuery.data?.messages ?? []}
              lastTurnTraces={lastTurnTraces}
              pendingQuestion={messagesQuery.data?.pending_question ?? null}
              sending={chatSending}
              error={chatError}
              onSendMessage={handleSendMessage}
            />
          )}

          {view === "browse" && <CatalogueBrowser onAddToCart={handleAddToCart} />}

          {view === "orders" && (
            <OrdersPanel
              orders={ordersQuery.data?.orders ?? []}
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
        onClose={() => setSettingsOpen(false)}
        onSaved={handleProfileSaved}
      />
    </>
  );
}
export default App;
