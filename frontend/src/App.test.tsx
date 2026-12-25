import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi, beforeEach } from "vitest";
import App from "./App";
import { CartPanel } from "./components/CartPanel";
import { OrdersPanel } from "./components/OrdersPanel";
import type {
  CartSnapshot,
  HighValueApprovalResponse,
  OrderDetail,
  PreviewOrderResponse,
} from "./types/api";

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const baseCart: CartSnapshot = {
  cart_id: "c1",
  cart_version: 2,
  status: "ACTIVE",
  restaurant: {
    id: "R001",
    name: "Chaat Hub 1",
    city: "Bengaluru",
    cuisine: "Street Food",
    open_hours: "10:00-22:00",
    is_open: true,
    accepts_orders: true,
  },
  items: [
    {
      dish_id: "D0001",
      name: "Masala Dosa",
      quantity: 2,
      unit_price_inr: 1200,
      line_total_inr: 2400,
      veg_type: "veg",
      jain_friendly: false,
      spice_level: 3,
      allergens: ["dairy"],
      prep_minutes: 15,
    },
  ],
  pricing: {
    subtotal_inr: 2400,
    delivery_fee_inr: 0,
    tax_inr: 0,
    total_inr: 2400,
  },
  eta: {
    prep_minutes: 15,
    travel_minutes: 10,
    estimated_eta_minutes: 25,
    distance_km: 4.0,
    using_city_centroid: false,
  },
  constraints: {
    profile_diet: "veg",
    effective_diet: "veg",
    effective_excluded_allergens: ["peanut"],
    unsupported_allergens: [],
    profile_budget_inr: 5000,
    explicit_max_total_inr: null,
    explicit_max_eta_minutes: null,
    budget_override_authorized: false,
    requires_high_value_approval: true,
  },
  active_confirmation: null,
  allergen_disclaimer: "Allergen metadata only.",
};

const hvPreview: PreviewOrderResponse = {
  confirmation_id: "conf_test_hv_123",
  status: "PREVIEWED",
  expires_at: new Date(Date.now() + 300_000).toISOString(),
  cart_version: 2,
  cart_hash: "hash123",
  restaurant: { id: "R001", name: "Chaat Hub 1", city: "Bengaluru", open_hours: "10:00-22:00" },
  items: [
    {
      dish_id: "D0001",
      name: "Masala Dosa",
      quantity: 2,
      unit_price_inr: 1200,
      line_total_inr: 2400,
      allergens: ["dairy"],
    },
  ],
  pricing: { subtotal_inr: 2400, delivery_fee_inr: 0, tax_inr: 0, total_inr: 2400 },
  eta: {
    prep_minutes: 15,
    travel_minutes: 10,
    estimated_eta_minutes: 25,
    distance_km: 4.0,
    using_city_centroid: false,
  },
  requires_high_value_approval: true,
  next_step: "CALL_APPROVE_HIGH_VALUE_ORDER_THEN_PLACE_ORDER",
  allergen_disclaimer: "Allergen metadata only.",
};

describe("Twiggy Genie Web UI (M6 Stage 6.1)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("renders accessible Sign in / minimal Sign up followed by Step 2 food profile", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/api/auth/signup")) {
        return new Response(JSON.stringify({ token: "signup-jwt-123", user_id: "u1" }), {
          status: 201,
        });
      }
      if (url.includes("/api/profile") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            user_id: "u1",
            diet: "jain",
            canonical_allergens: ["peanut"],
            raw_allergens: ["peanut"],
            unsupported_allergens: [],
            default_budget_inr: 500,
            profile_version: 2,
            default_address: {
              city: "Bengaluru",
              address_line: null,
              lat: 12.97,
              lng: 77.59,
              using_city_centroid: true,
            },
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/profile")) {
        return new Response(
          JSON.stringify({
            user_id: "u1",
            diet: "jain",
            canonical_allergens: ["peanut"],
            raw_allergens: ["peanut"],
            unsupported_allergens: [],
            default_budget_inr: 500,
            profile_version: 2,
            default_address: {
              city: "Bengaluru",
              address_line: null,
              lat: 12.97,
              lng: 77.59,
              using_city_centroid: true,
            },
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/cart")) {
        return new Response(JSON.stringify({ ...baseCart, items: [] }), { status: 200 });
      }
      if (url.includes("/api/orders")) {
        return new Response(JSON.stringify({ orders: [] }), { status: 200 });
      }
      if (url.includes("/api/chat/threads")) {
        return new Response(JSON.stringify({ threads: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderWithQuery(<App />);
    expect(screen.getByRole("heading", { name: /sign in to your account/i })).toBeInTheDocument();
    const emailInput = screen.getByLabelText(/email address/i);
    const pwdInput = screen.getByLabelText(/^password/i);
    expect(emailInput).toHaveAttribute("autocomplete", "username");
    expect(pwdInput).toHaveAttribute("autocomplete", "current-password");

    // Empty submit triggers accessible role=alert error summary.
    fireEvent.click(screen.getByRole("button", { name: /^sign in$/i }));
    expect(screen.getByRole("alert")).toHaveTextContent(/email address and password/i);

    // Toggle to minimal Sign up: only Email + Password shown on Step 1.
    fireEvent.click(screen.getByRole("tab", { name: /sign up/i }));
    expect(screen.queryByRole("group", { name: /dietary preference/i })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: /allergens to strictly exclude/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^password/i)).toHaveAttribute("autocomplete", "new-password");

    // Submitting valid email + password transitions to Step 2 ("Complete your food profile").
    fireEvent.change(screen.getByLabelText(/email address/i), {
      target: { value: "new@example.com" },
    });
    fireEvent.change(screen.getByLabelText(/^password/i), {
      target: { value: "strongpass123" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: /complete your food profile/i }),
      ).toBeInTheDocument(),
    );
    expect(screen.getByText(/step 2 of 2/i)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: /dietary preference/i })).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: /allergens to strictly exclude/i }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: /jain/i }));
    fireEvent.click(screen.getByRole("checkbox", { name: /peanut/i }));
    fireEvent.click(screen.getByRole("button", { name: /save & start ordering/i }));

    await waitFor(() =>
      expect(fetchSpy).toHaveBeenCalledWith(
        expect.stringContaining("/api/profile"),
        expect.objectContaining({ method: "PATCH" }),
      ),
    );
  });

  it("renders authenticated 3-panel shell with Chat, Browse, Orders, and Live Cart", async () => {
    window.sessionStorage.setItem("twiggy_genie_auth_token", "fake-jwt-for-ui-test");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/profile")) {
        return new Response(
          JSON.stringify({
            user_id: "u1",
            diet: "veg",
            canonical_allergens: ["peanut"],
            raw_allergens: ["peanut"],
            unsupported_allergens: [],
            default_budget_inr: 500,
            profile_version: 1,
            default_address: {
              city: "Bengaluru",
              address_line: null,
              lat: 12.97,
              lng: 77.59,
              using_city_centroid: true,
            },
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/cart")) {
        return new Response(JSON.stringify({ ...baseCart, items: [], restaurant: null }), {
          status: 200,
        });
      }
      if (url.includes("/api/chat/threads")) {
        return new Response(JSON.stringify({ threads: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderWithQuery(<App />);
    expect(await screen.findByRole("heading", { name: /genie ordering chat/i })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /browse menu/i }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: /^orders$/i }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("heading", { name: /live cart/i }).length).toBeGreaterThan(0);
  });

  it("disables Place Order on stale preview and enforces >INR 2,000 second approval", () => {
    const noop = async () => {};
    // 1. Stale preview (cart v3 vs preview v2) disables Place Order.
    const { rerender } = render(
      <CartPanel
        cart={{ ...baseCart, cart_version: 3 }}
        loading={false}
        preview={hvPreview}
        hvApproval={null}
        busyAction={null}
        error={null}
        onUpdateQty={noop}
        onRemoveItem={noop}
        onClearCart={noop}
        onPreview={noop}
        onApproveHighValue={noop}
        onPlaceOrder={noop}
      />,
    );
    expect(screen.getByText(/preview stale/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /place simulated order/i })).toBeDisabled();

    // 2. Fresh high-value preview without second approval keeps Place Order disabled.
    rerender(
      <CartPanel
        cart={baseCart}
        loading={false}
        preview={hvPreview}
        hvApproval={null}
        busyAction={null}
        error={null}
        onUpdateQty={noop}
        onRemoveItem={noop}
        onClearCart={noop}
        onPreview={noop}
        onApproveHighValue={noop}
        onPlaceOrder={noop}
      />,
    );
    expect(
      screen.getByRole("button", { name: /approve high-value total ₹2400\.00/i }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /place simulated order/i })).toBeDisabled();

    // 3. After second approval, Place Order becomes enabled.
    const approved: HighValueApprovalResponse = {
      confirmation_id: hvPreview.confirmation_id,
      status: "HIGH_VALUE_APPROVED",
      total_inr: 2400,
      expires_at: hvPreview.expires_at,
      high_value_approved_at: new Date().toISOString(),
      next_step: "CALL_PLACE_ORDER",
    };
    rerender(
      <CartPanel
        cart={baseCart}
        loading={false}
        preview={hvPreview}
        hvApproval={approved}
        busyAction={null}
        error={null}
        onUpdateQty={noop}
        onRemoveItem={noop}
        onClearCart={noop}
        onPreview={noop}
        onApproveHighValue={noop}
        onPlaceOrder={noop}
      />,
    );
    expect(screen.getByRole("button", { name: /place simulated order/i })).toBeEnabled();
  });

  it("renders order timeline and disables Cancel when order is not cancellable", () => {
    const order: OrderDetail = {
      order_id: "ord_1",
      order_number: "TWG-ABC12345",
      status: "PREPARING",
      cancellable: false,
      restaurant: { id: "R001", name: "Chaat Hub 1", city: "Bengaluru" },
      items: [
        {
          dish_id: "D0001",
          name: "Masala Dosa",
          quantity: 1,
          unit_price_inr: 250,
          line_total_inr: 250,
        },
      ],
      pricing: { subtotal_inr: 250, delivery_fee_inr: 0, tax_inr: 0, total_inr: 250 },
      eta: { prep_minutes: 15, travel_minutes: 10, estimated_eta_minutes: 25 },
      placed_at: new Date().toISOString(),
      cancelled_at: null,
      cancel_reason: null,
      events: [
        {
          sequence: 1,
          from_status: null,
          to_status: "PLACED",
          actor_type: "USER",
          reason: null,
          occurred_at: new Date().toISOString(),
        },
        {
          sequence: 2,
          from_status: "PLACED",
          to_status: "PREPARING",
          actor_type: "SYSTEM_SIMULATOR",
          reason: null,
          occurred_at: new Date().toISOString(),
        },
      ],
      simulation_notice: "Simulated order only — no real payment or delivery.",
    };

    render(
      <OrdersPanel
        orders={[order]}
        loading={false}
        error={null}
        onRefresh={() => {}}
        onCancelOrder={async () => {}}
      />,
    );
    expect(screen.getByText("TWG-ABC12345")).toBeInTheDocument();
    expect(screen.getByText("PLACED")).toBeInTheDocument();
    expect(screen.getAllByText("PREPARING").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("button", { name: /cannot cancel/i })).toBeDisabled();
  });
});
