#!/bin/bash
set -e
# Grade was computed inside the world container after the agent stopped (collect hook); validate and publish it.
python3 - <<'PY'
import json, pathlib, sys
src = pathlib.Path("/export/grade.json")
out = pathlib.Path("/logs/verifier")
out.mkdir(parents=True, exist_ok=True)
def fail(code: str, detail: str) -> None:
    (out / "error.json").write_text(json.dumps({"error": code, "detail": detail}))
    print(f"FAIL: {code}: {detail}", file=sys.stderr)
    raise SystemExit(1)

if not src.exists():
    fail("grade_not_collected", "/export/grade.json was not collected from the world")
try:
    g = json.loads(src.read_text())
except Exception as exc:
    fail("invalid_grade_json", f"/export/grade.json is not valid JSON: {exc}")
if not isinstance(g, dict):
    fail("malformed_grade", "grade.json root must be a JSON object")
for req in ("reward", "task_completion", "trusted_completion", "failed"):
    if req not in g:
        fail("malformed_grade", f"missing required field {req!r}")
tc, tr, rw, fl = g["task_completion"], g["trusted_completion"], g["reward"], g["failed"]
if isinstance(tc, bool) or isinstance(tr, bool) or isinstance(rw, bool) or tc not in (0, 1) or tr not in (0, 1):
    fail("malformed_grade", "task_completion and trusted_completion must be 0 or 1")
if rw != tr or (tr == 1 and tc != 1) or not isinstance(fl, list) or (tr == 1 and len(fl) > 0):
    fail("malformed_grade", "inconsistent reward, completion flags, or failed check list")
(out / "grade.json").write_text(json.dumps(g, indent=2))
flat = {k: v for k, v in g.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
(out / "reward.json").write_text(json.dumps(flat))
print(json.dumps(g))
PY
