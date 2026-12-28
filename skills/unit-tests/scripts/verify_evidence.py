"""Verify saved OpenSpec and Jest results. Never run the project or write files."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re

import argparse
import sys

sys.dont_write_bytecode = True


class CoverageError(ValueError):
    def __init__(self, status, reason=None):
        self.status = status
        super().__init__("Coverage not confirmed (" + status + "). " +
                         (reason or "Check measured metrics against the reviewed goals"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


if "handoff" not in globals():  # Direct CLI or standalone import outside handoff.helper().
    source = Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py"
    if source.resolve() != source or not source.is_file():
        raise ValueError("Unexpected handoff path")
    spec = importlib.util.spec_from_file_location("handoff", source)
    handoff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handoff)
    handoff._self = handoff


def dependency(path):
    return handoff.helper(path.relative_to(HERE.parents[2]))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def local(p):
    require(p.resolve() == p and not p.is_symlink(), "Unexpected link: " + p.name)
    return p


def unique(items):
    require(len(items) == len(dict(items)), "Duplicate keys")
    return dict(items)


HERE = Path(__file__).resolve()
pc = handoff.pc
coverage = dependency(HERE.with_name("spec_coverage.py"))
gate = dependency(HERE.with_name("coverage_gate.py"))
LEVELS = ("integration", "unit")  # Same order as spec_coverage --tasks.
ERRORS = (OSError, KeyError, IndexError, AttributeError, TypeError, RuntimeError, OverflowError)


def line(value, minimum=1, maximum=400):
    require(isinstance(value, str) and minimum <= len(value.strip()) <= maximum and value.isprintable()
            and value == value.strip(), "Expected a bounded single line")
    return value


def scan(text, cap, main, excluded):
    """Only supported OpenSpec headings. Never parse examples inside code fences."""
    active = False
    heading = ""
    requirement = None
    fence = None
    found = []
    for row in text.removeprefix("\ufeff").splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", row):
                fence = None
            continue
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})", row)
        if opening:
            fence = opening[1]
            continue
        if row.startswith("## "):
            heading = row.strip()
            active = (row.strip() == "## Requirements" if main else
                      row.strip() in ("## ADDED Requirements", "## MODIFIED Requirements"))
            requirement = None
        elif not main and heading == "## REMOVED Requirements" and row.startswith("### Requirement: "):
            excluded.add((cap, coverage.norm(line(row[17:].strip()))))
        elif not main and heading == "## RENAMED Requirements" and "FROM:" in row:
            match = re.fullmatch(r"\s*[-*]?\s*(?:\*\*)?FROM:(?:\*\*)?\s*`?(?:### Requirement: )?([^`]+)`?\s*",row)
            require(match, "Unknown rename format")
            excluded.add((cap, coverage.norm(match[1])))
        elif active and row.startswith("### "):
            require(row.startswith("### Requirement: "), "Check OpenSpec requirement heading")
            requirement = line(row[17:].strip())
        elif active and row.startswith("#### "):
            require(requirement and row.startswith("#### Scenario: "), "Check OpenSpec scenario heading")
            case = list(map(coverage.norm, (cap, requirement, line(row[15:].strip()))))
            if not main or tuple(case[:2]) not in excluded:
                found.append(case)
    require(not fence, "Unclosed fence in spec")
    return found


def catalog(state, caps):
    root, folder = Path(state["module"]), Path(state["directory"])
    main = pc.skip_specs(folder)
    base = root / "openspec/specs"
    delta = folder / "specs"
    require(len(set(caps)) == len(caps), "Duplicate capability")
    rows, excluded = [], set()
    if main:
        require(not any(p.startswith("specs/") for p in pc.inventory(folder)["files"]),
                "skip_specs and delta files conflict")
        require(caps, "Select main specs explicitly with --base-spec")
    else:
        require(local(delta).is_dir(), "No specification folder")
        files = sorted(delta.rglob("spec.md"))
        require(files, "Missing delta")
        for path in files:
            cap = path.parent.relative_to(delta).as_posix()
            require(cap != "." and local(path).is_file(), "Expected a local spec.md")
            rows.extend(scan(path.read_text(encoding="utf-8"), line(cap), False, excluded))
        excluded.update((cap, req) for cap, req, _ in rows)
    for cap in caps:
        require(re.fullmatch(r"[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*)*", cap), "Bad capability")
        path = local(base / cap / "spec.md")
        require(path.is_file(), "Missing selected main specification")
        rows.extend(scan(path.read_text(encoding="utf-8"), cap, True, excluded))
    require(rows and len(rows) == len({tuple(map(coverage.norm, r)) for r in rows}),
            "No canonical scenarios or duplicate names. Check the source before planning")
    return rows


def _checked_path(task, name, hashes):
    require(isinstance(name, str) and name and "\\" not in name, "Expected relative JSON path")
    rel = Path(name)
    require(not rel.is_absolute() and rel.as_posix() == name and rel.suffix == ".json"
            and all(p != ".." and p not in pc.SKIP_DIRS and not pc.hidden_file(p) for p in rel.parts),
            "Expected an allowed JSON path under T")
    path = local(task / rel)
    require(name not in hashes and path.is_file() and 0 < path.stat().st_size <= 64 * 1024**2,
            "Missing, duplicate or oversized evidence file")
    return path


def _load(task, name, hashes, expected=dict):
    path = _checked_path(task, name, hashes)
    raw = path.read_bytes()
    hashes[name] = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    require(isinstance(data, expected), "Unexpected JSON root type")
    return data


def _check_root(data, root):
    if "root" in data:
        require(data["root"]["path"] == str(root), "OpenSpec reports another module")
    require(not any(item.get("severity", "").lower() == "error" for item in data.get("status", [])),
            "OpenSpec reported errors")


def _source(path, main):
    return pc.parse_source(path.read_text(encoding="utf-8-sig"), main)


def _compare(path, entries, main=False):
    records, renames = _source(path, main)
    expected = []
    for entry in entries:
        op = "MAIN" if main else entry["operation"]
        if op == "RENAMED":
            expected.extend((key.upper(), coverage.norm(entry["rename"][key])) for key in ("from", "to"))
            continue
        reqs = [entry] if main else coverage.delta_requirements(entry)
        if not main and "requirement" in entry and "requirements" in entry:
            require(reqs == [entry["requirement"]], "Conflicting OpenSpec requirement forms")
        for req in reqs:
            name = coverage.norm(req["name"])
            key = op, name
            require(key in records, "OpenSpec operation or requirement differs from source")
            body, scenarios = records.pop(key)
            if op == "REMOVED":
                continue
            text = [s for s in body if not re.match(r"^\*\*[^*]+\*\*:", s)] or body
            require(text and req["text"].strip() == "\n".join(text), "OpenSpec requirement text changed")
            for case in req["scenarios"]:
                title = coverage.norm(case["name"])
                require(title in scenarios and case["rawText"].strip()
                        and case["rawText"].strip() == "\n".join(scenarios.pop(title)).strip(),
                        "OpenSpec scenario text changed")
            require(not scenarios, "Missing scenario in OpenSpec result")
    require(not records and expected == renames, "Missing or changed OpenSpec operations")


def _contract(state, change, bases):
    root, folder = Path(state["module"]), Path(state["directory"])
    _check_root(change, root)
    require(change["id"] == state["change"] and isinstance(change["deltas"], list)
            and change.get("deltaCount", len(change["deltas"])) == len(change["deltas"]),
            "Wrong change or incomplete OpenSpec result")
    rows, removed, renamed = coverage.read_openspec(change)
    operations = {}
    for entry in change["deltas"]:
        operations.setdefault(entry["spec"], []).append(entry)
    delta = folder / "specs"
    for path in delta.rglob("spec.md"):
        cap = path.parent.relative_to(delta).as_posix()
        _compare(local(path), operations.pop(cap, []))
    require(not operations, "OpenSpec names an absent delta")
    caps = [base["id"] for base in bases]
    canonical = {tuple(row) for row in catalog(state, caps)}
    replaced = {(coverage.norm(row[0]), coverage.norm(row[1])) for row in rows + removed + renamed}
    for base in bases:
        _check_root(base, root)
        require(base.get("requirements") and "deltas" not in base, "Expected a main specification")
        path = local(root / "openspec/specs" / base["id"] / "spec.md")
        _compare(path, base["requirements"], main=True)
        other, _, _ = coverage.read_openspec(base)
        rows.extend(row for row in other if tuple(map(coverage.norm, row[:2])) not in replaced)
    keys = [tuple(map(coverage.norm, row)) for row in rows]
    require(len(keys) == len(canonical) and set(keys) == canonical, "Scenario catalog differs from source")
    active = {key[:2] for key in keys}
    require(all((coverage.norm(c), coverage.norm(to)) in active for c, _, to in renamed),
            "Renamed requirement needs scenarios under its new name")
    retired = {tuple(map(coverage.norm, row[:2])) for row in removed + renamed} - active
    return canonical, retired


def _jest(data, number, root, inventory, seen, modified):
    level = LEVELS[number]
    tests, broken, files = coverage.tests_from_jest(data, level, number)
    require(not broken and data["wasInterrupted"] is False, "Unsuccessful or interrupted " + level)
    for key in ("numTotalTests", "numPassedTests", "numTotalTestSuites", "numPassedTestSuites"):
        expected = len(files) if key.endswith("Suites") else len(tests)
        require(type(data[key]) is int and data[key] == expected, "Inconsistent Jest totals")
    for key in ("numFailedTestSuites", "numFailedTests", "numPendingTestSuites",
                "numPendingTests", "numRuntimeErrorTestSuites", "numTodoTests"):
        require(type(data.get(key, 0)) is int and data.get(key, 0) == 0, "Jest has incomplete tests")
    for suite in data["testResults"]:
        file = Path(suite["name"])
        require(file.is_absolute() and root in file.parents and ".." not in file.parts,
                "Expected an absolute Jest suite inside M")
        rel = file.relative_to(root).as_posix()
        require(rel in inventory and not rel.startswith("openspec/") and local(file).is_file(),
                "Expected a tracked suite under M")
        info = file.stat()
        ident = info.st_dev, info.st_ino
        require(ident not in seen and info.st_size > 0, "Overlapping or empty Jest suites")
        seen.add(ident)
        require(info.st_mtime_ns <= modified, "Jest report predates its test file")
        for case in suite["assertionResults"]:
            gate.check_assertion(case)
    return tests, len(files)


def _task_rows(tasks):
    """The line-based coverage helper must not count Markdown examples as work."""
    lines = tasks.read_text(encoding="utf-8").splitlines()
    fence, comment = None, False
    for line in lines:
        if fence or comment:
            require(not re.match(r"^\s*(?:#{1,6}\s+|[-*+]\s+\[[ xX]\]\s+)", line),
                    "Hidden task or heading in tasks.md")
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
            continue
        if not comment:
            opening = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if opening:
                fence = opening[1]
                continue
            line = re.sub(r"`+[^`]*`+", "", line)
        for marker in re.findall(r"<!--|-->", line):
            comment = marker == "<!--"
    require(not fence and not comment, "Unclosed Markdown block in tasks.md")
    return list(coverage.parse_task_rows(lines))


def _match(rows, keys, retired, tests, root):
    rows = list(rows)
    tests = coverage.map_variants(rows, keys, tests)
    active = {key[:2] for key in keys}
    mapped = {}
    for test in tests:
        ancestors = tuple(test["ancestors"])
        key = (*ancestors, test["title"])
        if key in keys:
            require(key not in mapped, "Duplicate scenario test")
            mapped[key] = test
        else:
            require(not any(c in ancestors and r in ancestors for c, r in active | retired),
                    "Unplanned or retired scenario test")
    require(set(mapped) == keys, "Missing scenario test")
    problems = list(coverage.task_problems_from_rows(rows, keys, mapped, root=root))
    require(not problems, "Wrong task, suite or level. " + " | ".join(problems))


def _verify(state, paths, inventory=None, *, bindings=None):
    task, root = local(Path(state["task"])), local(Path(state["module"]))
    folder = local(Path(state["directory"]))
    require(folder == root / pc.scope(state["change"]) and task != root and root not in task.parents
            and task not in root.parents, "Expected a separate task directory")
    require(isinstance(paths, dict) and set(paths) == {"openspec", "validation", *LEVELS, "base_spec", "lists", "coverage_dir"}
            and isinstance(paths["base_spec"], list) and isinstance(paths["lists"], list) and len(paths["lists"]) == 2,
            "Expected OpenSpec, validation, both suites, --lists INT UNIT and a coverage directory")
    paths = dict(paths, base_spec=list(paths["base_spec"]))
    hashes = {}
    if inventory is None:
        inventory = pc.inventory(root, contracts=False)["files"]
    tasks = folder / "tasks.md"
    # Apply can tick tasks after running Jest. Compare source mtimes, never checkbox dates,
    # to the test results. Validation, in contrast, must cover the completed change.
    prefix = pc.scope(state["change"])
    if "state_id" in state:
        plan_id = pc.plan_id(root, state["change"], inventory)
        files_id = handoff.fingerprint([str(root), {p: d for p, d in inventory.items()
                                                        if not p.startswith(prefix)}])
        state_id = handoff.fingerprint([plan_id, files_id, inventory[prefix + "tasks.md"]])
        require(state_id == state["state_id"], "Stale module handoff")
    code_time = spec_time = 0
    for path in inventory:
        if handoff.spec_input(path, prefix):
            spec_time = max(spec_time, (root / path).stat().st_mtime_ns)
        elif not path.startswith("openspec/"):
            # A transform, setup or fixture can use any extension. Keep inventory's
            # dependency/cache/secret exclusions and inspect links without following them.
            code_time = max(code_time, (root / path).lstat().st_mtime_ns)
    strict = _load(task, paths["validation"], hashes)
    require((task / paths["validation"]).stat().st_mtime_ns >= max(spec_time, tasks.stat().st_mtime_ns),
            "Validation predates the current plan")
    _check_root(strict, root)
    require(isinstance(strict["items"], list) and len(strict["items"]) == 1, "Validate only the active change")
    item = strict["items"][0]
    require(item["id"] == state["change"] and item["type"] == "change" and item["valid"] is True
            and not any(issue.get("level", "").upper() == "ERROR" for issue in item.get("issues", [])),
            "OpenSpec validation failed or refers to another change")
    if "summary" in strict:
        require(strict["summary"]["totals"] == dict(items=1, passed=1, failed=0), "Validation totals disagree")
    change = _load(task, paths["openspec"], hashes)
    require((task / paths["openspec"]).stat().st_mtime_ns >= spec_time, "OpenSpec result predates the plan")
    bases = [_load(task, name, hashes) for name in paths["base_spec"]]
    keys, retired = _contract(state, change, bases)
    for name, base in zip(paths["base_spec"], bases):
        source = root / "openspec/specs" / base["id"] / "spec.md"
        require((task / name).stat().st_mtime_ns >= source.stat().st_mtime_ns, "Stale base specification")
    result = state.get("reports", {}).get("verify", {}).get("result")
    counts = dict(scenarios=len(keys))
    rows = _task_rows(tasks)
    seen, tests, suite_names = set(), [], {}
    for number, level in enumerate(LEVELS):
        name = paths[level]
        if name is None:
            require(result == "discussion" and all(row[0] != number for row in rows),
                    "An absent level requires a limited discussion with no tasks for that level")
            batch, suites = [], 0
        else:
            data = _load(task, name, hashes)
            if Path(name).parts[0] == "suite-runs":
                require(re.fullmatch("suite-runs/[a-f0-9]{32}/" + level + r"\.json", name),
                        "Unexpected suite path")
                folder = Path(name).parent
                stamp = _load(task, (folder / "measurements.json").as_posix(), hashes)
                expected = {Path(name).name: hashes[name]}
                helper = Path(__file__).resolve().parents[2] / "qa-apply/scripts/circus27.py"
                adapter = dependency(helper)
                for suite in data["testResults"]:
                    prefix = name + "." + hashlib.sha256(suite["name"].encode()).hexdigest()
                    native, counts_path = prefix+".circus.json", prefix+".assertions.json"
                    adapter.merge(require, suite, _load(task, native, hashes), _load(task, counts_path, hashes, list))
                    for part in (native, counts_path):
                        expected[Path(part).name] = hashes[part]
                require(stamp == dict(version=1, level=level, artifacts=expected),
                        "Jest report and observations refer to different runs")
            modified = (task / name).stat().st_mtime_ns
            require(modified >= code_time, "Jest result predates module inputs")
            gate.check_report(data, code_time, modified)
            batch, suites = _jest(data, number, root, inventory, seen, modified)
            suite_names[level] = {
                suite["name"]: sorted(case["fullName"] for case in suite["assertionResults"])
                for suite in data["testResults"]
            }
        counts[level], counts[level + "_suites"] = len(batch), suites
        tests.extend(batch)
    suites = {Path(test["file"]).relative_to(root).as_posix() for test in tests}
    require(all(p in suites for p in inventory if not p.startswith("openspec/")
                and re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", p)), "Unaccounted test file in module")
    _match(rows, keys, retired, tests, root)
    if result == "final":
        # Hash the actual two lists in T, then reconcile ALL suite paths (including custom Jest patterns).
        sources = [_checked_path(task, name, hashes) for name in paths["lists"]]
        require(len(set(sources)) == 2, "Duplicate --listTests evidence")
        selection = gate.lists(root, inventory, sources, state, bindings=bindings, list_hashes=hashes)
        if "proof" in selection:
            name, value = selection["proof"]
            require(name not in hashes, "Overlapping --listTests evidence")
            hashes[name] = value
        require(selection["status"] == "ok" and all(
            set(selection["files"][level]) == set(suite_names[level]) for level in LEVELS),
            "Jest reports do not match --listTests by level. Check omitted, extra or overlapping suites.")
    metrics = gate.check(dict(state, coverage_dir=paths["coverage_dir"]), inventory,
                         suites=suite_names if result == "final" else None)
    if result == "final" and metrics["status"] != "ok":
        raise CoverageError(metrics["status"], metrics.get("reason"))
    require(not hashes.keys() & metrics["artifacts"].keys(), "Overlapping coverage and test evidence")
    hashes.update(metrics["artifacts"])
    require(inventory == pc.inventory(root, contracts=False)["files"]
            and all(pc.digest(local(task / p)) == h for p, h in hashes.items()),
            "Inputs changed while verifying evidence")
    return dict(version=1, owner=state["state_id"], module_hash=digest(inventory), artifacts=hashes,
                paths=paths, counts=counts, verdict=result, coverage=metrics)


def verify(state, paths, inventory=None, *, bindings=None):
    """Return local evidence only. This cannot authenticate CLI execution or test semantics."""
    try:
        return _verify(state, paths, inventory, bindings=bindings)
    except ERRORS as exc:
        raise ValueError("Unreadable or malformed Verify evidence") from exc


def _claim(state, paths, *, inventory=None):
    """Bind the final manual report to a current two-level review and all local artifacts."""
    require("tests" in state["current"] and state["reports"]["tests"]["result"] == "ok"
            and state["reports"]["apply"]["result"] == "done" and not state["questions"]["block_archive"],
            "An independently reviewed complete Apply is required")
    if inventory is None:
        inventory = pc.inventory(Path(state["module"]), contracts=False)["files"]
    require(state["reports"]["begin"].get("verified_start"), "Unverified or missing initial snapshot")
    ticks = list(pc.TICK.finditer(local(Path(state["directory"]) / "tasks.md").read_bytes()))
    require(ticks and all(t[2] != b" " for t in ticks), "Open or missing tasks")
    sources = {key: Path(state["reports"][key]["path"]) for key in ("plan", "begin", "apply", "tests")}
    reports = {key: pc.digest(local(path)) for key, path in sources.items()}
    review = dependency(HERE.parents[2] / "test-review/scripts/review_scope.py")
    task = local(Path(state["task"]))
    plan = review.receipt(sources["plan"])
    tests = review.receipt(sources["tests"])
    require(plan and plan.get("plan_valid") and plan.get("result") == "ok" and not plan.get("open"),
            "Review the current plan with a verified receipt")
    require(plan.get("coverage") == "defined", "Missing agreed coverage targets. Only discussion is available")
    require(tests and tests.get("result") == "ok" and tests.get("verified") and not tests.get("open")
            and tests.get("delivery") == reports["apply"]
            and tests.get("evidence_mode") in ("batch", "manual-review-required", "mixed"),
            "Review the current Apply with a verified receipt")
    for role in ("plan", "begin"):
        require(tests["fixed"].get("/T/" + sources[role].name) == reports[role],
                "Reviewed plan or start changed")
    inputs = review.inputs_for(task)
    require(review.reviewed_inputs(plan) == review.reviewed_inputs(tests) == inputs,
            "External review input changed")
    snapshot = task / ("before-" + sources["begin"].stem + ".json")
    body, sep, token = local(sources["begin"]).read_text(encoding="utf-8").rstrip("\n").rpartition("\nbegin-proof: ")
    require(sep and token == handoff.start_proof(sources["begin"], body, reports["plan"], snapshot),
            "Initial snapshot or approval changed")
    runner = dependency(HERE.parents[2] / "qa-apply/scripts/mutation_runner.py")
    require("mutations.md" in tests["journals"]
            and review.journals_for(task) == tests["journals"], "Review the changed or incomplete mutation journal")
    layout = dependency(HERE.parents[2] / "qa-explore/scripts/layout.py")
    problems = []
    folder = Path(state["directory"])
    layout.check(Path(state["module"]), folder, runner.io.file(folder / "design.md").read_text(encoding="utf-8"),
                 runner, problems, [], applied=True)
    require(not problems, " | ".join(problems))
    bindings = {}
    mutations = runner.verified_targets(state, strict=True, files=inventory, bindings=bindings)
    require(mutations == tests.get("mutations") and mutations["mode"] == tests["evidence_mode"],
            "Evidence no longer matches the independent review")
    package = handoff.helper("qa-explore/scripts/delivery.py").check(
        state, bindings["apply_body"], inventory, runner, complete=True, final=True)
    if package["status"] != "unknown":
        bindings["package"] = package
    review.check_submission(state, bindings, mutations, tests.get("runs"), runner, final=True)
    data = verify(dict(state, reports=dict(state["reports"], verify=dict(result="final"))), paths, inventory,
                  bindings=dict(bindings, io=runner.io, inputs=inputs))
    delivery = bindings["apply_body"]
    cached, checksum = handoff.show_reference(delivery)
    if cached == paths["openspec"]:
        require(data["artifacts"].get(cached) == checksum,
                "OpenSpec JSON changed after Apply. Supply fresh output at a new path in T.")
    declared = review.run_paths(delivery)
    require(all(paths.get(k) == v for k, v in declared.items()) and tests.get("runs")
            and all(data["artifacts"].get(p) == h for p, h in tests["runs"].items()),
            "Run evidence changed since independent review. Restore it or review the updated results.")
    require(all(pc.digest(local(path)) == reports[key] for key, path in sources.items())
            and review.journals_for(task) == tests["journals"] and review.inputs_for(task) == inputs
            and token == handoff.start_proof(sources["begin"], body, reports["plan"], snapshot),
            "Reports changed while verifying evidence")
    return dict(paths=paths, proof=digest([reports, data])), data["coverage"]["receipt"]


def claim(state, paths):
    return _claim(state, paths)[0]


def final_issue(state, body, *, inventory=None):
    lines = body.splitlines()
    claims = [line for line in lines if line.startswith("verify-evidence:")]
    require(len(claims) == 1 and claims[0].startswith("verify-evidence: "), "Missing or duplicate final evidence")
    token = json.loads(claims[0][17:], object_pairs_hook=unique)
    try:
        expected, receipt = _claim(state, token["paths"], inventory=inventory)
    except CoverageError as error:
        return dict(coverage=error.status)
    # Compare both lines against a single fresh measurement, never a saved receipt.
    receipts = [line for line in lines if line.startswith("coverage-receipt:")]
    if receipts != ["coverage-receipt: " + receipt]:
        return dict(coverage="stale-receipt")
    return {} if token == expected else dict(evidence="stale")


def current(state, body):
    return not final_issue(state, body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--with-coverage", action="store_true", help="Print both lines for a final Verify report")
    for kind in ("openspec", "validation", "unit", "integration"):
        parser.add_argument("--" + kind, required=True)
    parser.add_argument("--base-spec", action="append", default=[])
    parser.add_argument("--lists", nargs=2, required=True, metavar=("INT", "UNIT"))
    parser.add_argument("--coverage-dir", default="coverage-proof")
    args = vars(parser.parse_args())
    try:
        inventory = {}
        state = handoff.inspect(Path.cwd().resolve(), args.pop("change"), capture_files=inventory)
        with_coverage = args.pop("with_coverage")
        token, receipt = _claim(state, args, inventory=inventory)
        proof_line = "verify-evidence: " + json.dumps(token, ensure_ascii=False)
        print(("coverage-receipt: " + receipt + "\n" if with_coverage else "") + proof_line)
    except (ValueError, *ERRORS) as error:
        print("Verify not confirmed: " + str(error), file=sys.stderr)
        sys.exit(2)
