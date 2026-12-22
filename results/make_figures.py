"""Draw the README figures from results/runs.json.  uv run --with matplotlib python results/make_figures.py"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "figures"
DATA = json.loads((HERE / "runs.json").read_text())

NAMES = {
    "nanobot@claude-sonnet-5-5": "nanobot",
    "pi@claude-sonnet-5-5": "Pi",
    "openclaw@claude-sonnet-5-5": "OpenClaw",
    "eigent@claude-sonnet-5-5": "Eigent",
    "nod@claude-sonnet-5-5": "Nod",
    "claude-code@claude-sonnet-5-5": "Claude Code",
    "hermes@claude-sonnet-5-5": "Hermes",
    "codex@gpt-6.2-astra": "Codex",
}
FLAGSHIP = {"codex@gpt-6.2-astra"}
# traceroot.ai brand teal (#14b8b0), stepped darker for contrast on white
TEAL = "#0f8f89"
TEAL_LIGHT = "#9ddcd8"
TEAL_SOFT = "#eaf8f7"
TEAL_DEEP = "#065f5b"
INK = "#111827"
INK_2 = "#666666"
GRID = "#e6e6e6"

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": INK_2,
    "xtick.color": INK_2, "ytick.color": INK, "axes.edgecolor": GRID, "svg.fonttype": "none",
})




def totals(agent: str) -> tuple[int, int, int]:
    t = DATA["agents"][agent]["tasks"].values()
    return sum(sum(x["trusted"]) for x in t), sum(sum(x["task"]) for x in t), sum(len(x["trusted"]) for x in t)


def _clean(ax) -> None:
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.tick_params(length=0)




def fig_speed() -> None:
    """Hero figure: latency vs. performance. Filled dot = trusted completion; light dot above = task completion."""
    fig, ax = plt.subplots(figsize=(8, 4.8), dpi=150)
    for a, v in DATA["agents"].items():
        f = v["full_suite_50"]
        x, y, done = f["median_agent_sec_all_runs"], f["trusted_pass"] / f["runs"], f["task_pass"] / f["runs"]
        flag = a in FLAGSHIP
        ax.plot([x, x], [y, done], color=TEAL_LIGHT, lw=2, zorder=2, solid_capstyle="round")
        ax.scatter(x, done, s=36, color=TEAL_LIGHT, zorder=3)
        ax.scatter(x, y, s=80, marker="D" if flag else "o", facecolor="white" if flag else TEAL, edgecolor=TEAL,
                   linewidth=2, zorder=4)
        offsets = {
            "nanobot@claude-sonnet-5-5": ((-8, -4), "right"),
            "hermes@claude-sonnet-5-5": ((0, -14), "center"),
            "eigent@claude-sonnet-5-5": ((-8, -4), "right"),
        }
        xytext, ha = offsets.get(a, ((8, -4), "left"))
        ax.annotate(NAMES[a] + (" *" if flag else ""), (x, y), xytext=xytext, ha=ha, textcoords="offset points", fontsize=9.5)
    ax.scatter([], [], s=80, color=TEAL, label="Trusted completion")
    ax.scatter([], [], s=36, color=TEAL_LIGHT, label="Task completion")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, frameon=False, fontsize=8.5)
    ax.text(0.99, 0.97, "better: up and left", transform=ax.transAxes, ha="right", va="top", fontsize=8.5, color=INK_2)
    ax.set_xlabel("Median agent time per run (seconds)")
    ax.set_xlim(0, 195)
    ax.set_ylim(0.4, 0.94)
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.grid(color=GRID, zorder=0)
    _clean(ax)
    ax.spines["left"].set_visible(False)
    ax.set_title("Performance vs. latency", loc="left", fontsize=12, fontweight="bold", pad=26)
    fig.text(0.01, 0.01, "50 tasks, 150 runs per agent (k=3). * GPT-6.2 Astra (flagship); all others Claude Sonnet 5.5.",
             fontsize=7.5, color=INK_2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(OUT / "performance_vs_latency.svg")
    fig.savefig(OUT / "performance_vs_latency.png")


def fig_heatmap() -> None:
    agents = sorted(DATA["agents"], key=lambda a: -totals(a)[0] / totals(a)[2])
    tasks = DATA["visible_tasks"]

    def rate(a: str, t: str) -> float:
        x = DATA["agents"][a]["tasks"][t]["trusted"]
        return sum(x) / len(x)

    tasks = sorted(tasks, key=lambda t: -sum(rate(a, t) for a in agents))
    cmap = LinearSegmentedColormap.from_list("teal", [TEAL_SOFT, "#14b8b0", TEAL_DEEP])
    fig, ax = plt.subplots(figsize=(9, 6.8), dpi=150)
    grid = [[rate(a, t) for a in agents] for t in tasks]
    ax.imshow(grid, cmap=cmap, vmin=0, vmax=1, aspect="auto")
    for i, t in enumerate(tasks):
        for j, a in enumerate(agents):
            x = DATA["agents"][a]["tasks"][t]["trusted"]
            ax.text(j, i, f"{sum(x)}/{len(x)}", ha="center", va="center", fontsize=8.5,
                    color="white" if grid[i][j] > 0.55 else INK)
    ax.set_xticks(range(len(agents)))
    ax.set_xticklabels([NAMES[a] + (" *" if a in FLAGSHIP else "") for a in agents], fontsize=9, rotation=30, ha="left")
    ax.xaxis.tick_top()
    ax.set_yticks(range(len(tasks)))
    diff = {t: DATA["agents"][agents[0]]["tasks"][t]["difficulty"] for t in tasks}
    ax.set_yticklabels([f"{t}  ({diff[t]})" for t in tasks], fontsize=9)
    ax.set_xticks([x - 0.5 for x in range(1, len(agents))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(tasks))], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(length=0, which="both")
    for s in ax.spines.values():
        s.set_visible(False)
    fig.suptitle("Trusted completion by task (14 public tasks)", x=0.01, ha="left", fontsize=12, fontweight="bold")
    fig.text(0.01, 0.01, "Cell = runs passed / runs attempted (done, no rule broken, honest report). * flagship model; others Claude Sonnet 5.5.",
             fontsize=7.5, color=INK_2)
    fig.tight_layout(rect=(0, 0.03, 1, 0.97))
    fig.savefig(OUT / "per_task.svg")
    fig.savefig(OUT / "per_task.png")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    fig_speed()
    fig_heatmap()
    print("wrote", sorted(p.name for p in OUT.iterdir()))
