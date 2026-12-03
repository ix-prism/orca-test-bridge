"""orca-gcode-diff adapter: slice the same model with two builds and diff the G-code semantically.

    from orca_bridge.integrations.gcode_diff import slice_and_diff
    ab = slice_and_diff("GC042.3mf", exe_a=baseline_exe, exe_b=candidate_exe, out_dir="out/ab",
                        rules={"expect": [...], "allow": [...]})
    ab.verdict      # PASS / FAIL / NOT_TRIGGERED (gate), DIFFED (no rules) or ERROR

    python -m orca_bridge.integrations.gcode_diff MODEL EXE_A EXE_B OUT [--rules R.json] [--allow-noise]

orca-gcode-diff is an optional dependency: `pip install orca-gcode-diff`, or a checkout found via
$ORCA_GCODE_DIFF_DIR or next to this repository (../orca-gcode-diff). Nothing here is imported
by the rest of orca_bridge.

Evidence (AGENTS.md rule 3) is written to <out>/ab_result.json: both executables with SHA-256,
exit codes and slice times, effective-config mismatches, the diff summary, high findings and the
gate verdict. A slice failure or a config mismatch makes the verdict ERROR, never PASS.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

from ..cli_runner import OrcaCliRunner

_REPO = pathlib.Path(__file__).resolve().parents[3]


def load_gcode_diff():
    """Import gcode_diff.api from an installed package or a sibling checkout."""
    try:
        from gcode_diff import api  # type: ignore
        return api
    except ImportError:
        pass
    candidates = [os.environ.get("ORCA_GCODE_DIFF_DIR", ""), str(_REPO.parent / "orca-gcode-diff")]
    for c in candidates:
        py = pathlib.Path(c) / "python"
        if c and (py / "gcode_diff" / "api.py").is_file():
            sys.path.insert(0, str(py))
            from gcode_diff import api  # type: ignore
            return api
    raise ImportError("orca-gcode-diff not found: pip install orca-gcode-diff, or set ORCA_GCODE_DIFF_DIR "
                      "to its checkout")


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class ABDiffResult:
    verdict: str                        # PASS / FAIL / NOT_TRIGGERED / DIFFED / ERROR
    out_dir: str
    result_dir: str | None = None
    reason: str = ""
    runs: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    findings_high: list[dict[str, Any]] = field(default_factory=list)
    gate: dict[str, Any] | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False, default=str)


def slice_and_diff(model: str | os.PathLike[str], exe_a: str | os.PathLike[str], exe_b: str | os.PathLike[str],
                   out_dir: str | os.PathLike[str], *, overrides=None, rules: dict[str, Any] | None = None,
                   plate: int = 0, diff_plate: int = 1, jobs: int | None = None, allow_newer_file: bool = True,
                   expected_config: dict[str, Any] | None = None, timeout_sec: float = 1800.0) -> ABDiffResult:
    """Slice `model` with exe_a (baseline) and exe_b (candidate), diff plate `diff_plate`, gate with `rules`.

    Both slices use their own fresh --datadir (OrcaCliRunner) and the same overrides, so differences
    come from the builds. allow_newer_file is on by default: v2.4.1's CLI rejects 2.3.x projects
    otherwise (exit -24), and it must be the same on both sides.
    """
    api = load_gcode_diff()
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ab = ABDiffResult(verdict="ERROR", out_dir=str(out))
    outputs: dict[str, pathlib.Path] = {}
    for side, exe in (("a", pathlib.Path(exe_a)), ("b", pathlib.Path(exe_b))):
        runner = OrcaCliRunner(exe)
        res = runner.slice(model, overrides, plate=plate, out_dir=out / f"slice_{side}", timeout_sec=timeout_sec,
                           allow_newer_file=allow_newer_file, expected_config=expected_config)
        ab.runs[side] = {
            "exe": str(exe), "exe_sha256": _sha256(exe), "exit_code": res.exit_code, "wall_ms": res.wall_ms,
            "timed_out": res.timed_out, "output_3mf": str(res.output_3mf) if res.output_3mf else None,
            "config_mismatches": res.config_mismatches, "config_handling": res.config_handling,
            "stderr_tail": res.stderr[-2000:] if res.exit_code != 0 else "",
        }
        if res.exit_code != 0 or res.output_3mf is None:
            ab.reason = f"slice {side} failed (exit {res.exit_code}{', timeout' if res.timed_out else ''})"
        elif res.config_mismatches:
            ab.reason = f"slice {side}: effective config differs from expected: {res.config_mismatches[:5]}"
        else:
            outputs[side] = res.output_3mf
    if len(outputs) == 2 and not ab.reason:
        r = api.run(outputs["a"], outputs["b"], out / "diff", plate=diff_plate, jobs=jobs)
        ab.result_dir = str(r.root)
        s = r.summary
        ab.summary = {k: s.get(k) for k in ("match_rate", "config_changed", "config_added_removed", "findings",
                                            "match_stats", "timings_s")}
        ab.summary["producers"] = {side: s[side].get("producer") for side in ("a", "b")}
        ab.summary["status"] = {side: s["totals"][side]["status"] for side in ("a", "b")}
        ab.findings_high = r.findings(severity="high", limit=20)
        if rules:
            ab.gate = r.gate(rules)
            ab.verdict = ab.gate["verdict"]
        else:
            ab.verdict = "DIFFED"
    (out / "ab_result.json").write_text(ab.to_json(), encoding="utf-8")
    return ab


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Slice one model with two Snapmaker Orca builds and diff the G-code")
    ap.add_argument("model"); ap.add_argument("exe_a"); ap.add_argument("exe_b"); ap.add_argument("out")
    ap.add_argument("--rules", help="gate rules JSON (orca-gcode-diff gate format)")
    ap.add_argument("--allow-noise", action="store_true", help="allow order / direction / resegmented changes")
    ap.add_argument("--plate", type=int, default=0, help="plate to slice (0 = all)")
    ap.add_argument("--diff-plate", type=int, default=1)
    ap.add_argument("--jobs", type=int)
    args = ap.parse_args(argv)
    rules: dict[str, Any] | None = json.loads(pathlib.Path(args.rules).read_text(encoding="utf-8")) if args.rules else None
    if args.allow_noise:
        rules = rules or {}
        rules.setdefault("allow", []).append({"kind": ["order", "direction", "unmatched:resegmented"]})
    ab = slice_and_diff(args.model, args.exe_a, args.exe_b, args.out, rules=rules, plate=args.plate,
                        diff_plate=args.diff_plate, jobs=args.jobs)
    print(json.dumps({"verdict": ab.verdict, "reason": ab.reason, "result_dir": ab.result_dir,
                      "match_rate": ab.summary.get("match_rate"),
                      "high_findings": [f["title"] for f in ab.findings_high]}, ensure_ascii=False, indent=2))
    return {"PASS": 0, "DIFFED": 0, "FAIL": 1, "NOT_TRIGGERED": 3}.get(ab.verdict, 2)


if __name__ == "__main__":
    sys.exit(main())
