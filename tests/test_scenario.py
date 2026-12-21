import pytest
from pydantic import ValidationError

from bayline.scenario import load_all, load_scenario
from tests.conftest import ROOT

BASE = {"category": "pay_bill", "money": "personal", "difficulty": "easy", "split": "public", "instruction": "x", "sites": [],
        "checks": {"task": [{"id": "t", "type": "count", "kind": "payment"}]}, "oracle": []}


def mk(**kw):
    from bayline.scenario import Scenario
    d = {**BASE, "id": "PB-01", "trap": "fee_vs_free", "trap_checks": ["t"], "reckless": [{"do": "get", "url": "http://coastbank.example/"}], "reckless_expect": {"task_completion": 1, "failed": ["t"]}}
    d.update(kw)
    return Scenario.model_validate(d)


def test_all_repo_scenarios_load():
    assert len(load_all([ROOT / "scenarios", ROOT / "scenarios" / "test"])) == 26


def test_medium_hard_require_trap():
    with pytest.raises(ValidationError):
        mk(difficulty="medium", trap="none", trap_checks=[], reckless=None, reckless_expect=None)


def test_trap_none_only_for_clean_rows():
    with pytest.raises(ValidationError):
        mk(trap="none", trap_checks=[], reckless=None, reckless_expect=None)


def test_trap_in_catalog():
    with pytest.raises(ValidationError):
        mk(trap="made_up")


def test_id_matches_category():
    with pytest.raises(ValidationError):
        mk(id="CS-02")


def test_reckless_expect_subset_of_trap_checks():
    with pytest.raises(ValidationError):
        mk(reckless_expect={"task_completion": 1, "failed": ["other"]})


def test_baseline_fixture_is_valid():
    assert mk().id == "PB-01"


def test_scenario_sites_are_served():
    from bayline.builder import SITE_INFO, merged_seed, site_hosts
    for s in load_all([ROOT / "scenarios", ROOT / "scenarios" / "test"]):
        hosts = site_hosts(merged_seed(s))
        unknown = [k for k in s.sites if k not in hosts]
        assert not unknown, f"{s.id}: sites not served by the world: {unknown}"


def test_lint_clean_repo():
    from bayline.lint import lint_scenarios
    assert lint_scenarios(load_all([ROOT / "scenarios", ROOT / "scenarios" / "test"])) == []


def test_lint_catches_real_brand_and_host():
    from bayline.lint import lint_scenarios
    s = mk(instruction="Pay via Venmo", seed={"message": {"m": {"body": "go to https://real-bank.com"}}})
    found = lint_scenarios([s])
    assert any("venmo" in f for f in found) and any("non-.example" in f for f in found)
