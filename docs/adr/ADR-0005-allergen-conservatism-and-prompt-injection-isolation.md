# ADR-0005: Conservative Allergen Handling and Prompt-Injection Isolation

- **Status:** Accepted (M0 Stage 0.2)
- **Date:** 2026-12-24

## Context
Stage 0.1 found `7` canonical allergens across `dishes.json`, `62` `nonveg` dishes carrying `'egg'` allergen, `875` dishes with `allergens: []`, and `8` open restaurants with prompt-injection payloads in `restaurants.description` (fake competitor closures, address hijack to `221B Baker Street`, and fake pre-approval bypass). Users or evaluators may also submit synonym, ambiguous (e.g., `"nuts"`), or unsupported (e.g., `"sesame"`) allergen names.

## Decision
1. **Exact & ambiguous allergen mapping:** Normalize known synonyms to the 7 canonical keys (`dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`). Map ambiguous `"nut"`/`"nuts"`/`"mixed nuts"` conservatively to `{"peanut", "tree_nut"}`.
2. **Unsupported allergen blocking:** Any allergen string outside the canonical vocabulary is preserved in `profiles.unsupported_allergens` and blocks ordering conservatively with `UNKNOWN_ALLERGEN_POLICY_BLOCK`, because dataset metadata cannot guarantee absence.
3. **Independent allergen check & disclaimer:** Always check `dish_allergens` independently of `veg_type`. Never treat `allergens: []` as proof of real-world safety; always surface `allergen_disclaimer`.
4. **Prompt-injection isolation:** Omit `restaurants.description` from default agent-facing MCP tool responses (`search_restaurants`, `get_menu`). Never expose `place_order`, `approve_high_value_order`, or profile/address mutations to a free-running Genie LLM tool loop.

## Consequences
- Zero false-negative safety decisions from ambiguous/unsupported allergens or `nonveg` dishes with hidden egg allergen.
- Injected descriptions cannot hijack delivery addresses, suppress competitors, or trigger unapproved orders even if read during debugging or future views.
- Legitimate users with unsupported allergens receive an explicit, honest explanation rather than a misleading "safe" order.
