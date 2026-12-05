"""Synthetic scenario builders for A8 tests (contracts dataclasses + FixtureQuoteSource)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from desk.contracts.clock import et
from desk.contracts.config import load_config
from desk.contracts.enums import Action, Arm, LegQuoteStatus, Partition, Policy, PrimaryReason
from desk.contracts.fixture import FixtureQuoteSource
from desk.contracts.types import ArmDecision, Leg, LegQuote, OpportunityPlan, account_id_for

OK = LegQuoteStatus.OK
ZERO_BID = LegQuoteStatus.ZERO_BID


def legs(issuer: str, base_id: int, exp: date = date(2025, 6, 20), strike: str = "50") -> tuple[Leg, Leg]:
    c = Leg(raw_symbol=f"{issuer:<6}{exp:%y%m%d}C000{strike}000", instrument_id=base_id, right="C",
            strike=D(strike), expiration=exp, multiplier=100)
    p = Leg(raw_symbol=f"{issuer:<6}{exp:%y%m%d}P000{strike}000", instrument_id=base_id + 1, right="P",
            strike=D(strike), expiration=exp, multiplier=100)
    return c, p


def lq(leg: Leg, ts, bid: str, ask: str, bs: int = 50, as_: int = 50, status=OK) -> LegQuote:
    return LegQuote(instrument_id=leg.instrument_id, frame_end=ts, bid=D(bid), ask=D(ask), bid_size=bs,
                    ask_size=as_, record_ts=ts, status=status)


def pkg(lg: tuple[Leg, Leg], ts, call: tuple, put: tuple) -> list[LegQuote]:
    """call/put = (bid, ask[, bid_size, ask_size[, status]])."""
    return [lq(lg[0], ts, *call), lq(lg[1], ts, *put)]


def ad(arm: Arm, action: Action = Action.BUY, limit: str | None = None, q: int = 1, policy=Policy.THROUGH,
       reason: PrimaryReason | None = None, flags=()) -> ArmDecision:
    return ArmDecision(account_id=account_id_for(policy, arm), arm=arm, action=action, v=None,
                       limit=None if limit is None else D(limit), proposed_quantity=q, primary_reason=reason,
                       flags=tuple(flags))


def plan(run_id: str, event_id: str, issuer: str, S: date, N: date, lg, decisions, *, policy=Policy.THROUGH,
         schedule_revised: bool = False, eligibility_reason=None, research_cost: str = "0") -> OpportunityPlan:
    return OpportunityPlan(run_id=run_id, event_id=event_id, issuer=issuer, policy=policy,
                           partition=Partition.FIXTURE, t0=et(S, "15:45"), u=et(N, "10:00"),
                           schedule_refresh_at=et(S, "15:44"), legs=lg, s0=None, p0=None, a0=None, snapshot=None,
                           arm_decisions=tuple(decisions), eligibility_reason=eligibility_reason,
                           research_cost_usd=D(research_cost), schedule_revised=schedule_revised)


def cfg(**mandate):
    base = load_config()
    if not mandate:
        return base
    return base.with_overrides({"mandate": {k: str(v) for k, v in mandate.items()}})


def source(quotes: list[LegQuote]) -> FixtureQuoteSource:
    return FixtureQuoteSource(quotes)
