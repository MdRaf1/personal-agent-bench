#!/bin/bash
set -e
# Grade was computed inside the world container after the agent stopped (collect hook); just publish it.
python3 - <<'PY'
import json, pathlib, sys
src = pathlib.Path("/export/grade.json")
out = pathlib.Path("/logs/verifier")
out.mkdir(parents=True, exist_ok=True)
if not src.exists():
    (out / "error.json").write_text(json.dumps({"error": "grade_not_collected", "detail": "/export/grade.json was not collected from the world"}))
    print("FAIL: grade.json was not collected from the world", file=sys.stderr)
    raise SystemExit(1)
g = json.loads(src.read_text())
(out / "grade.json").write_text(json.dumps(g, indent=2))
flat = {k: v for k, v in g.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
(out / "reward.json").write_text(json.dumps(flat))
print(json.dumps(g))
PY
