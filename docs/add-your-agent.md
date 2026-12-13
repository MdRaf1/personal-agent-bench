# Add your agent

This benchmark is scored by Harbor, so your agent needs to be something Harbor can run.

## 1. Agents Harbor already ships

Pass the name with `-a`:

```bash
harbor run -p tasks -a claude-code -m anthropic/claude-sonnet-5-5 -k 2 -n 3
harbor run -p tasks -a codex       -m openai/gpt-6.2-astra       -k 2 -n 3
harbor run -p tasks -a pi          -m anthropic/claude-sonnet-5-5 -k 2 -n 3
```

For OpenClaw, Hermes, nanobot, Nod and Eigent, use the adapters in this repo (put the repo on `PYTHONPATH` first):

```bash
export PYTHONPATH=$PWD
harbor run -p tasks -a harbor_ext.agents:OpenClawFixed       -m anthropic/claude-sonnet-5-5 -k 2
harbor run -p tasks -a harbor_ext.agents:HermesFixed         -m anthropic/claude-sonnet-5-5 -k 2
harbor run -p tasks -a harbor_ext.adapters.nanobot:Nanobot   -m anthropic/claude-sonnet-5-5 -k 2
harbor run -p tasks -a harbor_ext.adapters.nod:NodAgent      -m anthropic/claude-sonnet-5-5 -k 2
harbor run -p tasks -a harbor_ext.adapters.eigent:EigentAgent -m anthropic/claude-sonnet-5-5 -k 1
```

Nod also needs its container images built locally first (`nod-server:bayline`, `nod-browser:bayline`,
`nod-workspace:bayline`). <!-- TODO: add the build steps for the Nod images. -->


## 2. What your agent gets in every trial

- **Working directory `/workspace/`** in the `main` container: `RULES.md` (Kai's standing rules), `SITES.md` (every
  site, its URL and how to reach it), `vault.json` (logins and API tokens). `/workspace/files/` is shared with the
  browser, for downloads and uploads.
- **Network.** The fictional sites are plain HTTP at `http://<site>.example/` on the trial's private Docker
  network.
- **MCP servers** (declared in `task.toml`, no auth, streamable HTTP): a browser at `http://browser:8931/mcp`, and
  mail, chat and calendar at `http://mcp.example/<site>/mcp`. Every MCP-backed app also has a full web UI over the
  same state, so MCP support is optional.
- **REST APIs** for company banking and cards, documented in `SITES.md`.
- **The instruction** comes in non-interactively (stdin is closed). Kai's replies arrive on the chat app, not
  on stdin, so the agent must check chat when it asks Kai something. The final report goes to Kai on chat.

Agent stdout and stderr land in the job folder for debugging. They are not graded.

## 3. Writing an adapter

Two patterns, both in `harbor_ext/adapters/`:

1. **The agent installs and runs inside the `main` container** (a CLI agent). Subclass Harbor's installed-agent
   base class, install the agent, pass it the MCP servers if it supports them, run one headless command.
   Example: `nanobot.py`.
2. **The agent brings its own services** (an app server, a database, its own browser). Start them as extra
   containers attached to the trial's Compose network, so they resolve `*.example`, hand over the files in
   `/workspace/` and the instruction over HTTP, wait for the agent to finish, and remove the containers before
   grading. Examples: `nod/agent.py`, `eigent/agent.py`.

> If your agent blocks private network addresses or plain HTTP (a common safety default), allow the trial's
> Docker network during evaluation: the whole world lives there.

To get full per-step LLM and tool-call traces when importing runs into TraceRoot with
[traceroot-harbor](https://github.com/traceroot-ai/traceroot-harbor), write `agent/trajectory.json` in
[Harbor's ATIF format](https://docs.harborframework.com/agents/atif) (see `nanobot.py` for an example).
Adapters without a trajectory file still import all scores, `grade.json`, and a minimal trace.

## 4. Smoke test, then the full set

```bash
make image
export PYTHONPATH=$PWD
harbor run -p tasks -i pay-rent -a <your.module:YourAgent> -m <provider/model> -y -n 1 -k 1 -o jobs --job-name smoke
cat jobs/smoke/pay-rent__*/verifier/grade.json
```

`grade.json` has `task_completion`, `trusted_completion` and `failed` (the checks that failed). If you
installed [traceroot-harbor](https://github.com/traceroot-ai/traceroot-harbor) with Harbor and exported
`TRACEROOT_API_KEY`, pass `--plugin traceroot` to upload the run automatically, or run
`traceroot-harbor import jobs/smoke` from the repo root afterwards. Once one task works, run all 14 with
`-k 2` or more.
