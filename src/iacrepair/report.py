"""Compare the test runs of both approaches and write the table and graphs to S3.

    python -m iacrepair.report --price-in 0.15 --price-out 0.60

Prices are US dollars per million tokens for the model that was used. The output goes to
results/summary/: comparison.json, comparison.md, fix_rate.png and fix_rate_by_group.png.
If results/loadtest/loadtest.txt exists (output of infra/loadtest.py), scaling.png is drawn too.
"""
from __future__ import annotations

import argparse
import io
import json
import random
from collections import Counter, defaultdict
from statistics import mean, stdev

from . import config, s3io
from .analysis import details
from .summary import summarise

LABELS = {"baseline": "Baseline (one call)", "proposed": "Agent (proposed)"}
COLOURS = {"baseline": "#7d8a98", "proposed": "#0b5cad"}
PROJECTS = {"terragoat": "TerraGoat", "kaimonkey": "KaiMonkey"}
SCANNERS = {"checkov": "Checkov", "trivy": "Trivy"}
LOAD_TEST = "results/loadtest/loadtest.txt"


def load(method: str, runs: int) -> list[tuple[list[dict], dict]]:
    out = []
    for run in range(1, runs + 1):
        prefix = f"results/{method}/run{run}"
        lines = s3io.get_bytes(f"{prefix}/results.jsonl").decode("utf-8").splitlines()
        out.append(([json.loads(line) for line in lines if line], s3io.get_json(f"{prefix}/meta.json")))
    return out


def spread(values: list[float], digits: int = 1) -> str:
    deviation = stdev(values) if len(values) > 1 else 0.0
    return f"{mean(values):,.{digits}f} ± {deviation:,.{digits}f}"


def share_fixed(runs: list[list[dict]]) -> dict[str, float]:
    """For each finding: the share of runs in which its repair was verified."""
    hits = defaultdict(list)
    for records in runs:
        for record in records:
            hits[record["id"]].append(bool(record["verdict"]["verified"]))
    return {key: mean(values) for key, values in hits.items()}


def bootstrap_difference(a: dict[str, float], b: dict[str, float], rounds: int = 5000) -> tuple[float, float, float]:
    """Difference b - a in percentage points with a 95% interval, resampling findings in pairs."""
    differences = [100 * (b[key] - a[key]) for key in sorted(a)]
    rng = random.Random(config.SEED)
    means = sorted(mean(rng.choices(differences, k=len(differences))) for _ in range(rounds))
    return mean(differences), means[int(0.025 * rounds)], means[int(0.975 * rounds) - 1]


def outcome(record: dict) -> str:
    """The first check that a repair failed, or "verified"."""
    verdict = record["verdict"]
    if verdict["verified"]:
        return "verified"
    if record["status"] in ("escalated", "error"):
        return record["status"]
    if not verdict.get("parses"):
        return "not valid HCL"
    if not verdict["resource_kept"]:
        return "resource deleted"
    if not verdict["no_suppression"]:
        return "warning suppressed"
    return "new validate error" if verdict["target_removed"] else "finding still reported"


def group_rates(runs: list[list[dict]]) -> list[dict]:
    """Verified fix rate per benchmark and scanner, one value per run."""
    groups = sorted({(r["project"], r["scanner"]) for r in runs[0]})
    out = []
    for group in groups:
        chosen = [[r for r in records if (r["project"], r["scanner"]) == group] for records in runs]
        out.append({"group": f"{PROJECTS[group[0]]}, {SCANNERS[group[1]]}", "findings": len(chosen[0]),
                    "rates": [summarise(records)["verified_fix_rate"] for records in chosen]})
    return out


def compare(runs: dict[str, list[tuple[list[dict], dict]]], price_in: float, price_out: float) -> dict:
    summaries = {m: [summarise(records) for records, _ in items] for m, items in runs.items()}

    def cost(s: dict) -> float:
        return (s["input_tokens"] * price_in + s["output_tokens"] * price_out) / 1e6

    metrics = [
        ("Verified fix rate (%)", lambda s: s["verified_fix_rate"], 1),
        ("Finding gone, scanner check only (%)", lambda s: s["scanner_only_rate"], 1),
        ("Repairs that are not valid HCL", lambda s: s["invalid_code"], 1),
        ("Repairs with new terraform validate errors", lambda s: s["repairs_with_validate_errors"], 1),
        ("New findings introduced", lambda s: s["new_findings"], 1),
        ("Escalated to a person", lambda s: s["escalated"], 1),
        ("Model calls per finding", lambda s: s["mean_steps"], 2),
        ("Seconds per finding", lambda s: s["mean_seconds"], 2),
        ("Model cost per run (USD)", cost, 3),
    ]
    rows = [[name, *(spread([get(s) for s in summaries[m]], digits) for m in LABELS)] for name, get, digits in metrics]
    rows.append(["Run time on the worker (minutes)",
                 *(spread([meta["wall_seconds"] / 60 for _, meta in runs[m]], 1) for m in LABELS)])
    shares = {m: share_fixed([records for records, _ in runs[m]]) for m in LABELS}
    difference, low, high = bootstrap_difference(shares["baseline"], shares["proposed"])
    return {
        "findings": summaries["baseline"][0]["findings"], "runs": len(runs["baseline"]), "rows": rows,
        "difference_points": round(difference, 1), "interval_95": [round(low, 1), round(high, 1)],
        "outcomes": {m: [dict(Counter(outcome(r) for r in records)) for records, _ in items] for m, items in runs.items()},
        "by_group": {m: group_rates([records for records, _ in items]) for m, items in runs.items()},
        "run_minutes": {m: [round(meta["wall_seconds"] / 60, 2) for _, meta in items] for m, items in runs.items()},
        "started_at": {m: [meta["started_at"] for _, meta in items] for m, items in runs.items()},
        "per_run": summaries, "prices_per_million_tokens": {"input": price_in, "output": price_out},
        "settings": runs["baseline"][0][1],
    }


def _save(figure, name: str) -> None:
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=220, bbox_inches="tight")
    s3io.put_bytes(f"results/summary/{name}", buffer.getvalue(), "image/png")


def _axes(width: float, height: float):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    figure, axes = plt.subplots(figsize=(width, height))
    axes.set_axisbelow(True)
    axes.set_ylabel("Verified fixes (% of findings)")
    axes.set_ylim(0, 100)
    axes.grid(axis="y", color="#e3e7eb")
    return figure, axes


def draw(summaries: dict, by_group: dict) -> None:
    figure, axes = _axes(5.2, 3.4)
    for position, method in enumerate(LABELS):
        rates = [s["verified_fix_rate"] for s in summaries[method]]
        axes.bar(position, mean(rates), width=0.34, color=COLOURS[method])
        axes.scatter([position - 0.08, position, position + 0.08][:len(rates)], rates, s=16, color="#1b2733", zorder=3)
        axes.text(position, max(rates) + 3, f"{mean(rates):.1f}%", ha="center", fontweight="bold")
    axes.set_xticks(range(len(LABELS)), LABELS.values())
    axes.set_xlim(-0.6, len(LABELS) - 0.4)
    axes.set_title("Verified fix rate (bar: mean, dots: single runs)", fontsize=10)
    _save(figure, "fix_rate.png")

    figure, axes = _axes(6.6, 3.4)
    for offset, method in ((-0.2, "baseline"), (0.2, "proposed")):
        for position, group in enumerate(by_group[method]):
            rate = mean(group["rates"])
            axes.bar(position + offset, rate, width=0.36, color=COLOURS[method],
                     label=LABELS[method] if position == 0 else None)
            axes.text(position + offset, rate + 2, f"{rate:.0f}", ha="center", fontsize=9)
    axes.set_xticks(range(len(by_group["baseline"])),
                    [f"{g['group'].replace(', ', chr(10))}\n({g['findings']} findings)" for g in by_group["baseline"]])
    axes.legend(frameon=False, ncols=2, loc="lower center", bbox_to_anchor=(0.5, 1.0))
    _save(figure, "fix_rate_by_group.png")


def draw_scaling(text: str) -> None:
    """Throughput and response time of the web servers during the load test."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = [line.split() for line in text.splitlines() if line[:1].isdigit()]
    minutes = [(i + 1) / 2 for i in range(len(rows))]  # one line every 30 seconds
    servers = [int(row[6]) for row in rows]
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    figure, panels = plt.subplots(2, 1, figsize=(5.2, 4.2), sharex=True)
    for axes, column, label in ((panels[0], 1, "Scans per second"), (panels[1], 2, "Median response (s)")):
        values = [float(row[column]) for row in rows]
        axes.plot(minutes, values, color=COLOURS["proposed"], linewidth=2)
        axes.set_ylim(0, max(values) * 1.25)
        axes.set_ylabel(label)
        axes.grid(axis="y", color="#e3e7eb")
        for i in range(1, len(rows)):
            if servers[i] != servers[i - 1]:
                axes.axvline(minutes[i] - 0.5, color="#6b7680", linewidth=1, linestyle="--")
                if axes is panels[0]:
                    axes.text(minutes[i] - 0.7, axes.get_ylim()[1], f"{servers[i - 1]} servers", ha="right", va="top")
                    axes.text(minutes[i] - 0.3, axes.get_ylim()[1], f"{servers[i]} servers", ha="left", va="top")
    panels[1].set_xlabel("Minutes since the start of the load test (16 users)")
    figure.align_ylabels(panels)
    figure.tight_layout()
    _save(figure, "scaling.png")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--price-in", type=float, required=True)
    parser.add_argument("--price-out", type=float, required=True)
    args = parser.parse_args()
    runs = {method: load(method, args.runs) for method in LABELS}
    result = compare(runs, args.price_in, args.price_out)
    result["details"] = details({m: [records for records, _ in items] for m, items in runs.items()},
                                s3io.get_json("processed/findings.json"))
    lines = ["| Metric | Baseline | Agent |", "|---|---|---|", *("| " + " | ".join(row) + " |" for row in result["rows"])]
    low, high = result["interval_95"]
    lines.append(f"\nDifference in verified fix rate: {result['difference_points']} points (95% interval {low} to {high}), "
                 f"{result['findings']} findings, {result['runs']} runs per approach.")
    s3io.put_json("results/summary/comparison.json", result)
    s3io.put_bytes("results/summary/comparison.md", "\n".join(lines).encode("utf-8"), "text/markdown")
    draw(result["per_run"], result["by_group"])
    if s3io.exists(LOAD_TEST):
        draw_scaling(s3io.get_bytes(LOAD_TEST).decode("utf-8"))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
