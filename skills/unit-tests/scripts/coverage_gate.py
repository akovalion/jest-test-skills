"""Offline comparison of reviewed coverage goals, effective Jest thresholds and Istanbul totals."""
import argparse
from decimal import Decimal
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import sys

KEYS = ("statements", "branches", "functions", "lines")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(items):
    require(len(items) == len(dict(items)), "Duplicate coverage key")
    return dict(items)


def local(path):
    require(path.resolve() == path and path.is_file() and 0 < path.stat().st_size <= 64 * 1024**2,
            "Missing or unsafe coverage input: " + path.name)
    return path


def limits(values, allow_negative):
    require(isinstance(values, dict) and set(values) <= set(KEYS), "Unknown coverage metric")
    for value in values.values():
        require(type(value) in (int, float) and
                (0 <= value <= 100 or allow_negative and type(value) is int and value < 0),
                "Invalid coverage threshold")
    return values


def compare(policy, config, summary, root, inventory):
    require(isinstance(policy, dict) and set(policy) == {"goals", "baseline", "files"},
            "Expected goals, baseline and reviewed files")
    expected = policy["files"]
    require(isinstance(expected, list) and expected and all(isinstance(s, str) and s for s in expected)
            and len(expected) == len(set(expected)), "Missing or duplicate coverage targets")
    goals = limits(policy["goals"], False)
    baseline = limits(policy["baseline"], True)
    glob = config["globalConfig"]
    require(glob["rootDir"] == str(root) and len(config["configs"]) == 1
            and config["configs"][0]["rootDir"] == str(root), "Wrong Jest root or multiple projects")
    threshold = glob.get("coverageThreshold")
    if threshold is None:
        threshold = {}
    require(isinstance(threshold, dict) and set(threshold) <= {"global"},
            "Scoped thresholds require a separate check")
    current = limits(threshold.get("global", {}), True)
    require(goals or baseline or current, "Define a reviewed coverage target or threshold")
    totals = summary["total"]
    files = set(summary) - {"total"}
    require(files, "Missing per-file coverage")
    observed = set()
    for name in files:
        path = local(Path(name))
        rel = path.relative_to(root).as_posix()
        require(path.as_posix() == name and rel in inventory and rel not in observed
                and not rel.startswith("openspec/") and path.name not in ("package.json", "package-lock.json")
                and not re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", rel, re.I)
                and "__tests__" not in path.parts, "Foreign or non-source coverage input")
        observed.add(rel)
    require(observed == set(expected), "Measured files differ from reviewed coverage scope")
    for literal in glob.get("collectCoverageFrom") or []:
        if not any(char in literal for char in "!*?{}[]()"):
            rel = Path(literal.replace("<rootDir>", str(root)))
            require((rel.relative_to(root) if rel.is_absolute() else rel).as_posix() in observed,
                    "Explicit Jest coverage target is missing")
    rows = []
    for key in KEYS:
        total, covered = 0, 0
        for name in files:
            field = summary[name][key]
            n, hit = field["total"], field["covered"]
            require(type(n) is int and type(hit) is int and 0 <= hit <= n and not field.get("skipped"),
                    "Invalid or skipped observations")
            require(type(field["pct"]) in (int,float) and
                    field["pct"] == ((10000 * hit // n) / 100 if n else 100),
                    "Inconsistent coverage percentage for a file")
            total += n
            covered += hit
        raw = totals[key]
        require(type(raw["total"]) is int and type(raw["covered"]) is int and
                (total, covered) == (raw["total"], raw["covered"]) and not raw.get("skipped"),
                "Inconsistent coverage total")
        # Istanbul truncates displayed percentages. Never trust a rounded value for acceptance.
        measured = (10000 * covered // total) / 100 if total else 100
        pct = raw["pct"]
        require(type(pct) in (float, int) and pct == measured, "Inconsistent displayed percentage")
        goal, old, active = goals.get(key), baseline.get(key), current.get(key)
        issues = []
        if old is not None and (active is None or (old < 0) != (active < 0) or active < old):
            issues.append("threshold-lowered-or-removed")
        for label, floor in (("goal", goal), ("baseline", old), ("jest", active)):
            if floor is None:
                continue
            if (not total or (floor >= 0 and 100 * covered < Decimal(str(floor)) * total)
                    or (floor < 0 and total - covered > -floor)):
                issues.append(label)
        rows.append(dict(metric=key, goal=goal, baseline=old, jest=active,
                         actual=measured if total else None, issues=issues))
    require(any(r["actual"] is not None for r in rows), "No coverage observations")
    return rows


def evaluate(state, inventory, code_time):
    root, task = Path(state["module"]), Path(state["task"])
    design = local(Path(state["directory"]) / "design.md")
    entries = [line.split(":", 1)[1] for line in design.read_text(encoding="utf-8").splitlines()
               if line.strip().startswith("coverage-policy:")]
    require(len(entries) == 1, "Expected one reviewed coverage-policy in design.md")
    policy = json.loads(entries[0], object_pairs_hook=unique)
    require(isinstance(policy, dict) and set(policy) in ({"combined"}, {"unit", "integration"}),
            "Expected combined coverage or separate unit and integration targets")
    artifacts, rows, selectors = {}, [], []
    for scope in sorted(policy):
        values = []
        for filename in ("config.json", "coverage-summary.json"):
            name = "coverage-proof/" + scope + "/" + filename
            path = local(task / name)
            require(path.stat().st_mtime_ns >= code_time, "Stale coverage inputs")
            raw = path.read_bytes()
            artifacts[name] = hashlib.sha256(raw).hexdigest()
            values.append(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique))
        glob = values[0]["globalConfig"]
        project = values[0]["configs"][0]
        selectors.append([{k:v for k,v in obj.items() if k in (
            "testMatch", "testRegex", "testPathIgnorePatterns", "roots", "testPathPattern",
            "testPathPatterns", "testNamePattern", "runTestsByPath", "filter")}
            for obj in (glob, project)])
        output = glob.get("coverageDirectory")
        require(output is None or Path(output) == task / "coverage-proof" / scope,
                "Jest coverageDirectory does not match the requested scope")
        for row in compare(policy[scope], *values, root, inventory):
            rows.append(dict(row, scope=scope))
    if "unit" in policy:
        require(selectors[0] != selectors[1], "Both levels select the same test suite")
    binding = [state["module"], state["change"], inventory, artifacts]
    stamp = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return dict(status="limited" if any(r["issues"] for r in rows) else "ok",
                rows=rows, artifacts=artifacts, receipt=stamp)


def check(state, inventory):
    root = Path(state["module"])
    code_time = max(((root / name).lstat().st_mtime_ns for name in inventory
                     if not name.startswith("openspec/")), default=0)
    try:
        return evaluate(state, inventory, code_time)
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError,
            OverflowError, RuntimeError) as error:
        return dict(status="unverified", rows=[], artifacts={}, error=type(error).__name__)


def lists(root, inventory, paths, state=None):
    expected = {name for name in inventory if not name.startswith("openspec/")
                and re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", name, re.I)}
    discovered = set()
    planned = {}
    if state:
        tasks = Path(state["directory"]) / "tasks.md"
        reader = local(Path(__file__).resolve().with_name("spec_coverage.py"))
        spec = importlib.util.spec_from_file_location("scenarios", reader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for level, _, body in module.task_rows(local(tasks)):
            for name in re.findall(r"(?:-|в) `([^`]+)`", body)[:1]:
                require(planned.setdefault(name, level) == level, "Suite assigned to both levels")
    expected.update(name for name in planned if name in inventory)
    latest = max(((root / name).lstat().st_mtime_ns for name in inventory if not name.startswith("openspec/")
                  and (root / name).exists()), default=0)
    for level,path in enumerate(paths):
        source = local(path.absolute())
        require(source.stat().st_mtime_ns >= latest, "Stale --listTests evidence")
        rows = json.loads(source.read_text(encoding="utf-8-sig"))
        require(isinstance(rows, list) and rows, "Missing suite list")
        for entry in rows:
            name = local(Path(entry)).relative_to(root).as_posix()
            require(name in inventory and name not in discovered, "Unknown or overlapping test: " + name)
            require(planned.get(name, level) == level, "Wrong Jest level: " + name)
            discovered.add(name)
    return dict(status="limited" if expected - discovered else "ok",
                suites=len(discovered), omitted=sorted(expected - discovered))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--lists", nargs=2, type=Path, metavar=("INT", "UNIT"))
    args = parser.parse_args()
    try:
        root = Path.cwd().resolve()
        source = local(Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py")
        spec = importlib.util.spec_from_file_location("handoff", source)
        handoff = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(handoff)
        state = handoff.inspect(root, args.change)
        inventory = handoff.pc.inventory(root)["files"]
        if args.lists:
            result = lists(root, inventory, args.lists, state)
        else:
            result = evaluate(state, inventory, max(
                ((root / name).lstat().st_mtime_ns for name in inventory
                 if not name.startswith("openspec/")), default=0))
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0 if result["status"] == "ok" else 1)
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError, RuntimeError) as error:
        print("Coverage not verified: " + str(error), file=sys.stderr)
        sys.exit(2)
