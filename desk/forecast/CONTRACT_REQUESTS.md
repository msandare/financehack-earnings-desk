# A6 contract requests (to A0, label `contract-change`)

1. **Add `MoveForecast` to `desk/contracts`** (section 8.3). Provisional definition lives in
   `desk/forecast/record.py`. Two additive deviations from the plan text are requested:
   - `im_f: Decimal | None` (plan: `Decimal`). The benchmark can be missing: NXPI-2026-10-27 has no expiry
     within 21 days after N (7.1 NO_EXPIRY), and the prospective AVGO/COST events have no December OPRA
     quotes in the lake. Missing is recorded, never imputed.
   - `flags: tuple[str, ...] = ()` (additive, defaulted) for reason codes: `BASELINE_SUBSTITUTED`,
     `NO_HISTORY_SUPPORT`, `NO_POOL_SUPPORT`, `IM_F_MISSING[:reason]`, `CROSSING_QUANTILES`,
     `NEGATIVE_QUANTILE`, `NON_FINITE_QUANTILE`, `BAD_QUANTILE_KEYS`, `MISSING_QUANTILES`, `REFUSAL`,
     `CACHE_HIT`, `UNVERIFIED_CITATIONS_DROPPED=n`, `PROSPECTIVE`, `HORIZON_HOURS_TO_T_F=x`, `K=n`, `POOL_N=n`,
     `MOVES_BASIS=...`.
2. **Reason codes** to add to the enum: `IM_F_MISSING`, `NO_HISTORY_SUPPORT`, `NO_POOL_SUPPORT`,
   `SPEND_CAP_REACHED`, `UNVERIFIED_CITATIONS_DROPPED`.
3. **Note for A3 (research tools) and A2 (lake)**: Finnhub `datetime` is not UTC for Benzinga. Benzinga
   items are stamped with US/Eastern wall-clock (EDT, UTC-4) written as UTC, so e.g. "Texas Instruments Q3
   EPS $2.62 Beats" (released 20:01 UTC on 2026-10-21) carries 16:02 "UTC" and passes a naive
   `published < 15:30 ET` filter. Verified on TXN, WMT, AMD and DAL Oct-Nov 2026. `desk/forecast/tools.py`
   applies available_at = datetime + 4 h for Benzinga, + 0 for Yahoo, + 5 h (conservative) for other
   sources. `desk.research.search_news` should apply the same rule.
