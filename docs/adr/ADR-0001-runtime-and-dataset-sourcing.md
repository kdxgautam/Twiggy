# ADR-0001: Runtime Stack, Dataset Source of Truth, and Redistribution Policy

- **Status:** Accepted (M0 Stage 0.2)
- **Date:** 2026-12-24

## Context
The host machine currently has Python `3.14.11` and no `uv` installed, while the Master Plan baseline proposes Python `3.12` and `uv`. The supplied dataset zip (`1797832421911-twiggy_genie_v1.zip`, SHA-256 `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`) provides both JSON and CSV files (`0` parity diffs audited in Stage 0.1), contains `739` duplicate `(restaurant_id, name)` dish pairs, and has unverified public redistribution permissions.

## Decision
1. **Use Python `3.12` managed through `uv`** for reproducible dependency resolution and library compatibility (FastAPI, SQLAlchemy, LangGraph, official MCP SDK).
2. **Use `restaurants.json` and `dishes.json` as the dataset source of truth** (typed JSON; verified `0` diffs against CSVs).
3. **Preserve original string IDs (`R001`–`R120`, `D0001`–`D3000`) verbatim**, including all duplicate `(restaurant_id, name)` rows. Do **not** add a `UNIQUE(restaurant_id, name)` constraint on `dishes`.
4. **Exclude raw dataset archives and extracted dataset files from the public git repository** via `.gitignore` pending redistribution permission. Load data via `scripts/seed.py` accepting a local path or URL with SHA-256 verification and zip path-safety checks.

## Consequences
- `uv` (and its managed Python `3.12`) must be installed before M1 implementation begins.
- Catalogue queries, UI cards, and cart mutations always identify dishes by `dish.id` and display disambiguating attributes (`price`, `prep_minutes`, `spice_level`, `rating`) when names collide.
- Anyone cloning the public repo supplies or downloads the dataset archive to run `scripts/seed.py`.
