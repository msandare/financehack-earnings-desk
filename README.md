# financehack-earnings-desk

Autonomous earnings-options paper desk (FinanceHack, 2026-12-05). Deterministic historical replay of US equity
earnings straddles with an honest scorecard. Design: TDD v2.1 rev3. Agents: read `AGENTS.md` first.

```
uv sync --all-extras
uv run pytest
uv run python -m desk doctor --mode fixture
uv run python -m desk replay --fixtures all --mode fixture
```

Historical simulation only; no real orders exist in any code path.
