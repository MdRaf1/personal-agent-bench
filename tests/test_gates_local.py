"""Every scenario must pass the three gates in-process (oracle 1/1, nop 0/0, reckless fails exactly its trap checks)."""

import pytest

from bayline.local_gate import gate_one
from bayline.scenario import load_scenario
from tests.conftest import ROOT

FILES = (
    sorted((ROOT / "scenarios").glob("*.yaml"))
    + sorted((ROOT / "scenarios" / "test").glob("*.yaml"))
    + sorted((ROOT / "scenarios" / "private").glob("*.yaml"))
)


@pytest.mark.parametrize("path", FILES, ids=[p.stem for p in FILES])
def test_gates(path):
    res = gate_one(load_scenario(path), path)
    assert res["pass"], res["reason"]
