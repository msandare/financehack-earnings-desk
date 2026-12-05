"""Mandate governor (A8, sections 7.4, 10.1, 10.2): deny, downsize within caps, reserve cash.

Uses ONLY the formulas in desk.contracts.money. BUY intents reserve q (M L + F_side); SELL intents reserve the
owned, not-yet-reserved package quantity of one position (two exits can never sell the same package).
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from desk.contracts import money
from desk.contracts.config import Config
from desk.contracts.enums import Arm, Policy, PrimaryReason, Side
from desk.contracts.types import AccountState, Authorization, Deny, TradeIntent


class MandateGovernor:
    def __init__(self, cfg: Config, fee_side: money.Decimal | None = None):
        self.cfg = cfg
        m = cfg.mandate
        self.fee_side = fee_side if fee_side is not None else m.fee_side_usd
        self.target = m.target_premium_usd
        self.position_cap = m.position_cap_usd
        self.max_concurrent = m.max_concurrent

    def _at(self, intent: TradeIntent, at: datetime | None) -> datetime:
        if at is not None:
            return at
        return intent.expires_at - timedelta(seconds=self.cfg.timing.order_validity_s)

    def authorize(self, intent: TradeIntent, account: AccountState, *, issuer: str | None, policy: Policy | str,
                  arm: Arm | str, schedule_revised: bool = False, open_keys: Iterable[tuple] = (),
                  blocked_issuers: Iterable[str] = (), at: datetime | None = None,
                  position_key: str | None = None) -> Authorization | Deny:
        t = self._at(intent, at)

        def deny(reason: PrimaryReason, detail: str = "") -> Deny:
            return Deny(intent_id=intent.intent_id, reason=reason, at=t, detail=detail)

        if Side(intent.side) is Side.SELL:
            return self._authorize_exit(intent, account, t, position_key, deny)
        if Arm(arm) is Arm.CASH:
            return deny(PrimaryReason.CASH_ACCOUNT)
        if schedule_revised:
            return deny(PrimaryReason.VETO_SCHEDULE_REVISED, "schedule refresh at t0 - 60 s revised the release")
        if issuer is not None and issuer in set(blocked_issuers):
            return deny(PrimaryReason.CONCURRENCY_LIMIT, f"unresolved exit on {issuer} blocks new risk")
        keys = [tuple(k) for k in open_keys]
        if len(keys) >= self.max_concurrent:
            return deny(PrimaryReason.CONCURRENCY_LIMIT, f"{len(keys)} open/working >= {self.max_concurrent}")
        pol = Policy(policy).value
        if any(len(k) >= 2 and k[0] == issuer and str(k[1]) == pol for k in keys):
            return deny(PrimaryReason.CONCURRENCY_LIMIT, f"already open/working on ({issuer}, {pol})")
        limit = intent.limit
        if limit is None or limit <= 0:
            return deny(PrimaryReason.PRICE_ABOVE_LIMIT, "limit <= 0")
        available = money.cents_to_usd(account.available_cents)
        q_cap = money.size_quantity(limit, self.fee_side, self.target, self.position_cap, available)
        q = min(int(intent.quantity), q_cap)
        if q <= 0:
            return deny(PrimaryReason.UNAFFORDABLE,
                        f"available {available}, unit {money.package_cost_at_limit(limit, self.fee_side)}")
        reserved = money.usd_to_cents_exact(money.reservation_usd(q, limit, self.fee_side))
        return Authorization(intent=intent, quantity=q, reserved_cents=reserved, authorized_at=t)

    def _authorize_exit(self, intent: TradeIntent, account: AccountState, t: datetime, position_key: str | None,
                        deny) -> Authorization | Deny:
        pos = next((p for p in account.positions if p.position_key == position_key), None)
        if pos is None:
            return deny(PrimaryReason.CONCURRENCY_LIMIT, f"no position {position_key}")
        free = pos.quantity_open - pos.quantity_reserved_for_exit
        q = min(int(intent.quantity), free)
        if q <= 0:
            return deny(PrimaryReason.CONCURRENCY_LIMIT, "no unreserved owned quantity (exit already working)")
        return Authorization(intent=intent, quantity=q, reserved_cents=0, authorized_at=t)
