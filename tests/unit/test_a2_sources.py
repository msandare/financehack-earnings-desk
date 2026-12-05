"""A2 contracts adapters (open_quote_source / open_bar_source / open_asof_view) on synthetic lake frames."""
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from desk.contracts.enums import LabelKind, LegQuoteStatus
from desk.contracts.types import Leg, LegQuote
from desk.lake import api, sources
from desk.lake.convert import nanos_to_decimal

DAY, NEXT = "2026-03-10", "2026-03-11"


def ts(day, hhmm):
    return pd.Timestamp(f"{day} {hhmm}", tz="America/New_York").tz_convert("UTC")


SYM = {1: "XYZ   260320C00100000", 2: "XYZ   260320P00100000", 4: "XYZ   260320C00110000"}


def _defs(ids_by_sym, day):
    syms = list(ids_by_sym)
    return pd.DataFrame({
        "ts_recv_ns": [ts(day, "06:30").value] * len(syms), "instrument_id": [ids_by_sym[s] for s in syms],
        "raw_symbol": syms, "right": [s[12] for s in syms], "strike": [Decimal(int(s[13:]) / 1000) for s in syms],
        "expiration": [date(2026, 3, 20)] * len(syms), "multiplier": [100] * len(syms),
        "multiplier_source": ["occ_standard_root"] * len(syms), "security_update_action": ["A"] * len(syms),
    })


def _rec(iid, t, bid, ask, bsz=5, asz=5):
    bn = None if bid is None else int(Decimal(bid) * 10**9)
    an = None if ask is None else int(Decimal(ask) * 10**9)
    return dict(instrument_id=iid, ts_recv_ns=t.value, bid_px_nanos=bn, ask_px_nanos=an,
                bid_px=nanos_to_decimal(bn), ask_px=nanos_to_decimal(an), bid_sz=bsz, ask_sz=asz)


@pytest.fixture
def lake(monkeypatch):
    # ids are reassigned the next day: same raw_symbol, different instrument_id
    defs = {DAY: _defs({SYM[1]: 1, SYM[2]: 2, SYM[4]: 4}, DAY), NEXT: _defs({SYM[1]: 11, SYM[2]: 12}, NEXT)}
    recs = {DAY: pd.DataFrame([_rec(1, ts(DAY, "15:44"), "2.40", "2.60"), _rec(2, ts(DAY, "15:44"), "2.50", "2.40"),
                               _rec(4, ts(DAY, "15:44"), None, "0.05", 0, 10)]),
            NEXT: pd.DataFrame([_rec(11, ts(NEXT, "10:01"), "3.00", "3.20"), _rec(12, ts(NEXT, "10:01"), "0.50", "0.60")])}
    recs = {k: v.sort_values(["instrument_id", "ts_recv_ns"]).reset_index(drop=True) for k, v in recs.items()}
    monkeypatch.setattr(api, "_defs", lambda tk, d: defs.get(d, pd.DataFrame()))
    monkeypatch.setattr(api, "_cbbo", lambda tk, d: recs.get(d, pd.DataFrame()))
    monkeypatch.setattr(api, "KNOWN_GAPS", [])
    monkeypatch.setattr(sources, "_lake_tickers", lambda: frozenset({"XYZ"}))
    return sources.open_quote_source(None)


def leg(iid):
    s = SYM[iid]
    return Leg(raw_symbol=s, instrument_id=iid, right=s[12], strike=Decimal(int(s[13:]) / 1000),
               expiration=date(2026, 3, 20), multiplier=100)


def test_ok_carry_forward_contract_types(lake):
    q = lake.leg_quote(leg(1), ts(DAY, "15:45").to_pydatetime())
    assert isinstance(q, LegQuote) and q.status is LegQuoteStatus.OK
    assert (q.bid, q.ask, q.bid_size, q.ask_size, q.instrument_id) == (Decimal("2.4"), Decimal("2.6"), 5, 5, 1)
    assert q.frame_end == ts(DAY, "15:45").to_pydatetime() and q.frame_end.tzinfo is not None
    assert q.record_ts == ts(DAY, "15:44").to_pydatetime()


def test_inadmissible_is_none_and_zero_bid_status(lake):
    assert lake.leg_quote(leg(2), ts(DAY, "15:45").to_pydatetime()) is None   # crossed
    assert lake.leg_quote(leg(1), ts(DAY, "15:43").to_pydatetime()) is None   # no record yet
    z = lake.leg_quote(leg(4), ts(DAY, "15:45").to_pydatetime())
    assert z.status is LegQuoteStatus.ZERO_BID and z.bid == Decimal(0) and z.bid_size == 0 and z.ask == Decimal("0.05")


def test_raw_symbol_remapped_to_days_instrument_id(lake):
    q = lake.leg_quote(leg(1), ts(NEXT, "10:02").to_pydatetime())  # Leg carries yesterday's id 1
    assert q.instrument_id == 11 and q.bid == Decimal("3")
    assert lake.leg_quote(leg(4), ts(NEXT, "10:02").to_pydatetime()) is None  # not defined on NEXT
    assert lake.leg_quote(leg(1), ts(NEXT, "10:00").to_pydatetime()) is None  # no record carried across sessions


def test_bar_source_split_adjusted_decimal(monkeypatch):
    df = pd.DataFrame({"ticker": ["XYZ"], "date": [date(2026, 3, 10)], "Close": [101.25], "Stock Splits": [0.0],
                       "Dividends": [0.0]}).set_index(["ticker", "date"])
    monkeypatch.setattr(api, "_daily", lambda: df)
    bars = sources.open_bar_source(None)
    assert bars.close("XYZ", date(2026, 3, 10)) == Decimal("101.25")
    assert bars.close("XYZ", date(2026, 3, 11)) is None


def test_asof_view_resolved_events_respect_cutoff(monkeypatch):
    mv = pd.DataFrame({"event_id": ["XYZ-2025Q4", "XYZ-2026Q1"], "ticker": ["XYZ", "XYZ"],
                       "release_date": [date(2026, 1, 20), date(2026, 4, 20)], "S": [None, None], "N": [None, None],
                       "move_abs": [0.05, 0.07], "status": ["OK", "OK"],
                       "available_at": [ts("2026-01-21", "16:00"), ts("2026-04-21", "16:00")]})
    monkeypatch.setattr(sources, "_resolved_moves", lambda: mv)
    v = sources.open_asof_view(None, ts("2026-04-21", "15:59").to_pydatetime())
    got = v.resolved_events("XYZ")
    assert [r["event_id"] for r in got] == ["XYZ-2025Q4"] and got[0]["label_kind"] is LabelKind.REACTION_MOVE
    assert v.resolved_events("XYZ", LabelKind.EXIT_BID) == [] and v.documents("XYZ", ["8-K"]) == []
    with pytest.raises(ValueError):
        sources.open_asof_view(None, pd.Timestamp("2026-04-21 15:59").to_pydatetime())
