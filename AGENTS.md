# AGENTS.md — earnings-options desk (TDD v2.1 rev3)

Read this before you write code. The design is `docs/TDD-v2.1-rev3.md`
(section numbers below refer to it). Submission deadline 16:30 ET; no integration changes after 16:20.

## Setup
```
uv sync --all-extras          # Python 3.12, lockfile uv.lock (A0 owns pyproject/lockfile)
uv run pytest                 # all tests
uv run python fixtures/build_fixtures.py   # regenerate WF-0/GF fixtures (A0 only)
```

## Ownership (disjoint directories, 14.4)
| Ticket | Dir | Workstream |
|---|---|---|
| A0 contracts, fixtures | `desk/contracts`, `fixtures/`, `pyproject.toml`, `uv.lock`, `config/` | B |
| A1 calendar | `desk/providers/events` | A |
| A2 market data + lake | `desk/providers/market`, `desk/lake` | A |
| A3 research | `desk/research` | A |
| A4 models | `desk/models` | A |
| A5 policies | `desk/policy` | A |
| A6 forecasts | `desk/forecast` | A |
| A7 state | `desk/state` | B |
| A8 execution + replay engine | `desk/execution` | B |
| A9 evaluator, labels, sealing | `desk/evaluation` | B |
| A10 CLI | `desk/cli` | B |
| A11 inspector | `ui/` | B |
| A12 CI | `.github/`, `tests/acceptance`, `.importlinter` | B |
| A13 adversarial QA | `tests/adversarial` (hidden oracle lives OUTSIDE the repo) | B |

Never edit another ticket's directory. Contract changes: open a GitHub issue labeled `contract-change`.
v1 contracts are additive-only after 11:45 (new optional fields at the end, with defaults).

## The contracts you build against (`desk/contracts`)
- `types.py`: section 5.2 records plus `LegQuote`, `PlannedEvent`, `ActualRelease`, `ArmDecision`,
  `OpportunityPlan`, `Authorization`, `Deny`, `BrokerEvent`, `JournalEvent`, `AccountState`, `DecisionRecord`,
  `Label`, `ReleasedLabel`, `MoveForecast` (8.3), `SourceVersion` (4.3), `RunCard`.
- `enums.py`: `Policy`, `Arm`, `PrimaryReason` (11.3, exactly one per row), `Flag` (stackable), `JournalKind`,
  `QueuePriority` (10.8), `Verdict` (18.8) …
- `money.py`: THE pricing/sizing formulas (7.4, 10.2). A5 and A8 both call these; nobody re-implements them.
  `limit_price`, `always_buy_limit`, `surplus_h`, `size_quantity`, `reservation_usd`, `entry_cost_usd`,
  `exit_proceeds_usd`, `package_return`, `fee_per_package_side`.
- `canonical.py`: canonical JSON + `intent_id`, `broker_event_id`, `snapshot_id_for`, `content_hash`.
- `codec.py`: `from_dict(cls, d)` decodes canonical JSON back into dataclasses.
- `protocols.py`: ports. Workstream A implements:
  - `DecisionProvider.plans(events) -> list[OpportunityPlan]` (A5): contract selection, eligibility, V, L and a
    proposed q per arm (`size_quantity(..., cash_avail=C_pos)`); the governor re-sizes with real cash.
    Also produce plans for Train/Validation events: A9 builds labels from `OpportunityPlan.legs/p0/u`.
  - `QuoteFrameSource.leg_quote(leg, frame_end) -> LegQuote | None` (A2): 6.4 carry-forward applied;
    `status=ZERO_BID` for a shown bid 0 with size 0; `None` when no admissible quote.
  - `DailyBarSource.close(issuer, session)` (A2), `EventCalendar.events(partitions)` (A1), `AsOfView` (A2).
- `config.py`: `load_config()` -> typed `Config` (`cfg.mandate.fee_side_usd`, `cfg.mandate.position_cap_usd` …);
  `cfg.get("selection.funded_max_spread")` for anything untyped.
- `fixture.py`: `load_fixture("WF-0" | "GF-1" | "GF-2" | "GF-3")` -> plans, quote/bar sources, expected values.
- `env.py`: env-var names, collection names, run-directory file names (16.3).

## WF-0 (14.9) — start here
`fixtures/wf0/wf0.json`: one synthetic AMC event (WFZ, S = 2025-10-27, N = 2025-10-28), notice, all
timestamps, benchmark legs K=100 at 15:30 vs execution legs K=105 at 15:45, frames 15:45/46/47/48 (A above L at
15:46; deadline-inclusive fill at 15:47; 15:48 outside the window), two-frame exit, one expiry (PRICE_ONLY), five
arm decisions, move forecasts, closes, and hand-computed expected journals, ROI, labels, WIS and funnel.
Consumers merge when their tests pass against WF-0.

## Information boundary (4.5, 4.6, 14.5)
- Only `desk.evaluation` opens the outcome store; `DESK_OUTCOME_DB` is set only for the evaluator process.
- `desk.policy`, `desk.research`, `desk.forecast` must not import `desk.execution`.
- Decision-side code must not import `desk.evaluation`.
- A4 reads training labels ONLY from the released-labels file (`DESK_RELEASED_LABELS`, written by A9).
- Enforced by import-linter in CI (`.importlinter`).

## Conventions
UTC tz-aware datetimes everywhere; ET only via `desk.contracts.clock.et(session, "15:45")`.
Prices `Decimal` USD/share (never float); journal cash is signed int cents.
Account ids: `account_id_for(policy, arm)` -> `"THROUGH:CHALLENGER"`.
Secrets: env vars only, never logged/committed/written to run cards (local CLI, NOT FOR DEPLOYMENT).
SQLite: use journal_mode=DELETE on macOS (WAL has caused SIGBUS crashes on macOS).

## Factories Workstream A must expose (historical replay wiring, used by `desk replay --mode historical`)
Each takes the loaded `Config` and returns an object implementing the contracts protocol:
| Function | Returns | Owner |
|---|---|---|
| `desk.providers.events.calendar:load_calendar(cfg)` | `EventCalendar` (`.events(partitions) -> list[PlannedEvent]`) | A1 |
| `desk.lake.sources:open_quote_source(cfg)` | `QuoteFrameSource` (execution/evaluator side only) | A2 |
| `desk.lake.sources:open_bar_source(cfg)` | `DailyBarSource` | A2 |
| `desk.policy.provider:build_provider(cfg, *, run_id, mode)` | `DecisionProvider` (`.plans(events) -> list[OpportunityPlan]`, all 5 arms x both policies) | A5 |
| `desk.forecast.store:load_move_forecasts(cfg)` | `list[MoveForecast]` (AGENT + HIST_BASELINE) | A6 |

CLI entry points for A-owned commands (signature `fn(args, cfg) -> int`) are listed in `docs/CLI_TARGETS.md`.
Until a factory exists, the B-side runs on fixtures only; G2 needs A1, A2, A5 factories for NXPI-2025Q3.

## What Workstream B provides to A
- `desk.contracts` (this file), WF-0 + GF fixtures.
- Labels for training: A9 writes `DESK_RELEASED_LABELS`; read with `desk.contracts.released.read_released_labels()`.
  A9 builds labels from your Train/Validation `OpportunityPlan`s (legs, p0, s0, u) + `QuoteFrameSource` + `DailyBarSource`.
- Replay engine `desk.execution.engine.run_replay(plans, quotes, cfg, run_id=..., mode=...)`: governor sizing,
  fills, journal, decisions, NAV. You never size or fill orders yourself.
