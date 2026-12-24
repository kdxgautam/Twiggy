import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { parseSseFrames } from "./api/sse";
import type { CartSnapshot } from "./types/api";

function renderApp() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
}

const sampleProfile = {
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
};

const emptyCart: CartSnapshot = {
  cart_id: "c1",
  cart_version: 1,
  status: "ACTIVE",
  restaurant: null,
  items: [],
  pricing: { subtotal_inr: 0, delivery_fee_inr: 0, tax_inr: 0, total_inr: 0 },
  eta: null,
  constraints: {
    profile_diet: "veg",
    effective_diet: "veg",
    effective_excluded_allergens: ["peanut"],
    unsupported_allergens: [],
    profile_budget_inr: 500,
    explicit_max_total_inr: null,
    explicit_max_eta_minutes: null,
    budget_override_authorized: false,
    requires_high_value_approval: false,
  },
  active_confirmation: null,
  allergen_disclaimer: "Allergen metadata only.",
};

const cartWithItem: CartSnapshot = {
  ...emptyCart,
  cart_version: 2,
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
      quantity: 1,
      unit_price_inr: 250,
      line_total_inr: 250,
      veg_type: "veg",
      jain_friendly: false,
      spice_level: 3,
      allergens: ["dairy"],
      prep_minutes: 15,
    },
  ],
  pricing: { subtotal_inr: 250, delivery_fee_inr: 0, tax_inr: 0, total_inr: 250 },
};

function makeSseStream(chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
}

describe("SSE streaming, cancellation, and sync (M6 Stage 6.2)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("parses SSE frames cleanly across arbitrary split chunks", () => {
    const first = parseSseFrames('id: 101\nevent: tool_start\ndata: {"tool_name":"view');
    expect(first.frames).toHaveLength(0);
    expect(first.remainder).toContain("tool_start");

    const second = parseSseFrames(
      `${first.remainder}_cart"}\n\nid: 102\nevent: message_delta\ndata: {"delta":"Hi"}\n\n`,
    );
    expect(second.frames).toHaveLength(2);
    expect(second.frames[0]).toEqual({
      id: "101",
      event: "tool_start",
      data: { tool_name: "view_cart" },
    });
    expect(second.frames[1]).toEqual({
      id: "102",
      event: "message_delta",
      data: { delta: "Hi" },
    });
    expect(second.remainder).toBe("");
  });

  it("streams SSE turn events and updates the live cart panel", async () => {
    window.sessionStorage.setItem("twiggy_genie_auth_token", "fake-jwt-sse");
    let turnCompleted = false;
    let threadLoaded = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/profile")) {
        return new Response(JSON.stringify(sampleProfile), { status: 200 });
      }
      if (url.includes("/api/cart")) {
        return new Response(JSON.stringify(turnCompleted ? cartWithItem : emptyCart), {
          status: 200,
        });
      }
      if (url.includes("/api/chat/threads/thr_1/turns")) {
        turnCompleted = true;
        const stream = makeSseStream([
          `id: 101\nevent: tool_start\ndata: {"tool_name":"add_to_cart","arguments":{}}\n\n`,
          `id: 102\nevent: tool_end\ndata: {"tool_name":"add_to_cart","arguments":{},"is_error":false,"error_code":null,"summary":"Added 1 item"}\n\n`,
          `id: 103\nevent: cart_snapshot\ndata: ${JSON.stringify(cartWithItem)}\n\n`,
          `id: 104\nevent: message_delta\ndata: {"delta":"Added Masala Dosa to your cart."}\n\n`,
          `id: 105\nevent: done\ndata: {"turn_id":"turn_1","phase":"AWAITING_CONFIRMATION"}\n\n`,
        ]);
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      if (url.includes("/api/chat/threads/thr_1/messages")) {
        threadLoaded = true;
        return new Response(
          JSON.stringify({
            thread_id: "thr_1",
            phase: turnCompleted ? "AWAITING_CONFIRMATION" : "INTAKE",
            pending_question: null,
            last_order_id: null,
            has_pending_confirmation: turnCompleted,
            pending_confirmation_total_inr: turnCompleted ? 250 : null,
            requires_high_value_approval: false,
            messages: turnCompleted
              ? [
                  { role: "user", content: "Order Masala Dosa", turn_id: "turn_1" },
                  {
                    role: "assistant",
                    content: "Added Masala Dosa to your cart.",
                    turn_id: "turn_1",
                  },
                ]
              : [],
            cart_snapshot: turnCompleted ? cartWithItem : emptyCart,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/chat/threads")) {
        return new Response(
          JSON.stringify({
            threads: [
              {
                thread_id: "thr_1",
                last_event_seq: 1,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderApp();
    const input = await screen.findByLabelText(/message twiggy genie/i);
    await waitFor(() => expect(threadLoaded).toBe(true));
    fireEvent.change(input, { target: { value: "Order Masala Dosa" } });
    fireEvent.click(screen.getByRole("button", { name: /^send$/i }));

    expect(await screen.findByText(/added masala dosa to your cart/i)).toBeInTheDocument();
    expect((await screen.findAllByText("Chaat Hub 1")).length).toBeGreaterThan(0);
    expect(screen.getByText("add_to_cart")).toBeInTheDocument();
  });

  it("cancels an in-flight stream with non-rollback notice and notifies on manual cart edit", async () => {
    window.sessionStorage.setItem("twiggy_genie_auth_token", "fake-jwt-cancel");
    let messagesRefetchCount = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/api/profile")) {
        return new Response(JSON.stringify(sampleProfile), { status: 200 });
      }
      if (url.includes("/api/cart/items/D0001") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            ...cartWithItem,
            cart_version: 3,
            items: [{ ...cartWithItem.items[0], quantity: 2, line_total_inr: 500 }],
            pricing: { subtotal_inr: 500, delivery_fee_inr: 0, tax_inr: 0, total_inr: 500 },
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/cart")) {
        return new Response(JSON.stringify(cartWithItem), { status: 200 });
      }
      if (url.includes("/api/chat/threads/thr_2/turns")) {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      }
      if (url.includes("/api/chat/threads/thr_2/messages")) {
        messagesRefetchCount += 1;
        return new Response(
          JSON.stringify({
            thread_id: "thr_2",
            phase: "AWAITING_CONFIRMATION",
            pending_question: null,
            last_order_id: null,
            has_pending_confirmation: true,
            pending_confirmation_total_inr: 250,
            requires_high_value_approval: false,
            messages: [],
            cart_snapshot: cartWithItem,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/chat/threads")) {
        return new Response(
          JSON.stringify({
            threads: [
              {
                thread_id: "thr_2",
                last_event_seq: 1,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString(),
              },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    renderApp();
    const input = await screen.findByLabelText(/message twiggy genie/i);
    await waitFor(() => expect(messagesRefetchCount).toBeGreaterThanOrEqual(1));

    // Manual cart edit while agent confirmation is pending shows sync notice and refetches thread.
    const incBtn = await screen.findByRole("button", {
      name: /increase quantity of masala dosa/i,
    });
    const beforeRefetch = messagesRefetchCount;
    fireEvent.click(incBtn);
    expect(
      await screen.findByText(/manual cart edit invalidated the pending agent preview/i),
    ).toBeInTheDocument();
    await waitFor(() => expect(messagesRefetchCount).toBeGreaterThan(beforeRefetch));

    // Start streaming turn and click Stop -> honest non-rollback notice appears.
    fireEvent.change(input, { target: { value: "Search something" } });
    fireEvent.click(screen.getByRole("button", { name: /^send$/i }));
    const stopBtn = await screen.findByRole("button", { name: /stop/i });
    fireEvent.click(stopBtn);
    expect(await screen.findByText(/not rolled back/i)).toBeInTheDocument();
  });
});
