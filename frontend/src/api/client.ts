import type {
  ApiErrorPayload,
  AuthResponse,
  CartSnapshot,
  GroupOrderHostSession,
  GroupOrderPublicView,
  HighValueApprovalResponse,
  MenuResponse,
  OrderDetail,
  OrdersListResponse,
  PreferenceMemory,
  PreviewOrderResponse,
  Profile,
  RestaurantSearchResponse,
  ThreadMessagesResponse,
  ThreadSummary,
  TimeOfDayResponse,
  TurnResult,
  UsualOrderResponse,
  VoiceTokenResponse,
  VoiceUtteranceResponse,
} from "../types/api";

const TOKEN_STORAGE_KEY = "twiggy_genie_auth_token";

export class AppApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly retryable: boolean;
  readonly details: Record<string, unknown>;

  constructor(
    code: string,
    message: string,
    status: number,
    retryable = false,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "AppApiError";
    this.code = code;
    this.status = status;
    this.retryable = retryable;
    this.details = details;
  }
}

export function getStoredToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage unavailability in restricted browsing contexts.
  }
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

async function request<T>(
  path: string,
  options: RequestInit = {},
  tokenOverride?: string | null,
): Promise<T> {
  const token = tokenOverride !== undefined ? tokenOverride : getStoredToken();
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  if (!res.ok) {
    let payload: ApiErrorPayload | null = null;
    try {
      payload = (await res.json()) as ApiErrorPayload;
    } catch {
      payload = null;
    }
    const err = payload?.error;
    throw new AppApiError(
      err?.code ?? "REQUEST_FAILED",
      err?.message ?? `Request failed (${res.status}).`,
      res.status,
      Boolean(err?.retryable),
      err?.details ?? {},
    );
  }

  return (await res.json()) as T;
}

export const api = {
  signup(body: {
    email: string;
    password: string;
    diet?: string;
    allergens?: string[];
    city?: string;
    default_budget_inr?: number | null;
    address_line?: string | null;
  }): Promise<AuthResponse> {
    return request<AuthResponse>(
      "/api/auth/signup",
      { method: "POST", body: JSON.stringify(body) },
      null,
    );
  },

  login(body: { email: string; password: string }): Promise<AuthResponse> {
    return request<AuthResponse>(
      "/api/auth/login",
      { method: "POST", body: JSON.stringify(body) },
      null,
    );
  },

  getProfile(): Promise<Profile> {
    return request<Profile>("/api/profile");
  },

  updateProfile(
    body: {
      diet?: string;
      allergens?: string[];
      default_budget_inr?: number | null;
      city?: string;
      address_line?: string | null;
    },
    tokenOverride?: string | null,
  ): Promise<Profile> {
    return request<Profile>(
      "/api/profile",
      {
        method: "PATCH",
        body: JSON.stringify(body),
      },
      tokenOverride,
    );
  },

  getPreferences(): Promise<PreferenceMemory> {
    return request<PreferenceMemory>("/api/profile/preferences");
  },

  clearPreferences(): Promise<PreferenceMemory> {
    return request<PreferenceMemory>("/api/profile/preferences", {
      method: "DELETE",
    });
  },

  getUsualOrder(): Promise<UsualOrderResponse> {
    return request<UsualOrderResponse>("/api/profile/usual");
  },

  getTimeOfDaySuggestions(limit = 5): Promise<TimeOfDayResponse> {
    return request<TimeOfDayResponse>(
      `/api/restaurants/suggestions/time-of-day?limit=${limit}`,
    );
  },

  getVoiceToken(threadId?: string | null): Promise<VoiceTokenResponse> {
    return request<VoiceTokenResponse>("/api/voice/token", {
      method: "POST",
      body: JSON.stringify({ thread_id: threadId ?? null }),
    });
  },

  sendVoiceUtterance(
    threadId: string,
    body: {
      transcript: string;
      confidence?: number;
      is_final?: boolean;
      turn_id?: string;
    },
  ): Promise<VoiceUtteranceResponse> {
    return request<VoiceUtteranceResponse>(
      `/api/voice/threads/${encodeURIComponent(threadId)}/utterance`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
  },

  searchRestaurants(params: {
    query?: string;
    cuisine?: string;
    max_price_inr?: number;
    min_rating?: number;
    max_eta_minutes?: number;
    spice_min?: number;
    limit?: number;
  }): Promise<RestaurantSearchResponse> {
    const q = new URLSearchParams();
    if (params.query?.trim()) q.set("query", params.query.trim());
    if (params.cuisine?.trim()) q.set("cuisine", params.cuisine.trim());
    if (params.max_price_inr && params.max_price_inr > 0) {
      q.set("max_price_inr", String(params.max_price_inr));
    }
    if (params.min_rating && params.min_rating > 0) {
      q.set("min_rating", String(params.min_rating));
    }
    if (params.max_eta_minutes && params.max_eta_minutes > 0) {
      q.set("max_eta_minutes", String(params.max_eta_minutes));
    }
    if (params.spice_min !== undefined && params.spice_min > 0) {
      q.set("spice_min", String(params.spice_min));
    }
    q.set("limit", String(params.limit ?? 12));
    return request<RestaurantSearchResponse>(`/api/restaurants?${q.toString()}`);
  },

  getMenu(restaurantId: string): Promise<MenuResponse> {
    return request<MenuResponse>(
      `/api/restaurants/${encodeURIComponent(restaurantId)}/menu?eligible_only=true`,
    );
  },

  getCart(): Promise<CartSnapshot> {
    return request<CartSnapshot>("/api/cart");
  },

  addCartItem(body: {
    dish_id: string;
    quantity?: number;
    replace_cart?: boolean;
    expected_cart_version?: number;
    budget_override_authorized?: boolean;
  }): Promise<CartSnapshot> {
    return request<CartSnapshot>("/api/cart/items", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  updateCartItem(
    dishId: string,
    body: {
      quantity: number;
      expected_cart_version?: number;
      budget_override_authorized?: boolean;
    },
  ): Promise<CartSnapshot> {
    return request<CartSnapshot>(`/api/cart/items/${encodeURIComponent(dishId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },

  removeCartItem(dishId: string, expectedCartVersion?: number): Promise<CartSnapshot> {
    const q =
      expectedCartVersion !== undefined
        ? `?expected_cart_version=${expectedCartVersion}`
        : "";
    return request<CartSnapshot>(
      `/api/cart/items/${encodeURIComponent(dishId)}${q}`,
      { method: "DELETE" },
    );
  },

  replaceCartItem(body: {
    old_dish_id: string;
    new_dish_id: string;
    quantity?: number;
    expected_cart_version?: number;
    budget_override_authorized?: boolean;
  }): Promise<CartSnapshot> {
    return request<CartSnapshot>("/api/cart/items/replace", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  clearCart(expectedCartVersion?: number): Promise<CartSnapshot> {
    return request<CartSnapshot>("/api/cart/clear", {
      method: "POST",
      body: JSON.stringify({ expected_cart_version: expectedCartVersion }),
    });
  },

  previewOrder(body: {
    expected_cart_version?: number;
    budget_override_authorized?: boolean;
  }): Promise<PreviewOrderResponse> {
    return request<PreviewOrderResponse>("/api/checkout/preview", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  approveHighValueOrder(body: {
    confirmation_id: string;
    acknowledged_total_inr: number;
  }): Promise<HighValueApprovalResponse> {
    return request<HighValueApprovalResponse>("/api/checkout/approve-high-value", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  placeOrder(body: {
    confirmation_id: string;
    idempotency_key?: string;
  }): Promise<OrderDetail> {
    return request<OrderDetail>("/api/orders", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  listOrders(): Promise<OrdersListResponse> {
    return request<OrdersListResponse>("/api/orders?limit=25");
  },

  trackOrder(orderId: string): Promise<OrderDetail> {
    return request<OrderDetail>(`/api/orders/${encodeURIComponent(orderId)}`);
  },

  cancelOrder(orderId: string, reason?: string): Promise<OrderDetail> {
    return request<OrderDetail>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason: reason ?? "Cancelled by user in web app" }),
    });
  },

  createThread(): Promise<ThreadSummary> {
    return request<ThreadSummary>("/api/chat/threads", { method: "POST" });
  },

  listThreads(): Promise<{ threads: ThreadSummary[] }> {
    return request<{ threads: ThreadSummary[] }>("/api/chat/threads");
  },

  getThreadMessages(threadId: string): Promise<ThreadMessagesResponse> {
    return request<ThreadMessagesResponse>(
      `/api/chat/threads/${encodeURIComponent(threadId)}/messages`,
    );
  },

  sendThreadTurn(
    threadId: string,
    body: { message: string; turn_id?: string },
  ): Promise<TurnResult> {
    return request<TurnResult>(`/api/chat/threads/${encodeURIComponent(threadId)}/turns`, {
      method: "POST",
      body: JSON.stringify({ ...body, stream: false }),
    });
  },

  createGroupOrder(body?: {
    restaurant_id?: string;
    ttl_minutes?: number;
  }): Promise<GroupOrderHostSession> {
    return request<GroupOrderHostSession>("/api/group-orders", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    });
  },

  getActiveGroupOrder(): Promise<{ session: GroupOrderHostSession | null }> {
    return request<{ session: GroupOrderHostSession | null }>("/api/group-orders/active");
  },

  setGroupOrderLock(sessionId: string, locked: boolean): Promise<GroupOrderHostSession> {
    return request<GroupOrderHostSession>(
      `/api/group-orders/${encodeURIComponent(sessionId)}/lock`,
      {
        method: "POST",
        body: JSON.stringify({ locked }),
      },
    );
  },

  getPublicGroupOrder(
    shareToken: string,
    participantToken?: string | null,
  ): Promise<GroupOrderPublicView> {
    const headers: Record<string, string> = {};
    if (participantToken) headers["X-Group-Participant-Token"] = participantToken;
    return request<GroupOrderPublicView>(
      `/api/group-orders/share/${encodeURIComponent(shareToken)}`,
      { headers },
    );
  },

  addPublicGroupOrderItem(
    shareToken: string,
    body: { participant_name: string; dish_id: string; quantity?: number },
    participantToken?: string | null,
  ): Promise<GroupOrderPublicView> {
    const headers: Record<string, string> = {};
    if (participantToken) headers["X-Group-Participant-Token"] = participantToken;
    return request<GroupOrderPublicView>(
      `/api/group-orders/share/${encodeURIComponent(shareToken)}/items`,
      {
        method: "POST",
        headers,
        body: JSON.stringify({ ...body, quantity: body.quantity ?? 1 }),
      },
    );
  },

  removePublicGroupOrderItem(
    shareToken: string,
    entryId: string,
    participantToken: string,
  ): Promise<GroupOrderPublicView> {
    return request<GroupOrderPublicView>(
      `/api/group-orders/share/${encodeURIComponent(shareToken)}/items/${encodeURIComponent(entryId)}`,
      {
        method: "DELETE",
        headers: { "X-Group-Participant-Token": participantToken },
      },
    );
  },
};
