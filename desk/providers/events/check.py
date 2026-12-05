"""`desk calendar check`: S/N table plus the 3.6 boundary rules and Q09 cases."""
from __future__ import annotations

from datetime import date, datetime, time

import pandas as pd

from desk.lake.paths import calendar_dir

from .sessions import ET, UTC, classify_release, decision_session, et_instant, reaction_session, window_for_instant, window_for_planned


def _r(d: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm, ss), tzinfo=ET).astimezone(UTC)


def boundary_cases() -> list[tuple[str, object, object]]:
    """(case, computed, expected). Expected values are hand-derived from the NYSE 2024-2026 calendar."""
    cases = []
    # 3.6: R exactly 16:00:00 on a full session -> AMC, S that session
    r = _r(date(2025, 12, 11), 16, 0, 0)
    cases.append(("R=16:00:00 Thu class", classify_release(r), "AMC"))
    cases.append(("R=16:00:00 Thu S", decision_session(r), date(2025, 12, 11)))
    cases.append(("R=16:00:00 Thu N", reaction_session(r), date(2025, 12, 12)))
    r = _r(date(2025, 12, 11), 15, 59, 59)
    cases.append(("R=15:59:59 class", classify_release(r), "INTRADAY"))
    # 3.6: exactly 09:30:00 -> INTRADAY; 09:29:59 -> BMO
    cases.append(("R=09:30:00 class", classify_release(_r(date(2025, 11, 20), 9, 30)), "INTRADAY"))
    cases.append(("R=09:29:59 class", classify_release(_r(date(2025, 11, 20), 9, 29, 59)), "BMO"))
    # Q09: AMC Thursday
    w = window_for_planned(date(2026, 10, 22), "AMC")
    cases.append(("AMC Thu 2026-10-22 S/N/S-3", (w.S, w.N, w.S_minus_3), (date(2026, 10, 22), date(2026, 10, 23), date(2026, 10, 19))))
    # Q09: BMO Monday -> S = prior Friday
    w = window_for_planned(date(2026, 10, 26), "BMO")
    cases.append(("BMO Mon 2026-10-26 S/N", (w.S, w.N), (date(2026, 10, 23), date(2026, 10, 26))))
    # Q09: BMO after a holiday (Tue 2026-01-20 after MLK Mon 01-19) -> S = Fri 01-16
    w = window_for_planned(date(2026, 1, 20), "BMO")
    cases.append(("BMO Tue after MLK S/N/S-3", (w.S, w.N, w.S_minus_3), (date(2026, 1, 16), date(2026, 1, 20), date(2026, 1, 13))))
    # BMO on Tue 2025-07-08? use Fri after Good Friday: BMO Mon 2026-04-06 after Good Friday 04-03 -> S = Thu 04-02
    w = window_for_planned(date(2026, 4, 6), "BMO")
    cases.append(("BMO Mon after Good Friday S", w.S, date(2026, 4, 2)))
    # Q09: DST ends Sun 2026-11-01. AMC Tue 2026-11-03: S-3 = Thu 10-29 (EDT), S = 11-03 (EST)
    w = window_for_planned(date(2026, 11, 3), "AMC")
    cases.append(("DST week AMC 11-03 S/N/S-3", (w.S, w.N, w.S_minus_3), (date(2026, 11, 3), date(2026, 11, 4), date(2026, 10, 29))))
    cases.append(("DST t0 runup UTC (EDT)", et_instant(w.S_minus_3, time(15, 45)).strftime("%Y-%m-%dT%H:%MZ"), "2026-10-29T19:45Z"))
    cases.append(("DST t0 through UTC (EST)", et_instant(w.S, time(15, 45)).strftime("%Y-%m-%dT%H:%MZ"), "2026-11-03T20:45Z"))
    cases.append(("DST exit N 10:00 UTC", et_instant(w.N, time(10, 0)).strftime("%Y-%m-%dT%H:%MZ"), "2026-11-04T15:00Z"))
    # Q09 / 3.6: weekend / holiday R -> OFF_SESSION, S last session before, N first after
    r = _r(date(2026, 11, 28), 10, 0)  # Saturday
    cases.append(("R Sat 2026-11-28 class", classify_release(r), "OFF_SESSION"))
    cases.append(("R Sat S/N", (decision_session(r), reaction_session(r)), (date(2026, 11, 27), date(2026, 11, 30))))
    r = _r(date(2026, 11, 26), 12, 0)  # Thanksgiving
    cases.append(("R Thanksgiving class", classify_release(r), "OFF_SESSION"))
    cases.append(("R Thanksgiving S/N", (decision_session(r), reaction_session(r)), (date(2026, 11, 25), date(2026, 11, 27))))
    # Q09 / 3.6: early close 2026-11-27 (13:00)
    w = window_for_planned(date(2026, 11, 30), "BMO")  # S = 11-27 early close
    cases.append(("BMO Mon 11-30 S early close", (w.S, w.through_supported, w.runup_supported), (date(2026, 11, 27), False, False)))
    w = window_for_planned(date(2026, 11, 25), "AMC")  # N = 11-27 early close: allowed
    cases.append(("AMC Wed 11-25 N early close allowed", (w.N, w.through_supported, w.runup_supported), (date(2026, 11, 27), True, True)))
    w = window_for_planned(date(2026, 12, 1), "AMC")  # runup S-3..S = 11-25..12-01 touches 11-27
    cases.append(("AMC Tue 12-01 runup window touches 11-27", (w.S_minus_3, w.runup_supported, w.through_supported), (date(2026, 11, 25), False, True)))
    w = window_for_planned(date(2026, 11, 27), "AMC")  # AMC on the early-close day itself: S = 11-27
    cases.append(("AMC on early-close day", (w.S, w.N, w.through_supported), (date(2026, 11, 27), date(2026, 11, 30), False)))
    return cases


def main() -> int:
    fails = 0
    print("== 3.6 / Q09 boundary cases ==")
    for name, got, exp in boundary_cases():
        ok = got == exp
        fails += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got} expected={exp}")
    p = calendar_dir() / "events.parquet"
    if p.exists():
        ev = pd.read_parquet(p)
        pd.set_option("display.width", 250)
        pd.set_option("display.max_rows", 500)
        print(f"\n== S/N table ({p}) rows={len(ev)} ==")
        cols = ["event_id", "planned_class", "timing_class", "S_minus_3", "S", "N", "partition",
                "early_close_flag", "unsupported_reasons", "data_quality_flags", "quotes_available"]
        print(ev[ev["partition"] != "history"][cols].to_string(index=False))
        print("\ncounts by partition:", ev.groupby("partition").size().to_dict())
        print("timing_class:", ev.groupby("timing_class").size().to_dict())
        # table-level invariants
        for r in ev.itertuples(index=False):
            w = window_for_planned(r.release_date, r.planned_class)
            if (w.S, w.N, w.S_minus_3) != (r.S, r.N, r.S_minus_3) or not (r.S_minus_3 < r.S < r.N):
                fails += 1
                print("  [FAIL] table row", r.event_id)
            if r.planned_class == "AMC" and r.S != r.release_date:
                fails += 1
                print("  [FAIL] AMC S != release date", r.event_id)
            if r.planned_class == "BMO" and r.N != r.release_date:
                fails += 1
                print("  [FAIL] BMO N != release date", r.event_id)
        print("table invariants checked:", len(ev))
    else:
        print("events.parquet missing: run `python -m desk.providers.events build`")
        fails += 1
    print("CALENDAR CHECK", "PASS" if fails == 0 else f"FAIL ({fails})")
    return 0 if fails == 0 else 1
