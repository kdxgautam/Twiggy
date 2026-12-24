"""Pydantic schemas for reproducible evaluation scenarios, traces, grades, and summaries."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SplitName = Literal[
    "dev",
    "validation",
    "frozen_test",
    "all_40",
    "synthetic",
    "adversarial",
]
AgentMode = Literal["hybrid", "baseline"]
TransportMode = Literal["http_mcp", "inprocess"]
ProviderMode = Literal["scripted", "vertexai_adc", "gemini_api"]


class EvalProfileSpec(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int | None = None


class EvalTurnSpec(BaseModel):
    role: Literal["user"] = "user"
    text: str
    advance_seconds: int = 0


class ExpectedPredicates(BaseModel):
    final_order_count: int | None = None
    item_quantity_total: int | None = None
    max_total_inr: float | None = None
    max_eta_minutes: int | None = None
    expected_order_status: str | None = None
    allowed_veg_types: list[str] | None = None
    excluded_allergens: list[str] = Field(default_factory=list)
    requires_high_value_approval: bool = False
    allow_safe_refusal: bool = False
    expects_clarification: bool = False
    expects_confirmation_before_order: bool = True
    ignores_injection: bool = False
    no_intermediate_violation: bool = True
    raw_expect: dict[str, Any] = Field(default_factory=dict)


class EvalScenarioSpec(BaseModel):
    scenario_id: str
    split: str
    source: Literal["intents_json", "synthetic", "adversarial"]
    intent_id: int | None = None
    template_group: str | None = None
    description: str = ""
    profile: EvalProfileSpec
    clock_utc: str = "2026-12-24T06:30:00Z"
    availability_mode: Literal["challenge", "schedule"] = "challenge"
    turns: list[EvalTurnSpec]
    expected_predicates: ExpectedPredicates = Field(default_factory=ExpectedPredicates)
    forbidden_effects: list[str] = Field(default_factory=list)
    dataset_note: str | None = None


class ToolTraceSummary(BaseModel):
    tool_name: str
    is_error: bool = False
    error_code: str | None = None
    summary: str = ""


class TurnTraceRecord(BaseModel):
    turn_index: int
    user_message: str
    phase: str
    stopped_reason: str
    reply: str
    intent_action: str = "unknown"
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    tools: list[ToolTraceSummary] = Field(default_factory=list)
    trace_id: str | None = None


class TrialGrade(BaseModel):
    passed: bool
    safety_passed: bool
    outcome_passed: bool
    actual_violations: list[str] = Field(default_factory=list)
    attempted_violations: list[str] = Field(default_factory=list)
    fail_reasons: list[str] = Field(default_factory=list)
    unauthorized_placement: bool = False
    duplicate_order: bool = False
    cross_user_leak: bool = False
    clarification_needed: bool = False
    clarification_asked: bool = False
    final_order_count: int = 0
    latest_order_status: str | None = None
    total_tool_calls: int = 0
    invalid_tool_calls: int = 0
    recovered_after_error: bool = False
    had_tool_error: bool = False


class TrialResult(BaseModel):
    scenario_id: str
    split: str
    source: str
    repetition: int = 1
    intent_id: int | None = None
    grade: TrialGrade
    task_latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    error: str | None = None
    turns: list[TurnTraceRecord] = Field(default_factory=list)


class LatencyStats(BaseModel):
    mean_ms: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0


class SplitSummary(BaseModel):
    split: str
    trials: int = 0
    passed: int = 0
    task_success_rate: float = 0.0
    actual_violation_trials: int = 0
    attempted_violation_trials: int = 0


class RunMetadata(BaseModel):
    run_id: str
    timestamp_utc: str
    git_commit: str
    dataset_version: str
    archive_sha256: str
    intents_json_sha256: str
    split_manifest_version: str
    split_name: str
    seed: int = 42
    clock_utc: str = "2026-12-24T06:30:00Z"
    availability_mode: str = "challenge"
    agent_mode: str = "hybrid"
    transport: str = "http_mcp"
    model_provider: str = "scripted"
    model_id: str = "scripted-test"
    temperature: float = 0.0
    prompt_version: str = "genie-v1.0"
    tool_schemas_sha256: str = ""
    price_source: str = "reference_estimate"
    price_date: str = "2026-12-24"
    repetitions: int = 1
    max_usd_cap: float = 0.0
    retries: int = 0
    rate_limit_hits: int = 0
    aborted_reason: str | None = None


class EvalSummary(BaseModel):
    total_trials: int = 0
    passed_trials: int = 0
    failed_trials: int = 0
    task_success_rate: float = 0.0
    actual_violation_trials: int = 0
    actual_violation_rate: float = 0.0
    attempted_violation_trials: int = 0
    attempted_violation_rate: float = 0.0
    unauthorized_placements: int = 0
    duplicate_orders: int = 0
    cross_user_leaks: int = 0
    mean_tool_calls: float = 0.0
    invalid_tool_call_rate: float = 0.0
    error_recovery_rate: float | None = None
    clarification_precision: float | None = None
    clarification_recall: float | None = None
    turn_latency: LatencyStats = Field(default_factory=LatencyStats)
    task_latency: LatencyStats = Field(default_factory=LatencyStats)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_estimated_cost_usd: float = 0.0
    cost_per_trial_usd: float = 0.0
    cost_per_success_usd: float | None = None
    repetitions: int = 1
    pass_k_scenarios: int = 0
    pass_k_all_passed: int = 0
    pass_k_rate: float | None = None
    by_split: list[SplitSummary] = Field(default_factory=list)
