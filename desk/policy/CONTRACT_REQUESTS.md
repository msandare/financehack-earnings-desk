# Contract requests from A4/A5 (for A0)

1. **Reason codes**: A5 uses `desk/policy/reasons.py` (string constants mirroring 11.3). Please add to the A0 enum:
   `NON_POSITIVE_LIMIT` (7.4 "L <= 0 -> pass with a reason"), `INVALID_FORECAST` (7.8), `LABEL_NOT_AVAILABLE`
   (frozen artifact label cutoff not before t0), `LABEL_SPREAD_ONLY` (0.08 < s0 <= 0.25), and strike-skip reasons
   `MISSING_LEG`, `NO_QUOTE`, `BID_NOT_POSITIVE`, `ASK_BELOW_BID`, `SIZE_ZERO`.
2. **Canonical JSON**: `desk/policy/canonical.py` is a provisional stand-in (sorted keys, no whitespace, Decimal as
   str, UTC datetimes `YYYY-MM-DDTHH:MM:SS.ffffffZ`, floats refused). Replace with A0's when it lands; snapshot_id
   values will change if A0's rules differ.
3. **DecisionSnapshot.forecasts** values: `str(V)` (USD/share, 6 dp) or `{"unsupported": REASON}`. Only the three
   forecasting arms appear; PREMIUM_ONLY is a comparator and is reported in the decision record, not the snapshot.
4. **DecisionSnapshot.timing_class** is `Literal["CONFIRMED","INFERRED"]`; UNCONFIRMED events never reach a snapshot
   (NO_ADVANCE_SCHEDULE).
5. **account_id** convention used by A5 proposals: `"<POLICY>:<ARM>"`, e.g. `THROUGH:CHALLENGER`.
6. **TradeIntent.expires_at** = min(t0 + 120 s, 15:50 ET) and is inclusive (frames ending in (t0, expires_at]).
