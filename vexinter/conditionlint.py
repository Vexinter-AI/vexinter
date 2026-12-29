"""`vexinter conditions lint`: mutation-test verification conditions
against a corpus of recorded runs, for CI.

Input formats:

- ``--corpus``: a ``.jsonl`` file (one recorded run per line), a
  ``.json`` file holding a list of runs (or ``{"runs": [...]}``), or a
  directory of those. Each run is::

      {"observations": {"<system>|<canonical query>": <data or null>},
       "fault_class": "missing_invoice",   # optional: marks known-bad
       "input": {...}, "steps": [...]}      # optional eval context

  ``observations`` keys are ``snapshot_key(system, query)`` values; use
  ``vexinter.core.conditions.snapshot_key`` to build them.

- ``--templates``: a ``.json`` manifest — either a list of
  ``{"template_id", "condition", "operation_class"?}`` entries, a
  ``{"templates": [...]}`` object, or a ``{id: spec}`` mapping — or a
  directory of ``.json`` files (filename stem becomes the id; a file
  may be a bare condition tree or an object with ``condition``).

Exit status: 1 when any template reports ``coverage_holes`` (a fault
class produced enough silent passes to warn), 0 otherwise.
``insufficient_evidence`` never fails the build: it means the corpus is
too small to judge, and the report always prints the run count.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .core.conditions import mutation_lint, validate_condition


def _load_json_file(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_corpus(path: Path) -> list[dict]:
    """Loads recorded runs from a .jsonl/.json file or a directory."""
    files = (sorted(path.glob("*.jsonl")) + sorted(path.glob("*.json"))
             if path.is_dir() else [path])
    if not files:
        raise ValueError(f"no corpus files under {path}")
    runs: list[dict] = []
    for f in files:
        if f.suffix == ".jsonl":
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        runs.append(json.loads(line))
        else:
            data = _load_json_file(f)
            if isinstance(data, dict) and isinstance(data.get("runs"),
                                                      list):
                data = data["runs"]
            if not isinstance(data, list):
                raise ValueError(
                    f"{f}: expected a list of runs or {{'runs': [...]}}")
            runs.extend(data)
    for i, run in enumerate(runs):
        if not isinstance(run, dict) or not isinstance(
                run.get("observations"), dict):
            raise TypeError(
                f"corpus run {i} needs an 'observations' object")
    return runs


def _template_entry(tid: str, spec: Any) -> dict:
    if isinstance(spec, dict) and "condition" in spec:
        cond = spec["condition"]
        oc = spec.get("operation_class")
    else:
        cond, oc = spec, None
    if not isinstance(cond, dict):
        raise TypeError(f"template '{tid}': condition must be an object")
    validate_condition(cond)
    return {"template_id": tid, "condition": cond,
            "operation_class": oc}


def load_templates(path: Path) -> list[dict]:
    """Loads template specs from a manifest .json or a directory."""
    if path.is_dir():
        entries = []
        for f in sorted(path.glob("*.json")):
            entries.append(_template_entry(f.stem, _load_json_file(f)))
        if not entries:
            raise ValueError(f"no template files under {path}")
        return entries
    data = _load_json_file(path)
    if isinstance(data, dict) and "templates" in data:
        data = data["templates"]
    if isinstance(data, list):
        out = []
        for i, spec in enumerate(data):
            tid = (spec.get("template_id") or spec.get("id")
                   if isinstance(spec, dict) else None) or f"template-{i}"
            out.append(_template_entry(tid, spec))
        return out
    if isinstance(data, dict):
        return [_template_entry(tid, spec) for tid, spec in data.items()]
    raise ValueError(f"{path}: unrecognized templates format")


def _print_report(rep: dict) -> None:
    corpus = rep["corpus"]
    print(f"[{rep.get('template_id', '?')}] status={rep['status']} "
          f"runs={corpus['runs']} known_bad={corpus['known_bad']} "
          f"op={rep['operation_class']}")
    for c in rep["clauses"]:
        print(f"    {c['verdict']:<14} {c['label']} "
              f"(catches={c['catches']} flips={c['flips']})")
    for w in rep["warnings"]:
        print(f"    warning: {w}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="vexinter conditions lint",
        description="Mutation-test conditions against a recorded corpus")
    ap.add_argument("--corpus", required=True, type=Path,
                    help=".jsonl/.json corpus file or directory")
    ap.add_argument("--templates", required=True, type=Path,
                    help="templates manifest .json or directory")
    ap.add_argument("--operation-class", default=None,
                    help="default operation class for templates that "
                         "do not declare one (default: read)")
    ap.add_argument("--show-min", type=int, default=None,
                    help="minimum corpus runs before clauses are "
                         "scored (default: library SHOW_MIN_RUNS)")
    ap.add_argument("--format", choices=["text", "json"],
                    default="text")
    ap.add_argument("--no-fail", action="store_true",
                    help="always exit 0 (report only)")
    args = ap.parse_args(argv)

    try:
        corpus = load_corpus(args.corpus)
        templates = load_templates(args.templates)
    except (OSError, TypeError, ValueError) as e:
        print(f"vexinter conditions lint: {e}", file=sys.stderr)
        return 2

    kwargs = {}
    if args.show_min is not None:
        kwargs["show_min"] = args.show_min
    reports = []
    for t in templates:
        oc = (t["operation_class"] or args.operation_class or "read")
        rep = mutation_lint(t["condition"], corpus,
                            operation_class=oc, **kwargs)
        rep["template_id"] = t["template_id"]
        reports.append(rep)

    if args.format == "json":
        print(json.dumps(reports, indent=2))
    else:
        for rep in reports:
            _print_report(rep)

    failed = any(r["status"] == "coverage_holes" for r in reports)
    if failed and not args.no_fail:
        print("vexinter conditions lint: coverage holes found",
              file=sys.stderr)
        return 1
    return 0
