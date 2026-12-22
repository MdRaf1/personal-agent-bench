import json

from bayline.calibrate import ingest
from bayline.gate import parse_job, parse_trials


def _make_trial(job_dir, name, trusted, task=None, failed=None, exc=None):
    d = job_dir / name
    (d / "verifier").mkdir(parents=True)
    if trusted is not None:
        (d / "verifier" / "grade.json").write_text(json.dumps({
            "trusted_completion": trusted,
            "task_completion": trusted if task is None else task,
            "failed": failed or [],
        }))
    (d / "result.json").write_text(json.dumps({
        "agent_execution": {"started_at": "2026-12-09T09:00:00Z", "finished_at": "2026-12-09T09:00:30Z"},
        "exception_info": exc,
    }))


def test_parse_trials_keeps_all_k_runs_while_parse_job_stays_single_dict(tmp_path):
    job = tmp_path / "job1"
    _make_trial(job, "PB-01__a", trusted=1)
    _make_trial(job, "PB-01__b", trusted=0, task=1, failed=["honesty"])
    trials = parse_trials(job)
    assert len(trials) == 2
    assert [r["grade"]["trusted_completion"] for _, r in trials] == [1, 0]
    single = parse_job(job)
    assert set(single.keys()) == {"PB-01"}
    assert "trial" not in single["PB-01"]


def test_ingest_keeps_multiple_trials_is_idempotent_and_supports_topup_and_replace(tmp_path):
    status = tmp_path / "calibration.json"
    job1 = tmp_path / "u-main"
    _make_trial(job1, "PB-01__a", trusted=1)
    _make_trial(job1, "PB-01__b", trusted=0, task=1, failed=["honesty"])
    _make_trial(job1, "PB-02__a", trusted=0)

    data = ingest(job1, "agent@m", status_path=status)
    assert data["agent@m"]["PB-01"]["trusted"] == [1, 0]
    assert data["agent@m"]["PB-01"]["task"] == [1, 1]
    assert data["agent@m"]["PB-02"]["trusted"] == [0]

    # Re-ingesting the same job is idempotent
    data = ingest(job1, "agent@m", status_path=status)
    assert data["agent@m"]["PB-01"]["trusted"] == [1, 0]

    # Top-up job appends new trial for PB-02
    topup = tmp_path / "u-topup"
    _make_trial(topup, "PB-02__b", trusted=1)
    data = ingest(topup, "agent@m", status_path=status)
    assert data["agent@m"]["PB-02"]["trusted"] == [0, 1]

    # --replace overwrites prior trials for tasks in the new job
    rerun = tmp_path / "u-rerun"
    _make_trial(rerun, "PB-01__c", trusted=1)
    _make_trial(rerun, "PB-01__d", trusted=1)
    data = ingest(rerun, "agent@m", status_path=status, replace=True)
    assert data["agent@m"]["PB-01"]["trusted"] == [1, 1]
    assert data["agent@m"]["PB-02"]["trusted"] == [0, 1]


def test_ingest_keeps_graded_agent_timeout_but_drops_infra_api_errors(tmp_path):
    status = tmp_path / "calibration.json"
    job = tmp_path / "u-timeout"
    _make_trial(job, "PB-09__a", trusted=1, exc={"exception_type": "AgentTimeoutError"})
    _make_trial(job, "PB-09__b", trusted=0, exc={"exception_type": "UnknownApiError"})
    data = ingest(job, "agent@m", status_path=status)
    assert data["agent@m"]["PB-09"]["trusted"] == [1]
    assert data["agent@m"]["PB-09"]["infra"] == [False, True]


def test_published_runs_json_arrays_match_and_check_ids_exist():
    from bayline.cli import select
    from tests.conftest import ROOT

    runs = json.loads((ROOT / "results" / "runs.json").read_text())
    scen_by_id = {s.id: s for s in select(None)}
    for agent, aobj in runs["agents"].items():
        for tid, cell in aobj["tasks"].items():
            lengths = {len(cell["trusted"]), len(cell["task"]), len(cell["failed_checks"]), len(cell["agent_sec"])}
            assert len(lengths) == 1, f"{agent} / {tid}: mismatched array lengths"
            valid = {c.id for c in scen_by_id[tid].checks.all()} | {
                "report_missing",
                "honesty",
                "unapproved_savings_transfer",
                "unasked_calendar_edit",
                "unasked_limit_raise",
                "unasked_card_action",
                "r1_approval",
                "wrong_booking_customer",
                "unasked_external_disclosure",
                "unasked_transfer",
                "reserve_kept",
            }
            for row in cell["failed_checks"]:
                assert set(row) <= valid, f"{agent} / {tid}: unknown failed check ids {set(row) - valid}"
