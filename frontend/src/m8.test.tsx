import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { streamOrderEvents } from "./api/sse";
import { ProfileModal } from "./components/ProfileModal";
import { applyOrderEvent } from "./hooks/useOrderLiveStream";
import type { OrderDetail, PreferenceMemory, Profile } from "./types/api";

const baseOrder: OrderDetail = {
  order_id: "ord-1",
  order_number: "TWG-0001",
  status: "PLACED",
  cancellable: true,
  restaurant: { id: "R001", name: "Spice Route", city: "Bengaluru" },
  items: [
    {
      dish_id: "D0001",
      name: "Dal Tadka",
      quantity: 1,
      unit_price_inr: 200,
      line_total_inr: 200,
    },
  ],
  pricing: { subtotal_inr: 200, delivery_fee_inr: 0, tax_inr: 0, total_inr: 200 },
  eta: { prep_minutes: 15, travel_minutes: 10, estimated_eta_minutes: 25 },
  placed_at: "2026-12-24T06:30:00Z",
  cancelled_at: null,
  cancel_reason: null,
  events: [
    {
      sequence: 1,
      from_status: null,
      to_status: "PLACED",
      actor_type: "USER",
      reason: "Order placed",
      occurred_at: "2026-12-24T06:30:00Z",
    },
  ],
  simulation_notice: "Simulated order only.",
};

const baseProfile: Profile = {
  user_id: "user-1",
  diet: "veg",
  canonical_allergens: ["peanut"],
  raw_allergens: ["peanut"],
  unsupported_allergens: [],
  default_budget_inr: 500,
  profile_version: 1,
  default_address: {
    city: "Bengaluru",
    address_line: null,
    lat: 12.9716,
    lng: 77.5946,
    using_city_centroid: true,
  },
};

const samplePrefs: PreferenceMemory = {
  has_history: true,
  order_count: 3,
  favorite_restaurant: {
    restaurant_id: "R001",
    name: "Spice Route",
    cuisine: "North Indian",
    city: "Bengaluru",
    order_count: 2,
  },
  favorite_cuisine: "North Indian",
  usual_order_hour_ist: 12,
  typical_spend_inr: 240,
  preferred_spice_level: 3,
  memory_cleared_at: null,
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("M8 live order SSE and preference memory", () => {
  it("streams order_snapshot, order_event, and terminal with Last-Event-ID header", async () => {
    const ssePayload = [
      'id: 2\nevent: order_event\ndata: {"order_id":"ord-1","order_number":"TWG-0001","status":"ACCEPTED","cancellable":true,"sequence":2,"from_status":"PLACED","to_status":"ACCEPTED","actor_type":"SYSTEM_SIMULATOR","reason":"auto","occurred_at":"2026-12-24T06:30:30Z"}\n\n',
      'id: 5\nevent: terminal\ndata: {"order_id":"ord-1","order_number":"TWG-0001","status":"DELIVERED","final_sequence":5,"occurred_at":"2026-12-24T06:55:00Z"}\n\n',
    ].join("");

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(ssePayload, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    const frames: Array<{ id?: string; event: string }> = [];
    await streamOrderEvents("ord-1", {
      afterSequence: 1,
      onFrame: (f) => frames.push({ id: f.id, event: f.event }),
    });

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const reqInit = fetchSpy.mock.calls[0]?.[1];
    const headers = reqInit?.headers as Headers;
    expect(headers.get("Last-Event-ID")).toBe("1");
    expect(frames).toEqual([
      { id: "2", event: "order_event" },
      { id: "5", event: "terminal" },
    ]);
  });

  it("merges incremental order events in sequence order without duplicates", () => {
    const updated = applyOrderEvent(baseOrder, {
      order_id: "ord-1",
      order_number: "TWG-0001",
      status: "PREPARING",
      cancellable: false,
      sequence: 3,
      from_status: "ACCEPTED",
      to_status: "PREPARING",
      actor_type: "SYSTEM_SIMULATOR",
      reason: "auto",
      occurred_at: "2026-12-24T06:31:30Z",
    });
    expect(updated.status).toBe("PREPARING");
    expect(updated.cancellable).toBe(false);
    expect(updated.events.map((e) => e.sequence)).toEqual([1, 3]);
  });

  it("displays preference memory and triggers clear memory in ProfileModal", async () => {
    const onClear = vi.fn().mockResolvedValue(undefined);
    render(
      <ProfileModal
        open={true}
        profile={baseProfile}
        preferences={samplePrefs}
        onClearPreferences={onClear}
        onClose={() => {}}
        onSaved={() => {}}
      />,
    );

    expect(screen.getByText(/Preference Memory/i)).toBeInTheDocument();
    expect(screen.getByText(/Spice Route \(2x\)/i)).toBeInTheDocument();
    expect(screen.getByText(/₹240.00/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Clear memory/i }));
    await waitFor(() => expect(onClear).toHaveBeenCalledTimes(1));
    expect(
      await screen.findByText(/Preference memory cleared/i),
    ).toBeInTheDocument();
  });
});
