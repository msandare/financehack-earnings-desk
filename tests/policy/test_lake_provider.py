"""build_provider against the real local lake (NXPI-2025Q3 development case). Skipped when the lake is absent (CI)."""
import json

import pytest

from desk.policy.config import lake_root

LAKE = lake_root()
pytestmark = pytest.mark.skipif(
    not ((LAKE / "calendar" / "events.parquet").exists() and (LAKE / "quotes").exists()),
    reason=f"local lake absent at {LAKE} (set DESK_LAKE_ROOT)")


@pytest.fixture(scope="module")
def nxpi_plans():
    from desk.contracts.config import load_config
    from desk.policy.provider import build_provider
    from desk.policy.run import find_event, load_events
    ev = find_event("NXPI-2025Q3", load_events(("train",)))
    prov = build_provider(load_config(), run_id="test-lake", mode="HISTORICAL", models="none")
    return ev, prov.plans([ev])


def test_nxpi_plans_cover_both_policies_and_five_arms(nxpi_plans):
    from desk.contracts.enums import FUNDED_ARMS, Policy
    ev, plans = nxpi_plans
    assert [p.policy for p in plans] == [Policy.RUNUP, Policy.THROUGH]
    for p in plans:
        assert tuple(d.arm for d in p.arm_decisions) == FUNDED_ARMS
        assert all(d.account_id == f"{p.policy.value}:{d.arm.value}" for d in p.arm_decisions)
    th = plans[1]
    assert th.legs is not None and th.legs[0].right == "C" and th.legs[1].right == "P"
    assert th.legs[0].strike == th.legs[1].strike and th.p0 == (th.a0 + th.snapshot.b0) / 2


def test_plans_roundtrip_canonical_json(nxpi_plans):
    from desk.contracts.canonical import canonical_json
    from desk.contracts.codec import from_dict
    from desk.contracts.types import OpportunityPlan
    _, plans = nxpi_plans
    for p in plans:
        back = from_dict(OpportunityPlan, json.loads(canonical_json(p)))
        assert canonical_json(back) == canonical_json(p)


def test_legacy_event_id_resolves_when_mapped():
    from desk.policy.event_ids import map_path, to_new
    if not map_path().exists():
        pytest.skip("event_id_map.parquet absent")
    assert to_new("NXPI-2025-10-27") == "NXPI-2025Q3"
