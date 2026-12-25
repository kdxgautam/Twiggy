import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { VoiceControl } from "./components/VoiceControl";
import type { Profile, TimeOfDayResponse } from "./types/api";

const connectMock = vi.fn().mockResolvedValue(undefined);
const disconnectMock = vi.fn().mockResolvedValue(undefined);
const setMicMock = vi.fn().mockResolvedValue(undefined);

vi.mock("livekit-client", () => ({
  RoomEvent: {
    TrackSubscribed: "trackSubscribed",
    TrackUnsubscribed: "trackUnsubscribed",
    ParticipantConnected: "participantConnected",
    ParticipantDisconnected: "participantDisconnected",
    ParticipantAttributesChanged: "participantAttributesChanged",
    Disconnected: "disconnected",
  },
  Track: { Kind: { Audio: "audio" } },
  Room: class MockRoom {
    localParticipant = { setMicrophoneEnabled: setMicMock };
    remoteParticipants = new Map();
    on = vi.fn();
    connect = connectMock;
    disconnect = disconnectMock;
  },
}));

const sampleProfile: Profile = {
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

const sampleTimeOfDay: TimeOfDayResponse = {
  meal_slot: "lunch",
  greeting: "Lunchtime picks tailored to your profile.",
  local_time_ist: "2026-12-24T13:00:00+05:30",
  timezone: "Asia/Kolkata",
  preferred_cuisines: ["North Indian", "South Indian"],
  auto_order: false,
  requires_user_confirmation: true,
  blocked_reason: null,
  unsupported_allergens: [],
  allergen_disclaimer: "Allergen metadata only.",
  suggestions: [
    {
      restaurant_id: "R001",
      name: "Spice Route",
      city: "Bengaluru",
      cuisine: "North Indian",
      rating: 4.5,
      price_band: 2,
      is_open: true,
      accepts_orders: true,
      open_hours: "10:00-22:00",
      distance_km: 1.2,
      travel_minutes: 5,
      estimated_eta_minutes: 20,
      min_price_inr: 180,
      using_city_centroid: true,
      matching_dish_count: 5,
      relevance_score: 0.9,
      recommendation_reasons: ["HIGH_RATING"],
      meal_slot_match: true,
      top_dishes: [
        {
          dish_id: "D0001",
          name: "Dal Tadka",
          veg_type: "veg",
          jain_friendly: true,
          spice_level: 2,
          price_inr: 180,
          prep_minutes: 15,
          estimated_eta_minutes: 20,
          rating: 4.6,
          allergens: [],
        },
      ],
    },
  ],
};

afterEach(() => {
  vi.clearAllMocks();
});

describe("M9 LiveKit voice control and time-of-day UI", () => {
  it("connects and disconnects a LiveKit voice room", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          url: "wss://test.livekit.cloud",
          token: "fake-lk-jwt",
          room_name: "twiggy-test-room",
          identity: "user-u1",
          thread_id: "thr-1",
          expires_in_seconds: 600,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const onEnded = vi.fn();
    render(<VoiceControl threadId="thr-1" onSessionEnded={onEnded} />);

    fireEvent.click(screen.getByRole("button", { name: /Start voice/i }));
    await waitFor(() => expect(connectMock).toHaveBeenCalledWith("wss://test.livekit.cloud", "fake-lk-jwt"));
    expect(setMicMock).toHaveBeenCalledWith(true);

    const endBtn = await screen.findByRole("button", { name: /End voice/i });
    fireEvent.click(endBtn);
    await waitFor(() => expect(disconnectMock).toHaveBeenCalledTimes(1));
    expect(onEnded).toHaveBeenCalledTimes(1);
  });

  it("renders IST mealtime picks without auto-ordering", async () => {
    const onQuickAdd = vi.fn().mockResolvedValue(undefined);
    render(
      <ChatWorkspace
        profile={sampleProfile}
        phase="INTAKE"
        messages={[]}
        lastTurnTraces={{}}
        pendingQuestion={null}
        sending={false}
        streamingReply=""
        streamingTools={[]}
        syncNotice={null}
        error={null}
        timeOfDay={sampleTimeOfDay}
        onFetchTimeOfDay={vi.fn().mockResolvedValue(undefined)}
        onQuickAddDish={onQuickAdd}
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
        onCancelTurn={vi.fn()}
      />,
    );

    expect(screen.getByText(/lunch picks \(Asia\/Kolkata\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Spice Route/)).toBeInTheDocument();
    expect(screen.getByText(/Never auto-orders/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Add to cart/i }));
    await waitFor(() => expect(onQuickAdd).toHaveBeenCalledWith("D0001"));
  });
});
