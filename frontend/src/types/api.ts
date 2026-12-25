export type Diet = "jain" | "veg" | "eggetarian" | "nonveg";

export const CANONICAL_ALLERGENS = [
  "dairy",
  "egg",
  "gluten",
  "peanut",
  "shellfish",
  "soy",
  "tree_nut",
] as const;

export const SUPPORTED_CITIES = [
  "Bengaluru",
  "Chennai",
  "Delhi",
  "Hyderabad",
  "Mumbai",
  "Pune",
] as const;

export interface ApiErrorPayload {
  error: {
    code: string;
    message: string;
    retryable?: boolean;
    details?: Record<string, unknown>;
  };
}

export interface ProfileAddress {
  city: string;
  address_line: string | null;
  lat: number;
  lng: number;
  using_city_centroid: boolean;
}

export interface Profile {
  user_id: string;
  diet: Diet;
  canonical_allergens: string[];
  raw_allergens: string[];
  unsupported_allergens: string[];
  default_budget_inr: number | null;
  profile_version: number;
  default_address: ProfileAddress | null;
  invalidated_confirmations?: number;
}

export interface AuthResponse {
  token: string;
  user_id: string;
  profile?: Profile;
}

export interface DishSummary {
  id?: string;
  dish_id?: string;
  restaurant_id?: string;
  name: string;
  veg_type: "veg" | "egg" | "nonveg";
  jain_friendly: boolean;
  spice_level: number;
  price_inr: number;
  prep_minutes: number;
  estimated_eta_minutes: number;
  rating: number;
  allergens: string[];
  duplicate_name_notice?: boolean;
  relevance_score?: number;
  recommendation_reasons?: string[];
}

export function getDishId(dish: { id?: string; dish_id?: string }): string {
  return dish.dish_id ?? dish.id ?? "";
}

export interface RestaurantCard {
  restaurant_id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  price_band: number;
  is_open: boolean;
  accepts_orders: boolean;
  open_hours: string;
  distance_km: number;
  travel_minutes: number;
  estimated_eta_minutes: number;
  min_price_inr: number;
  using_city_centroid: boolean;
  matching_dish_count: number;
  relevance_score: number;
  recommendation_reasons: string[];
  top_dishes: DishSummary[];
}

export interface ConflictAlternative {
  relaxation: string;
  matching_dish_count: number;
  sample_dishes: Array<{
    dish_id: string;
    dish_name: string;
    restaurant_id: string;
    restaurant_name: string;
    cuisine: string;
    price_inr: number;
    estimated_eta_minutes: number;
  }>;
}

export interface ConflictSummary {
  reason_code: string;
  hard_constraints_preserved: {
    city: string;
    effective_diet: string;
    effective_excluded_allergens: string[];
    open_only: boolean;
  };
  constraint_counts: Record<string, number>;
  negotiable_alternatives: ConflictAlternative[];
  requires_user_confirmation_to_relax: boolean;
}

export interface RestaurantSearchResponse {
  results: RestaurantCard[];
  total_count: number;
  availability_mode: string;
  conflict_summary?: ConflictSummary;
  allergen_disclaimer: string;
}

export interface MenuResponse {
  restaurant: {
    restaurant_id: string;
    name: string;
    city: string;
    cuisine: string;
    rating: number;
    open_hours: string;
    is_open: boolean;
    accepts_orders: boolean;
  };
  items: DishSummary[];
  total_count: number;
  allergen_disclaimer: string;
}

export interface CartItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price_inr: number;
  line_total_inr: number;
  veg_type: "veg" | "egg" | "nonveg";
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
}

export interface CartSnapshot {
  cart_id: string;
  cart_version: number;
  status: string;
  restaurant: {
    id: string;
    name: string;
    city: string;
    cuisine: string;
    open_hours: string;
    is_open: boolean;
    accepts_orders: boolean;
  } | null;
  items: CartItem[];
  pricing: {
    subtotal_inr: number;
    delivery_fee_inr: number;
    tax_inr: number;
    total_inr: number;
  };
  eta: {
    prep_minutes: number;
    travel_minutes: number;
    estimated_eta_minutes: number;
    distance_km: number;
    using_city_centroid: boolean;
  } | null;
  constraints: {
    profile_diet: string;
    effective_diet: string;
    effective_excluded_allergens: string[];
    unsupported_allergens: string[];
    profile_budget_inr: number | null;
    explicit_max_total_inr: number | null;
    explicit_max_eta_minutes: number | null;
    budget_override_authorized: boolean;
    requires_high_value_approval: boolean;
  };
  active_confirmation: {
    id: string;
    status: string;
    expires_at: string;
    requires_high_value_approval: boolean;
  } | null;
  allergen_disclaimer: string;
}

export interface PreviewOrderResponse {
  confirmation_id: string;
  status: string;
  expires_at: string;
  cart_version: number;
  cart_hash: string;
  restaurant: {
    id: string;
    name: string;
    city: string;
    open_hours: string;
  };
  items: Array<{
    dish_id: string;
    name: string;
    quantity: number;
    unit_price_inr: number;
    line_total_inr: number;
    allergens: string[];
  }>;
  pricing: {
    subtotal_inr: number;
    delivery_fee_inr: number;
    tax_inr: number;
    total_inr: number;
  };
  eta: {
    prep_minutes: number;
    travel_minutes: number;
    estimated_eta_minutes: number;
    distance_km: number;
    using_city_centroid: boolean;
  };
  requires_high_value_approval: boolean;
  next_step: string;
  allergen_disclaimer: string;
}

export interface HighValueApprovalResponse {
  confirmation_id: string;
  status: string;
  total_inr: number;
  expires_at: string;
  high_value_approved_at: string;
  next_step: string;
}

export interface OrderEventEntry {
  sequence: number;
  from_status: string | null;
  to_status: string;
  actor_type: string;
  reason: string | null;
  occurred_at: string;
}

export interface OrderDetail {
  order_id: string;
  order_number: string;
  status: string;
  cancellable: boolean;
  restaurant: {
    id: string;
    name: string;
    city: string;
  };
  items: Array<{
    dish_id: string;
    name: string;
    quantity: number;
    unit_price_inr: number;
    line_total_inr: number;
  }>;
  pricing: {
    subtotal_inr: number;
    delivery_fee_inr: number;
    tax_inr: number;
    total_inr: number;
  };
  eta: {
    prep_minutes: number;
    travel_minutes: number;
    estimated_eta_minutes: number;
  };
  placed_at: string;
  cancelled_at: string | null;
  cancel_reason: string | null;
  events: OrderEventEntry[];
  simulation_notice: string;
}

export interface OrdersListResponse {
  orders: OrderDetail[];
  total_count: number;
  limit: number;
  offset: number;
}

export interface ToolTraceEntry {
  tool_name: string;
  arguments: Record<string, unknown>;
  is_error: boolean;
  error_code: string | null;
  summary: string;
  duration_ms?: number;
}

export interface ThreadSummary {
  thread_id: string;
  last_event_seq: number;
  created_at: string;
  updated_at: string;
}

export interface ChatMessageEntry {
  role: "user" | "assistant";
  content: string;
  turn_id: string;
}

export interface ThreadMessagesResponse {
  thread_id: string;
  phase: string;
  pending_question: string | null;
  last_order_id: string | null;
  has_pending_confirmation: boolean;
  pending_confirmation_total_inr: number | null;
  requires_high_value_approval: boolean;
  messages: ChatMessageEntry[];
  cart_snapshot: CartSnapshot;
}

export interface TurnResult {
  thread_id: string;
  turn_id: string;
  phase: string;
  reply: string;
  pending_question: string | null;
  last_order_id: string | null;
  has_pending_confirmation: boolean;
  pending_confirmation_total_inr: number | null;
  requires_high_value_approval: boolean;
  tool_trace: ToolTraceEntry[];
  cart_snapshot: CartSnapshot | null;
  preview_snapshot: Omit<PreviewOrderResponse, "confirmation_id"> | null;
  order_snapshot: OrderDetail | null;
  stopped_reason: string;
}

export interface PreferenceMemory {
  has_history: boolean;
  order_count: number;
  favorite_restaurant: {
    restaurant_id: string;
    name: string;
    cuisine: string;
    city: string;
    order_count: number;
  } | null;
  favorite_cuisine: string | null;
  usual_order_hour_ist: number | null;
  typical_spend_inr: number | null;
  preferred_spice_level: number | null;
  memory_cleared_at: string | null;
}

export interface UsualOrderItem {
  dish_id: string;
  name: string;
  veg_type: "veg" | "egg" | "nonveg";
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price_inr: number;
  suggested_quantity: number;
  line_total_inr: number;
  prep_minutes: number;
  estimated_eta_minutes: number;
}

export interface UsualOrderSuggestion {
  restaurant: {
    restaurant_id: string;
    name: string;
    city: string;
    cuisine: string;
    open_hours: string;
    is_open: boolean;
  };
  items: UsualOrderItem[];
  skipped_items: Array<{
    dish_id: string;
    name: string;
    reasons: string[];
  }>;
  estimated_subtotal_inr: number;
  estimated_eta_minutes: number;
  order_count_from_restaurant: number;
}

export interface UsualOrderResponse {
  available: boolean;
  reason: string | null;
  auto_order: boolean;
  requires_user_confirmation: boolean;
  unsupported_allergens?: string[];
  allergen_disclaimer: string;
  suggestion: UsualOrderSuggestion | null;
}

export interface OrderSseEventPayload extends OrderEventEntry {
  order_id: string;
  order_number: string;
  status: string;
  cancellable: boolean;
}

export interface WeatherContext {
  city: string;
  temperature_c: number;
  weather_code: number;
  condition: "rainy" | "hot" | "cool" | "pleasant";
  label: string;
  preferred_cuisines: string[];
  note: string;
  source: string;
}

export interface TimeOfDaySuggestionCard extends RestaurantCard {
  meal_slot_match: boolean;
  weather_match?: boolean;
}

export interface TimeOfDayResponse {
  meal_slot: string;
  greeting: string;
  local_time_ist: string;
  timezone: string;
  preferred_cuisines: string[];
  weather?: WeatherContext | null;
  auto_order: boolean;
  requires_user_confirmation: boolean;
  blocked_reason: string | null;
  unsupported_allergens: string[];
  allergen_disclaimer: string;
  suggestions: TimeOfDaySuggestionCard[];
}

export interface VoiceTokenResponse {
  url: string;
  token: string;
  room_name: string;
  identity: string;
  thread_id: string;
  expires_in_seconds: number;
}

export interface VoiceUtteranceResponse {
  committed: boolean;
  guard_blocked: boolean;
  voice_assessment: {
    safe_to_commit: boolean;
    reason: string | null;
    requires_readback: boolean;
    sanitized_text: string;
    confidence: number | null;
    is_final: boolean;
  };
  spoken_reply: string;
  phase: string;
  cart_snapshot: CartSnapshot | null;
  turn_result: TurnResult | null;
}

export interface GroupOrderEntry {
  id: string;
  dish_id: string;
  dish_name: string;
  veg_type: string;
  allergens: string[];
  participant_name: string;
  quantity: number;
  unit_price_inr: number;
  line_total_inr: number;
  is_mine: boolean;
}

export interface GroupOrderSplit {
  participant_name: string;
  item_count: number;
  subtotal_inr: number;
  is_host: boolean;
}

export interface GroupOrderHostSession {
  session_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: "OPEN" | "LOCKED" | "ORDERED" | "EXPIRED";
  expires_at: string;
  total_inr: number;
  entries: GroupOrderEntry[];
  splits: GroupOrderSplit[];
  share_token?: string;
}

export interface GroupOrderDish {
  id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price_inr: number;
  prep_minutes: number;
  rating: number;
}

export interface GroupOrderPublicView {
  session_id: string;
  status: "OPEN" | "LOCKED" | "ORDERED" | "EXPIRED";
  expires_at: string;
  restaurant: {
    id: string;
    name: string;
    city: string;
    cuisine: string;
    rating: number;
    is_open: boolean;
  };
  policy: {
    diet: string;
    excluded_allergens: string[];
  };
  dishes: GroupOrderDish[];
  entries: GroupOrderEntry[];
  splits: GroupOrderSplit[];
  total_inr: number;
  allergen_disclaimer: string;
  participant_token?: string;
}
