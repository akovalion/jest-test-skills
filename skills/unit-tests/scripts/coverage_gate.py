"""Offline comparison of reviewed coverage goals, effective Jest thresholds and Istanbul totals."""
import argparse
from decimal import Decimal
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True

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


def scope_targets(policy, root):
    require(isinstance(policy, dict) and set(policy) == {"goals", "baseline", "files"},
            "Expected goals, baseline and reviewed files")
    expected = policy["files"]
    require(isinstance(expected, list) and expected and all(isinstance(s, str) and s for s in expected)
            and len(expected) == len(set(expected)), "Missing or duplicate coverage targets")
    goals = limits(policy["goals"], False)
    baseline = limits(policy["baseline"], True)
    for name in expected:
        path = Path(name)
        require(path.as_posix() == name and not path.is_absolute() and ".." not in path.parts
                and name.isprintable() and not re.search(r"[\\*?\[\]{}]", name)
                and not (set(path.parts) & {"openspec", "node_modules", ".git", ".test-work", "__tests__"})
                and path.name not in ("package.json", "package-lock.json")
                and not re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", name, re.I)
                and (root / path).resolve() == root / path and (root / path).is_file(),
                "Expected an existing module source, check coverage-policy files")
    return expected, goals, baseline


def read_policy(design, root=None):
    entries = [line.split(":", 1)[1] for line in design.splitlines()
               if line.strip().startswith("coverage-policy:")]
    require(len(entries) == 1, "Expected one reviewed coverage-policy in design.md")
    policy = json.loads(entries[0], object_pairs_hook=unique)
    require(isinstance(policy, dict) and set(policy) in ({"combined"}, {"unit", "integration"}),
            "Expected combined coverage or separate unit and integration targets")
    if root is not None:
        for scope in policy.values():
            scope_targets(scope, root)
    return policy


def measurements(summary, expected, root, inventory):
    """Always validate the counters, even if a policy has no thresholds yet."""
    totals = summary["total"]
    files = set(summary) - {"total"}
    require(files, "Missing per-file coverage")
    observed = set()
    for name in files:
        path = Path(name)
        rel = path.relative_to(root).as_posix()
        require(path.as_posix() == name and rel in inventory and rel not in observed and ".." not in path.parts,
                "Foreign or non-source coverage input")
        local(path)
        observed.add(rel)
    expected = set(expected)
    product = {str(root / name) for name in observed & expected}
    data = dict(missing=sorted(expected-observed), extra=sorted(observed-expected),
                measured=len(product), expected=len(expected), jest={}, product={}, gaps={})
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
        data["jest"][key] = dict(total=total, covered=covered, pct=measured if total else None)
        n = sum(summary[p][key]["total"] for p in product)
        hit = sum(summary[p][key]["covered"] for p in product)
        data["product"][key] = dict(total=n, covered=hit, pct=(10000*hit//n)/100 if n else None)
        data["gaps"][key] = sorted(Path(p).relative_to(root).as_posix() for p in product
                                    if summary[p][key]["covered"] < summary[p][key]["total"])
    return data


def validate_config(config, root):
    glob = config["globalConfig"]
    require(glob["rootDir"] == str(root) and len(config["configs"]) == 1
            and config["configs"][0]["rootDir"] == str(root), "Wrong Jest root or multiple projects")
    require(glob.get("collectCoverage") is True and isinstance(glob.get("coverageReporters"), list)
            and "json-summary" in glob["coverageReporters"],
            "Require --coverage and --coverageReporters=json-summary")
    for options in (glob, config["configs"][0]):
        for flag in ("testNamePattern", "testPathPattern", "testPathPatterns", "runTestsByPath",
                     "findRelatedTests", "listTests", "filter", "onlyChanged", "onlyFailures",
                     "changedSince", "changedFilesWithAncestor", "lastCommit", "shard", "watch", "watchAll"):
            require(not options.get(flag), "Partial coverage selector: " + flag)
    threshold = glob.get("coverageThreshold")
    if threshold is None:
        threshold = {}
    require(isinstance(threshold, dict) and set(threshold) <= {"global"},
            "Scoped thresholds require a separate check")
    return limits(threshold.get("global", {}), True)


def compare(policy, config, summary, root, inventory, *, facts=None, measure_only=False):
    expected, goals, baseline = scope_targets(policy, root)
    current = validate_config(config, root)
    glob = config["globalConfig"]
    observed = {Path(p).relative_to(root).as_posix() for p in summary if p != "total"}
    info = measurements(summary, expected, root, inventory)
    if facts is not None:
        facts.update(info)
    if not measure_only:
        require(goals or baseline, "Discussion only. Define a reviewed coverage target or threshold")
        verify_scope(glob, expected, observed, info, root)
    return compare_metrics(info, goals, baseline, current, measure_only)


def verify_scope(glob, expected, observed, info, root):
    require(observed == set(expected), "Measured files differ from reviewed coverage scope. Missing " +
            str(info["missing"]) + ", extra " + str(info["extra"]))
    for literal in glob.get("collectCoverageFrom") or []:
        if not any(char in literal for char in "!*?{}[]()"):
            rel = Path(literal.replace("<rootDir>", str(root)))
            require((rel.relative_to(root) if rel.is_absolute() else rel).as_posix() in observed,
                    "Explicit Jest coverage target is missing")


def compare_metrics(info, goals, baseline, current, measure_only):
    rows = []
    for key in KEYS:
        value = info["jest"][key]
        total, covered, measured = value["total"], value["covered"], value["pct"]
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
    if not measure_only:
        require(any(r["actual"] is not None for r in rows), "No coverage observations")
    return rows


def reconcile_map(report, summary):
    """Istanbul counts an executed line once, regardless of statements on that line."""
    files = report["coverageMap"]
    require(isinstance(files, dict) and files.keys() == set(summary) - {"total"}, "Coverage map file mismatch")
    for path, data in files.items():
        statements, functions, branches = data["s"], data["f"], data["b"]
        for counts, mapping in ((statements,"statementMap"), (functions,"fnMap"), (branches,"branchMap")):
            require(isinstance(counts,dict) and counts.keys() == data[mapping].keys(),
                    "Coverage map keys mismatch")
        lines = {}
        for identifier, count in statements.items():
            line = data["statementMap"][identifier]["start"]["line"]
            require(type(line) is int and line > 0 and type(count) is int and count >= 0, "Invalid statement counter")
            lines[line] = max(lines.get(line, 0), count)
        require(all(isinstance(row, list) for row in branches.values()), "Invalid branch counters")
        hits = {"lines":lines.values(), "statements":statements.values(), "functions":functions.values(),
                "branches":[n for group in branches.values() for n in group]}
        for key, values in hits.items():
            require(all(type(n) is int and n >= 0 for n in values), "Invalid coverage counters")
            measured = summary[path][key]
            require((len(values),sum(n > 0 for n in values)) == (measured["total"],measured["covered"]),
                    "Coverage map and summary disagree on " + key + " for " + path)


def check_report(data, code_time, end_time):
    """Validate metadata common to full suites and the separate coverage run."""
    require(data["success"] is True and data["wasInterrupted"] is False, "Unsuccessful Jest run")
    require(data.get("snapshot", {}).get("failure", False) is False, "Jest snapshot failure")
    started = data.get("startTime")
    require(type(started) is int and 0 < started and code_time // 1000000 <= started <= end_time // 1000000,
            "Jest startTime must be between the last module change and the saved report")


def check_assertion(case, *, reduced=False):
    ancestors, title = case.get("ancestorTitles"), case.get("title")
    require(isinstance(ancestors, list) and all(isinstance(s, str) for s in ancestors)
            and isinstance(title, str) and title.strip() and case.get("fullName") == " ".join([*ancestors, title]),
            "Jest fullName differs from ancestorTitles and title")
    require(case["status"] == "passed" and not case.get("failureMessages") and not case.get("failureDetails")
            and not case.get("retryReasons"), "Skipped, failed or retried Jest test")
    # Only the uninstrumented Jest 27.5.1 coverage JSON omits these fields.
    # Its full-suite evidence must still pass the normal checks after the circus merge.
    if reduced and not {"failing", "invocations", "numPassingAsserts"}.intersection(case):
        return
    require(case.get("failing") is False and type(case.get("invocations")) is int
            and case["invocations"] == 1 and type(case.get("numPassingAsserts")) is int
            and case["numPassingAsserts"] > 0, "Expected one ordinary Jest execution with assertions")


def check_run(data, expected, code_time, end_time, *, reduced=False):
    check_report(data, code_time, end_time)
    actual = {}
    for result in data["testResults"]:
        name, assertions = result["name"], result["assertionResults"]
        require(result["status"] == "passed" and name not in actual and assertions,
                "Partial or duplicate coverage suite")
        for case in assertions:
            check_assertion(case, reduced=reduced)
        actual[name] = sorted(a["fullName"] for a in assertions)
    n = sum(len(tests) for tests in actual.values())
    require(actual and (expected is None or actual == expected), "Coverage run differs from the full Jest suites. Check paths and fullName")
    for field in ("numTotalTests", "numPassedTests", "numTotalTestSuites", "numPassedTestSuites"):
        require(type(data[field]) is int and data[field] == (len(actual) if field.endswith("Suites") else n),
                "Inconsistent coverage test totals")
    for field in ("numFailedTestSuites", "numFailedTests", "numPendingTestSuites",
                  "numPendingTests", "numRuntimeErrorTestSuites", "numTodoTests"):
        require(type(data.get(field, 0)) is int and not data.get(field), "Incomplete coverage run")
    return actual


def evaluate(state, inventory, code_time, suites=None, *, details=None, observations=None,
             measure_only=False, configs_only=False, coverage_lists=None, require_run=False):
    root, task = Path(state["module"]), Path(state["task"])
    design = local(Path(state["directory"]) / "design.md")
    # compare() validates each target once against the actual files.
    policy = read_policy(design.read_text(encoding="utf-8"))
    folder = state.get("coverage_dir", "coverage-proof")
    require(isinstance(folder, str) and folder and folder.isprintable() and "\\" not in folder
            and Path(folder).as_posix() == folder and not Path(folder).is_absolute()
            and ".." not in Path(folder).parts and folder != "." and (task / folder).resolve() == task / folder,
            "Use a relative coverage folder inside T")
    if suites is not None:
        require(set(suites) == {"unit", "integration"} and all(suites.values())
                and not set(suites["unit"]).intersection(suites["integration"]), "Expect two disjoint Jest suites")
    artifacts, rows, selectors, issues = {}, [], [], []
    for scope in sorted(policy):
        values = []
        files = ["config.json", "coverage-summary.json"]
        if configs_only:
            files = ["config.json"]
        elif require_run or measure_only or suites is not None or (task / folder / scope / "run.json").exists():
            files.append("run.json")
        observed_at = {}
        started = time.monotonic()
        for filename in files:
            name = folder + "/" + scope + "/" + filename
            path = local(task / name)
            observed_at[filename] = path.stat().st_mtime_ns
            require(observed_at[filename] >= code_time, "Stale coverage inputs")
            if observations is None:
                raw = path.read_bytes()
                artifacts[name] = hashlib.sha256(raw).hexdigest()
                values.append(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique))
            else:
                value, artifacts[name] = observations[name]
                values.append(value)
        loaded = time.monotonic()
        glob = values[0]["globalConfig"]
        project = values[0]["configs"][0]
        selectors.append([{k:v for k,v in obj.items() if k in (
            "testMatch", "testRegex", "testPathIgnorePatterns", "roots", "testPathPattern",
            "testPathPatterns", "testNamePattern", "runTestsByPath", "filter")}
            for obj in (glob, project)])
        output = glob.get("coverageDirectory")
        expected_output = task / folder / scope
        require(output and Path(output) == expected_output,
                f"Expected --coverageDirectory={expected_output} for {scope}")
        if configs_only:
            scope_targets(policy[scope], root)
            validate_config(values[0], root)
            continue
        mapped = len(values) == 3 and "coverageMap" in values[2]
        if len(values) == 3:
            expected = None
            if suites is not None:
                expected = {**suites["unit"], **suites["integration"]} if scope == "combined" else suites[scope]
            check_run(values[2], expected, code_time,
                      min(observed_at["coverage-summary.json"], observed_at["run.json"]),
                      reduced=values[0].get("version") == "27.5.1")
            if mapped:
                reconcile_map(values[2], values[1])
            else:
                require(measure_only, "Missing coverageMap for " + scope + ". Measurement only")
        measurement = {}
        try:
            for row in compare(policy[scope], values[0], values[1], root, inventory,
                               facts=measurement, measure_only=measure_only):
                rows.append(dict(row, scope=scope))
        except ValueError as error:
            if details is None or not measurement or measure_only:
                raise
            # Keep valid counters for every scope even if comparison is blocked.
            issues.append(scope + ": " + str(error))
        if details is not None:
            measurement["map_status"] = "matched" if mapped else "unavailable"
            measurement["thresholds"] = bool(policy[scope]["goals"] or policy[scope]["baseline"])
            measurement["jest_thresholds"] = sorted((values[0]["globalConfig"].get("coverageThreshold")
                                                     or {}).get("global", {}))
            measurement["violations"] = [r["metric"] for r in rows if r["scope"] == scope and r["issues"]]
            details[scope] = dict(measurements=measurement,
                read_json_seconds=round(loaded - started, 6),
                validation_seconds=round(time.monotonic() - loaded, 6),
                files={Path(p).relative_to(root).as_posix():
                       {k: [v[k]["covered"], v[k]["total"]] for k in KEYS}
                       for p, v in values[1].items() if p != "total"})
    if "unit" in policy:
        require(selectors[0] != selectors[1], "Both levels select the same test suite")
    require(not issues, " | ".join(issues))
    if configs_only:
        count = 3 if "combined" in policy else 2
        require(coverage_lists and len(coverage_lists) == count,
                "Supply --coverage-lists INT UNIT" + (" COMBINED" if count == 3 else ""))
        selection = lists(root, inventory, coverage_lists[:2], state, membership_only=True)
        require(selection["status"] == "ok", "Incomplete coverage selection. Check --listTests")
        if count == 3:
            names = json.loads(local(coverage_lists[2].absolute()).read_text(encoding="utf-8-sig"))
            require(isinstance(names, list) and len(names) == selection["suites"] and
                    set(names) == set(selection["files"]["integration"] + selection["files"]["unit"]),
                    "Partial coverage selection. Check combined --listTests")
        missing = [k for k, v in policy.items() if not (v["goals"] or v["baseline"])]
        return dict(status="ok", configs_only=True, without_thresholds=missing,
                    coverage_mode="measure-only" if missing else "compare")
    if measure_only:
        thresholds = [r for r in rows if any(r[k] is not None for k in ("goal","baseline","jest"))]
        return dict(status="measured", artifacts=artifacts, **({"rows":thresholds} if thresholds else {}))
    binding = [state["module"], state["change"], inventory, artifacts]
    stamp = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return dict(status="limited" if any(r["issues"] for r in rows) else "ok",
                rows=rows, artifacts=artifacts, receipt=stamp)


def check(state, inventory, suites=None):
    root = Path(state["module"])
    code_time = max(((root / name).lstat().st_mtime_ns for name in inventory
                     if not name.startswith("openspec/")), default=0)
    try:
        return evaluate(state, inventory, code_time, suites)
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError,
            OverflowError, RuntimeError) as error:
        return dict(status="unverified", rows=[], artifacts={}, error=type(error).__name__,
                    reason=str(error) if isinstance(error, ValueError) else "Check coverage paths and contents")


def list_proof_path(state, pair, io):
    task = Path(state["task"])
    name = Path(state["reports"]["begin"]["path"]).name
    identity = io.key([name, [[str(path), digest, stamp] for path, digest, stamp in pair]])
    return io.local(task / "list-proofs" / (identity + ".json"))


def _list_binding(state, pair, io, inputs, runtime):
    """The two exact files, in level order, belong to one approved Apply. Ticks may change."""
    task = Path(state["task"])
    begin = state["reports"]["begin"]
    start = io.file(Path(begin["path"]))
    require("begin" in state["current"] and begin.get("verified_start") and start.parent == task
            and start.stat().st_mtime_ns <= min(row[2] for row in pair)
            and io.digest_file(start) == begin["digest"], "Expected --listTests after the current begin")
    for path, digest, stamp in pair:
        rel = path.relative_to(task)
        require(rel.suffix == ".json" and rel.parts[0] != "list-proofs"
                and io.file(path).stat().st_mtime_ns == stamp and io.digest_file(path) == digest,
                "Expected unchanged --listTests JSON under T")
    proof = list_proof_path(state, pair, io)
    key = io.key([proof.stem, state["module"], state["change"], state["plan_id"], state["files_id"],
                  begin["digest"], inputs, runtime])
    return proof, json.dumps(dict(version=1, key=key)).encode()


def _save_lists(state, inventory, pair, io, inputs, runtime=None):
    """Optional for manual checks. Never replace a receipt or adjust any timestamps."""
    try:
        require(not any(value.startswith("link:") for value in inventory.values()), "Linked module input")
        if runtime is None:
            runtime = io.runtime(Path(state["module"]))
    except (OSError, RuntimeError, ValueError):
        return "unavailable"
    proof, expected = _list_binding(state, pair, io, inputs, runtime)
    if not proof.exists():
        proof.parent.mkdir(mode=0o700, exist_ok=True)
        io.put(proof, expected)
    require(local(io.file(proof)).read_bytes() == expected and proof.stat().st_mtime_ns >= max(p[2] for p in pair),
            "Changed --listTests binding. Collect a fresh pair")
    return "bound"


def _restored_lists(state, pair, newer, bindings):
    """Called only after Verify has rechecked all mutation proofs against the review."""
    io, task = bindings["io"], Path(state["task"])
    # Mixed runs already measured the current runtime in strict batch verification.
    runtime = bindings["runtime"] or io.runtime(Path(state["module"]))
    proof, expected = _list_binding(state, pair, io, bindings["inputs"], runtime)
    require(proof.is_file() and local(io.file(proof)).read_bytes() == expected,
            "Missing or changed --listTests binding. Collect a fresh pair")
    recorded = proof.stat().st_mtime_ns
    require(recorded >= max(row[2] for row in pair), "Invalid --listTests binding time")
    for identifier, source in bindings["manual"].items():
        if source not in newer:
            continue
        folder = task / "mutation-individual" / identifier
        phases = [io.file(folder / (phase + ".json")) for phase in ("before", "during", "after")]
        before, during, after = [path.stat().st_mtime_ns for path in phases]
        # If several tests mutated this file, only its final restore can account for the current timestamp.
        if not recorded <= before <= during <= newer[source] <= after:
            continue
        started = [io.load(path)["startTime"] for path in phases]
        if (all(type(value) is int for value in started)
                and recorded // 1000000 <= started[0] <= before // 1000000 <= started[1] <= during // 1000000
                and newer[source] // 1000000 <= started[2] <= after // 1000000):
            del newer[source]
    require(not newer, "Module inputs changed outside the verified --listTests restoration window")
    return proof.relative_to(task).as_posix(), io.sha(expected)


def lists(root, inventory, paths, state=None, *, partial=False, capture=None, bindings=None, list_hashes=None,
          membership_only=False):
    require(len(paths) == 2, "Expected integration and unit --listTests JSON")
    files = {"integration": [], "unit": []}
    expected = {name for name in inventory if not name.startswith("openspec/")
                and re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", name, re.I)}
    discovered = set()
    planned = {}
    if state:
        tasks = Path(state["directory"]) / "tasks.md"
        reader = local(Path(__file__).resolve().with_name("spec_coverage.py"))
        if "handoff" in globals():
            module = handoff.helper("unit-tests/scripts/spec_coverage.py")
        else:
            spec = importlib.util.spec_from_file_location("scenarios", reader)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        lines = local(tasks).read_text(encoding="utf-8").splitlines()

        def planned_paths(rows):
            levels = {}
            for level, _, body in module.parse_task_rows(rows):
                match = re.match(r"^«[^»]+» / «[^»]+» - `([^`]+)`", body)
                require(match, "Missing planned test path")
                name = match[1]
                require(levels.setdefault(name, level) == level, "Suite assigned to both levels")
            return levels

        # An unchecked task still establishes the level, even for partial evidence.
        planned = planned_paths(lines)
        if partial:
            expected.update(planned_paths(row for row in lines if not re.match(r"^\s*[-+*]\s+\[ \]", row)))
        else:
            expected.update(planned)
    times = {name: (root / name).lstat().st_mtime_ns for name in inventory
             if not name.startswith("openspec/") and (root / name).exists()}
    pair = []
    empty_level = None
    for level, path in enumerate(paths):
        source = local(path.absolute())
        stamp = source.stat().st_mtime_ns
        raw = source.read_bytes()
        pair.append((source, hashlib.sha256(raw).hexdigest(), stamp))
        rows = json.loads(raw.decode("utf-8-sig"))
        label = "integration" if level == 0 else "unit"
        require(isinstance(rows, list) and all(isinstance(p, str) for p in rows), f"Invalid --listTests JSON for {label}. Expected an array")
        if not rows:
            require(set(planned.values()) == {1 - level},
                    f"Empty {label} --listTests. Check test files and level config before running mutations")
            empty_level = label
        for entry in rows:
            name = local(Path(entry)).relative_to(root).as_posix()
            require(name in inventory and not name.startswith("openspec/") and name not in discovered,
                    "Unknown or overlapping test: " + name)
            require(planned.get(name, level) == level, "Wrong Jest level: " + name)
            discovered.add(name)
            files[label].append(entry)
    omitted = sorted(expected - discovered)
    result = dict(status="limited" if omitted or empty_level else "ok",
                  suites=len(discovered), omitted=omitted, files=files)
    if empty_level:
        missing = sorted(planned.keys() - discovered)
        require(not missing, "Missing planned tests: " + ", ".join(missing))
        result["empty_level"] = empty_level
    if membership_only:
        # Membership alone never creates a temporal binding. Apply and Verify still check freshness.
        return result
    oldest = min(row[2] for row in pair)
    newer = {name: stamp for name, stamp in times.items() if stamp > oldest}
    if newer:
        require(not partial and result["status"] == "ok" and bindings and bindings.get("manual")
                and not discovered.intersection(newer) and newer.keys() <= set(bindings["manual"].values()),
                "Stale --listTests evidence")
        result["proof"] = _restored_lists(state, pair, newer, bindings)
    elif (bindings and bindings.get("manual") and not partial
          and list_proof_path(state, pair, bindings["io"]).is_file()):
        # A fresh-looking pair can also be explicitly bound. Never drop its environment check.
        result["proof"] = _restored_lists(state, pair, {}, bindings)
    elif capture is not None:
        capture.extend(pair)
    if list_hashes is not None:
        list_hashes.update({p.relative_to(state["task"]).as_posix(): d for p, d, _ in pair})
    return result


def list_preview(root, args, handoff):
    """Validate both lists before calculating any launches. Never run Jest here."""
    runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
    files, journal, pair = {}, [], []
    with runner.io.locked(root):
        state = runner.check_route(root, args.change, capture_files=files, capture_log=journal)
        result = lists(root, files, args.lists, state, capture=pair)
        result.update(plan_id=state["plan_id"], files_id=state["files_id"])
        if result["status"] != "ok":
            return result
        runtime = None
        if args.preview:
            spec = runner.io.load(Path(state["task"]) / "mutation-plan.json")
            require(not spec.get("individual") or args.individual, "Mixed preview requires --individual")
            batch = runner.prepare(state, spec, args.fresh, files, journal=journal)
            runtime = batch["runtime"]
            result.update(runner.overview(batch))
        if args.individual:
            review = handoff.helper("test-review/scripts/review_scope.py")
            result["reuse"] = _save_lists(state, files, pair, runner.io,
                                          review.inputs_for(Path(state["task"])), runtime)
        return result


def scenario_suites(state, args, handoff, code_time):
    """Bind the coverage run to the same full suites used for scenario matching."""
    task = Path(state["task"])

    def evidence(name):
        path = task / name
        require(task in path.parents and ".." not in path.parts, "Expected evidence inside T")
        return str(local(path))

    reader = handoff.helper("unit-tests/scripts/spec_coverage.py")
    selected = argparse.Namespace(openspec=evidence(args.openspec), jest=[evidence(n) for n in args.jest],
                                  base_spec=[evidence(n) for n in args.base_spec],
                                  tasks=str(local(Path(state["directory"]) / "tasks.md")))
    messages, details = [], {}
    status = reader.compare(selected, emit=messages.append, details=details)
    if status:
        print(json.dumps(dict(status="limited" if status == 1 else "invalid", issues=messages), ensure_ascii=False))
        raise SystemExit(status)
    require(details["change"] == state["change"], "OpenSpec result belongs to a different change")
    root = details["root"]
    require(root is None or isinstance(root, dict) and root.get("path") == state["module"],
            "OpenSpec result belongs to a different module")
    suites = {}
    for level, path, data in zip(("integration", "unit"), selected.jest, details["runs"]):
        suites[level] = check_run(data, None, code_time, Path(path).stat().st_mtime_ns)
    return suites, details["count"], details["show_hash"] if root else None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--coverage-dir", help="Relative coverage directory inside T (default: coverage-proof)")
    parser.add_argument("--coverage-lists", type=Path, nargs="+", help="Actual --listTests files, INT UNIT [COMBINED]")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--configs-only", action="store_true", help="Check effective config JSON before running coverage")
    mode.add_argument("--measure-only", action="store_true", help="Measurements for partial, no approval or coverage receipt")
    parser.add_argument("--lists", nargs=2, type=Path, metavar=("INT", "UNIT"))
    parser.add_argument("--individual", action="store_true", help="Bind fresh lists in T before manual mutations")
    parser.add_argument("--preview", action="store_true", help="With --lists, also preview the prepared mutation plan")
    parser.add_argument("--fresh", action="store_true", help="Preview without reuse")
    parser.add_argument("--openspec", help="OpenSpec change JSON inside T")
    parser.add_argument("--jest", action="append", default=[], help="Jest JSON inside T, integration then unit")
    parser.add_argument("--base-spec", action="append", default=[], help="Base spec JSON inside T")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        root = Path.cwd().resolve()
        source = local(Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py")
        spec = importlib.util.spec_from_file_location("handoff", source)
        handoff = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(handoff)
        handoff._self = handoff
        inventory = {}
        combined = args.openspec is not None or args.jest or args.base_spec
        require(not args.coverage_lists or args.configs_only, "Use --coverage-lists with --configs-only")
        require(not args.configs_only or not combined, "Use --configs-only before collecting reports")
        require(not args.lists or not (args.configs_only or args.measure_only), "Coverage mode requires a coverage directory")
        require(not args.lists or (not combined and args.coverage_dir is None), "Use --lists before coverage")
        require(not combined or (args.openspec and len(args.jest) == 2),
                "Use --openspec and two --jest reports, integration then unit")
        require(not args.fresh or args.preview, "--fresh requires --preview")
        if args.individual or args.preview:
            require(args.lists, "Use --individual or --preview with --lists")
            result = list_preview(root, args, handoff)
        else:
            state = handoff.inspect(root, args.change, capture_files=inventory)
            require("plan_id" in state, "Select a complete change and run from its module directory")
            if args.lists:
                result = lists(root, inventory, args.lists, state)
            else:
                state["coverage_dir"] = args.coverage_dir if args.coverage_dir is not None else "coverage-proof"
                code_time = max(
                    ((root / name).lstat().st_mtime_ns for name in inventory
                     if not name.startswith("openspec/")), default=0)
                suites = None
                if combined:
                    suites, count, show_hash = scenario_suites(state, args, handoff, code_time)
                details = {}
                try:
                    result = evaluate(state, inventory, code_time, suites, details=details,
                                      configs_only=args.configs_only, measure_only=args.measure_only,
                                      coverage_lists=args.coverage_lists, require_run=True)
                    if args.measure_only:
                        result["maximum"] = "partial"
                        result["next"] = ("Bind both Jest JSON reports, INT and UNIT lists and this coverage "
                                          "folder with --deliver KEY --run-inputs INT UNIT INT_LIST UNIT_LIST RUN")
                    if args.configs_only and result.get("without_thresholds"):
                        result["next"] = "Use --measure-only after coverage for partial. Do not invent goals."
                except ValueError:
                    if details:
                        print(json.dumps(dict(status="unverified", details=details), ensure_ascii=False))
                    raise
                result["details"] = details
                if combined:
                    result["scenarios"] = dict(status="ok", count=count)
                # This same inspection already computed the current Apply draft.
                # --deliver independently checks the plan, route, evidence and key under lock.
                if (not args.configs_only and result["status"] == "ok" and "delivery" in state
                        and state["reports"]["begin"].get("verified_start")
                        and state["route"]["action"] in ("qa-apply", "collect-evidence", "inspect-verify")):
                    result.update(delivery=state["delivery"], plan_id=state["plan_id"], files_id=state["files_id"])
                    if combined and show_hash:
                        name = (Path(state["task"]) / args.openspec).relative_to(state["task"]).as_posix()
                        if handoff.show_path(state, name):
                            result["show_ref"] = handoff.show_token(state, name, show_hash)
        # Detailed membership is consumed in Verify, not printed back into the chat.
        if args.lists:
            result.pop("files")
        else:
            result["total_seconds"] = round(time.monotonic() - started, 6)
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0 if result["status"] in ("ok", "measured") else 1)
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError, RuntimeError) as error:
        print("Coverage not verified: " + str(error), file=sys.stderr)
        sys.exit(2)
