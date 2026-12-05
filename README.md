# financehack-earnings-desk

**Website:** https://msandare.github.io/financehack-earnings-desk/ · **Submission:** [SUBMISSION.md](SUBMISSION.md)

Autonomous earnings-options paper desk (FinanceHack, 2026-12-05). Deterministic historical replay of US equity
earnings straddles with an honest scorecard. Design: TDD v2.1 rev3. Agents: read `AGENTS.md` first.

```
uv sync --all-extras
uv run pytest
uv run python -m desk doctor --mode fixture
uv run python -m desk replay --fixtures all --mode fixture
```

Historical simulation only; no real orders exist in any code path.

## Workstream A (A1–A6)
Data, calendar, research, models, policies and move forecasts. Data inventory and caveats: `docs/DATA.md`
(data files are not committed; `data/MANIFEST.sha256` lists checksums relative to `DESK_DATA_ROOT`).
