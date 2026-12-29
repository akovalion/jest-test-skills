"""Run one approved batch of local Jest mutations. Preview is read-only. Python 3.9+."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
SKILLS = HERE.parents[2]


if "handoff" not in globals():  # Direct CLI or standalone import outside handoff.helper().
    source = Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py"
    if source.resolve() != source or not source.is_file():
        raise ValueError("Unexpected handoff path")
    spec = importlib.util.spec_from_file_location("handoff", source)
    handoff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handoff)
    handoff._self = handoff


def module(path):
    return handoff.helper(path.relative_to(SKILLS))


io = module(HERE.with_name("mutation_io.py"))
legacy = module(HERE.with_name("circus27.py"))
checker = module(SKILLS / "unit-tests/scripts/mutation_check.py")
scenarios = module(SKILLS / "unit-tests/scripts/spec_coverage.py")
pc = handoff.pc
require = io.require
TASK = re.compile(r'^(\s*[-+*]\s+\[)([ xX])(\]\s+(\d+(?:\.\d+)*)[.)]?\s+)'
                  r'«([^»]+)» / «([^»]+)» - ' + chr(96) + r'([^' + chr(96) + r']+)' + chr(96))
TITLE = re.compile(r'##\s+(?:\d+[.)]?\s+)?(Модульные тесты|Интеграционные тесты|unit|integration):\s+(.+?)\s*$', re.I)
TEST = re.compile(r'\.(?:test|spec)\.[cm]?[jt]sx?$', re.I)
SOURCE = re.compile(r'\.[cm]?[jt]sx?$')
PHASES = ("before", "during", "after")
SAME_SUITE = "Identical normalized Jest flags for test:int and test:unit. Check suite separation"


def task_map(path, *, errors=None):
    capability, rows, ids = None, {}, set()
    for index, line in enumerate(io.file(path).read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            header = TITLE.fullmatch(line)
            capability = header[2].strip(chr(96)) if header else None
            if header:
                level = "unit" if header[1].casefold() in ("unit", "модульные тесты") else "int"
        label = re.match(r'^\s*[-+*]\s+\[[ xX]\]\s+(\d+(?:\.\d+)*)[.)]?\s+', line)
        if label:
            require(label[1] not in ids, "Ambiguous task number")
            ids.add(label[1])
        match = TASK.match(line)
        if match and capability:
            name = " ".join((capability, match[5], match[6]))
            rows[match[4]] = dict(file=match[7], level=level, name=name, index=index,
                                  ancestors=[capability, match[5]], title=match[6],
                                  column=match.start(2), done=match[2] != " ")
            tail = line[match.end():]
            try:
                require(tail.count("qa-defer:") + tail.count("qa-target:") <= 1, "Use only one target or deferral")
                contract = scenarios.target(tail)
                if contract:
                    rows[match[4]]["contract"] = contract
                elif "qa-defer:" in tail:
                    reason = tail.partition("qa-defer:")[2].strip()
                    require(match[2] == " " and len(reason) >= 8, "Keep deferred tasks open with a reason")
                    rows[match[4]]["deferred"] = reason
            except ValueError as exc:
                if errors is None:
                    raise ValueError(f"{match[4]} - {exc}") from exc
                errors.append(f"{match[4]} - {exc}")
                rows[match[4]]["invalid"] = True
    return rows


def targets(rows):
    """Expand for evidence only. A task stays atomic and has exactly one checkbox."""
    expanded, names = {}, set()
    plain = {(*row["ancestors"], row["title"]) for row in rows.values()}
    for label, row in rows.items():
        variants = row.get("contract", {}).get("variants", [])
        if not variants:
            expanded[label] = row
        for index, title in enumerate(variants, 1):
            ident = (*row["ancestors"], title)
            require(ident not in plain and ident not in names, "Ambiguous variant: " + title)
            names.add(ident)
            expanded[f"{label}@{index}"] = dict(row, parent=label, title=title, name=" ".join(ident))
    selectors = set()
    for entry in expanded.values():
        key = entry["file"], entry["name"].casefold()
        require(key not in selectors, "Ambiguous Jest name under case-insensitive filtering")
        selectors.add(key)
    return expanded


def require_family(rows, labels):
    parents = {rows[label]["parent"] for label in labels if rows[label].get("parent")}
    missing = [k for k, row in rows.items() if row.get("parent") in parents and k not in labels]
    require(not missing, "Missing mutation variants: " + ", ".join(missing))


def approved(row, name, before=None, after=None, effect=None):
    require(not row.get("deferred"), "Update deferred targets before execution")
    spec = row.get("contract")
    if spec:
        require(spec["source"] == name, "Mutation source differs from the approved task")
        if before is not None:
            require((before, after, effect) == (spec["before"], spec["after"], spec["effect"]),
                    "Mutation differs from approved property: " + spec["property"])
    return spec


def path_in_module(root, name):
    path = io.child(root, name)
    require(not any(p.casefold() in pc.SKIP_DIRS or p.casefold() == "openspec" or pc.hidden_file(p)
                    for p in Path(name).parts), "Outside supported module inputs")
    return path


def jest_inputs(root, package=None):
    """Reserve declared runner inputs from both levels without executing JS configuration."""
    paths, manifests = set(), set()
    options = {"setupFiles", "setupFilesAfterEnv", "globalSetup", "globalTeardown", "testEnvironment",
               "runner", "testRunner", "testResultsProcessor", "resolver", "snapshotResolver",
               "snapshotSerializers", "reporters", "watchPlugins", "dependencyExtractor", "filter"}

    def reserve(value, base):
        if isinstance(value, str) and value:
            path = (base / value.replace("<rootDir>", str(base))).resolve()
            paths.add(path)
            return path

    def settings(config, directory):
        if not isinstance(config, dict):
            return
        base = (directory / (config.get("rootDir") or ".")).resolve()
        for key in options & config.keys():
            value = config[key]
            for entry in value if isinstance(value, list) else [value]:
                reserve(entry[0] if isinstance(entry, list) and entry else entry, base)
        for transform in (config.get("transform") or {}).values():
            reserve(transform[0] if isinstance(transform, list) and transform else transform, base)
        for mapping in (config.get("moduleNameMapper") or {}).values():
            for entry in mapping if isinstance(mapping, list) else [mapping]:
                reserve(entry, base)
        for project in config.get("projects") or []:
            if isinstance(project, dict):
                settings(project, base)
            elif isinstance(project, str):
                external(project, base)

    def external(value, base):
        if isinstance(value, str) and value.lstrip().startswith("{"):
            settings(json.loads(value, object_pairs_hook=io.unique), base)
            return
        path = reserve(value, base)
        if (path and root in path.parents and path.suffix == ".json" and path not in manifests
                and not set(path.relative_to(root).parts).intersection(pc.SKIP_DIRS) and path.is_file()):
            manifests.add(path)
            settings(io.load(path), path.parent)

    if package is None:
        manifest = io.local(root / "package.json")
        package = io.load(manifest) if manifest.exists() else {}
    settings(package.get("jest"), root)
    external("jest.config.json", root)
    for key, command in (package.get("scripts") or {}).items():
        if not isinstance(command, str) or (key != "test" and not key.startswith("test:")):
            continue
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        for i, word in enumerate(words):
            flag, sep, value = word.partition("=")
            value = value if sep else words[i+1] if i+1 < len(words) else None
            if flag in ("-c", "--config"):
                external(value, root)
            elif flag.removeprefix("--") in options:
                reserve(value, root)
    return paths


def implementation(root, name, protected, *, hook=False, package=None):
    path = path_in_module(root, name)
    # Match config as a path/name component (jest.config, appConfig), not a verb like configure.
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", path.stem)
    tokens = set(re.split(r"[^a-z0-9]+", words.casefold()))
    forbidden = {"config", "configs", "configuration", "jest", "setup", "teardown", "mocks", "mock"}
    manifest = io.local(root / "package.json")
    declared = (package if package is not None else io.load(manifest) if manifest.is_file() else {}).get("install")
    if not hook and isinstance(declared, list):
        require(not any(isinstance(k, str) and k and path in ((root / k).resolve(), (root / "install" / k).resolve())
                        for k in declared), "Declared product hooks require isolated mode")
    if hook:
        require(isinstance(declared, list) and Path(name).parent == Path("install")
                and name.endswith((".js", ".cjs")) and
                (name in declared or path.name in declared or "./" + name in declared),
                "Require a declared module.install hook under install/")
        forbidden.remove("setup")
    require(SOURCE.search(path.name) and not TEST.search(path.name) and path not in protected
            and not path.stem.casefold().endswith(("config", "configuration"))
            and not tokens.intersection(forbidden)
            and not any(part.casefold() in forbidden | {"__tests__", "__mocks__", "__fixtures__"}
                        for part in Path(name).parts[:-1]), "Expected an implementation source: " + name)
    return path


def jest_flags(root, level, package):
    scripts = package.get("scripts") if isinstance(package, dict) else None
    script = "test:" + level
    require(isinstance(scripts, dict) and isinstance(scripts.get(script), str)
            and scripts[script].strip(), "Missing npm script " + script)
    require(not any(scripts.get(hook + script) for hook in ("pre", "post")),
            "npm hooks require the individual procedure")
    args = shlex.split(scripts[script])
    require(args and args.pop(0) == "jest", "Non-standard wrapper. Use the individual procedure")
    flags = []
    while args:
        word = args.pop(0)
        if word in ("--runInBand", "--ci", "-i", "--coverage=false"):
            continue
        if word in ("--config", "-c") and args:
            value = args.pop(0)
        elif word.startswith("--config="):
            value = word.split("=", 1)[1]
        else:
            raise ValueError("Non-standard Jest arguments. Use the individual procedure")
        require(not flags, "Multiple configs")
        config = path_in_module(root, Path(value).as_posix())
        flags = ["--config", str(config)]
    return flags + ["--ci", "--runInBand", "--coverage=false", "--testLocationInResults"]


def hook_settings(root, package):
    """Check both entry points as data before allowing Jest to evaluate either config."""
    allowed = {"rootDir", "roots", "testMatch", "testRegex", "testPathIgnorePatterns",
               "coveragePathIgnorePatterns", "collectCoverage", "collectCoverageFrom", "coverageProvider",
               "coverageReporters", "coverageThreshold", "coverageDirectory", "moduleFileExtensions",
               "clearMocks", "restoreMocks", "resetMocks", "resetModules", "verbose", "testEnvironment",
               "testTimeout", "cache", "maxWorkers", "bail", "displayName", "transform"}
    for level in ("unit", "int"):
        flags = jest_flags(root, level, package)
        if "--config" in flags:
            paths = [Path(flags[1])]
        else:
            paths = list(root.glob("jest.config.*"))
            require(len(paths) + int("jest" in package) <= 1, "Ambiguous Jest config for product hook")
        settings = package.get("jest", {})
        if paths:
            config = io.file(paths[0])
            require(config.suffix in (".js", ".cjs", ".json"), "Unsupported hook config. Use qa-defer")
            raw = config.read_text(encoding="utf-8").strip()
            if config.suffix != ".json":
                # Only a single literal object. Do not execute code to discover imports.
                match = re.fullmatch(r"module\.exports\s*=\s*(\{.*\})\s*;?", raw, flags=re.S)
                require(match, "Product hooks require a declarative Jest config without imports")
                def literal(token):
                    word = token[0]
                    if word.startswith("'"):
                        return json.dumps(word[1:-1])
                    if word.startswith('"'):
                        return word
                    return json.dumps(word)
                raw = re.sub(r""""(?:[^"\\\r\n]|\\.)*"|'[^'\\\r\n]*'|[a-zA-Z_]\w*(?=\s*:)""",
                             literal, match[1])
            settings = json.loads(raw, object_pairs_hook=io.unique)
        require(isinstance(settings, dict) and set(settings) <= allowed and
                settings.get("testEnvironment", "node") in ("node", "jest-environment-node") and
                settings.get("transform", {}) == {} and
                all(x in ("json", "json-summary", "text", "text-summary", "html", "lcov", "lcovonly", "clover")
                    for x in settings.get("coverageReporters", [])),
                "Use qa-defer for custom Jest code or setup in a product hook project")


def local_version(root):
    try:
        package = io.load(io.child(root, "node_modules/jest/package.json"))
    except (OSError, ValueError, RuntimeError) as error:
        raise ValueError("Missing, linked or invalid module-local Jest. Shared Jest is unsupported") from error
    version = package.get("version") if isinstance(package, dict) else None
    require(isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?", version)
            and package.get("name", "jest") == "jest", "Invalid local Jest package or version")
    return version


def automatic_adapter(root, version):
    if version == "27.5.1":
        try:
            io.child(root, "node_modules/jest-circus/runner.js")
            for name in ("assertions27.cjs", "circus27.cjs"):
                io.file(HERE.with_name(name))
        except (OSError, ValueError, RuntimeError) as error:
            raise ValueError("Missing or linked local jest-circus runner or Jest 27 helpers") from error
        return "circus27"
    require(re.fullmatch(r"30\.\d+\.\d+", version),
            "Unsupported Jest version for automatic selection. Verify native evidence individually")
    return "native"


def probe(root):
    """Only inspect local files. Never invoke Node, evaluate config or search ancestor packages."""
    version, adapter, common = None, None, []
    try:
        version = local_version(root)
        adapter = automatic_adapter(root, version)
        io.executable(root)
    except (OSError, RuntimeError):
        common.append("Missing or inaccessible local Jest binary or Node")
    except ValueError as error:
        common.append(str(error))
    candidates, reasons, suites, plans = {}, {}, [], {}
    try:
        package = io.load(root / "package.json")
    except (OSError, ValueError, RuntimeError):
        package = {}
        common.append("Unreadable package.json")
    for level in ("int", "unit"):
        issues = common.copy()
        try:
            plans[level] = jest_flags(root, level, package)
        except (OSError, RuntimeError, json.JSONDecodeError):
            issues.append("Unreadable package.json or missing local Jest config")
        except ValueError as error:
            issues.append(str(error))
        reasons[level] = issues
    if len(plans) == 2 and plans["int"] == plans["unit"]:
        for issues in reasons.values():
            issues.append(SAME_SUITE)
    for level, issues in reasons.items():
        candidates[level] = "individual" if issues else (
            "circus27" if adapter == "circus27" else "native-check-required")
        if candidates[level] == "circus27":
            suites.append("integration" if level == "int" else level)
    return dict(version=version, candidates=candidates, reasons=reasons, executed=False,
                suite_evidence="both" if len(suites) == 2 else suites[0] if suites else None)


def record_probe(root, change):
    with io.locked(root):
        return save_probe(root, check_route(root, change))


def save_probe(root, state):
    """Only under the writer lock, following a checked begin or check_route."""
    task = Path(state["task"])
    folder = io.local(task / "mutation-probes")
    folder.mkdir(exist_ok=True, mode=0o700)
    path = folder / (uuid.uuid4().hex + ".json")
    result = dict(probe(root), plan_id=state["plan_id"], state_id=state["state_id"], files_id=state.get("files_id"),
                  begin=Path(state["reports"]["begin"]["path"]).name,
                  record=path.relative_to(task).as_posix())
    io.put(path, result)
    return result


def contract_id(label, row):
    return io.key([label, row["file"], row["level"], row["ancestors"], row["title"], row["contract"]])


def template(state):
    """Emit an unexecutable draft. Never invent or auto-approve line numbers and matchers."""
    rows = targets(task_map(Path(state["directory"]) / "tasks.md"))
    groups, excluded = [], []
    for label, row in rows.items():
        spec = row.get("contract")
        if not spec:
            excluded.append(label)
            continue
        reuse = "never" if row["level"] == "int" or spec.get("hook") else "exact"
        groups.append(dict(source=spec["source"], before=spec["before"], after=spec["after"], reuse=reuse,
                           targets=[dict(task=label, contract=contract_id(label, row),
                                         line=None, matcher=None, then=spec["effect"])]))
    return dict(status="draft", excluded=excluded,
                author_check=["Сопоставьте каждый THEN с наблюдаемым эффектом и точным утверждением.",
                              "Проверьте аргументы, число вызовов и отсутствие запрещённых действий.",
                              "Для повтора используйте различимые данные. Для стыка назовите две реальные части.",
                              "Укажите первое утверждение, которое нарушит выбранная поломка."],
                matcher_guide=dict(batch=checker.DIRECT, exact_diagnostic=sorted(checker.DETAILS),
                                   inspect=[".not", "toThrow", "toThrowError"], other="individual"),
                draft=dict(plan_id=state["plan_id"], adapter="auto", groups=groups))


def group_key(job):
    return tuple(job[k] for k in ("source", "before", "after", "file", "level", "reuse"))


def groups(root, spec, tasks, *, inputs=None, package=None, test_bytes=None):
    adapter = spec.get("adapter", "native")
    combine = spec.get("combine", False)
    require(type(combine) is bool and adapter in ("native", "circus27", "auto")
            and set(spec) - {"adapter", "combine", "individual", "editorial_from"} == {"plan_id", "groups"}
            and isinstance(spec["groups"], list)
            and spec["groups"], "Expected plan_id and nonempty groups")
    if adapter == "auto":
        adapter = automatic_adapter(root, local_version(root))
    elif adapter == "circus27":
        require(local_version(root) == "27.5.1",
                "The circus27 adapter requires Jest 27.5.1")
    manual = spec.get("individual", [])
    require(isinstance(manual, list) and all(isinstance(t, str) and t in tasks for t in manual)
            and len(set(manual)) == len(manual), "Expected distinct task numbers for individual checks")
    seen, jobs, flags_by_level, test_lines = set(manual), [], {}, {}
    incompatible = []
    selectors = {}
    for entry in tasks.values():
        selector = entry["file"], entry["name"].casefold()
        selectors[selector] = selectors.get(selector, 0) + 1
    if package is None:
        package = io.load(root / "package.json")
    protected = (jest_inputs(root, package) if inputs is None else inputs) | {root / t["file"] for t in tasks.values()}
    sources = {}
    for group in spec["groups"]:
        require(isinstance(group, dict) and set(group) == {"source", "before", "after", "reuse", "targets"}
                and group["reuse"] in ("never", "exact", "isolated-unit"), "Bad mutation group")
        name = group["source"]
        require(isinstance(group["targets"], list) and group["targets"], "Missing targets")
        require(all(isinstance(t, dict) and isinstance(t.get("task"), str) for t in group["targets"]),
                "Missing task in mutation target")
        hook = all(tasks.get(t["task"], {}).get("contract", {}).get("hook") for t in group["targets"])
        if (name, hook) not in sources:
            path = implementation(root, name, protected, hook=hook, package=package)
            sources[name, hook] = (path, path.read_bytes())
        source, original = sources[name, hook]
        before, after = group["before"], group["after"]
        require(isinstance(before, str) and isinstance(after, str) and before.strip()
                and before != after and "\n" not in before + after and "\r" not in before + after
                and "\x00" not in before + after and original.count(before.encode()) == 1,
                "Require a unique single-line source change")
        targets, pair = [], None
        require(isinstance(group["targets"], list) and group["targets"], "Missing targets")
        for t in group["targets"]:
            require(isinstance(t, dict) and t.get("task") in tasks and t["task"] not in seen,
                    "Unknown or duplicate task")
            fields = {"task", "matcher", "line", "then"}
            if "contract" in tasks[t["task"]]:
                fields.add("contract")
                require(t.get("contract") == contract_id(t["task"], tasks[t["task"]]),
                        "Stale target. Rebuild --template before running Jest")
            require(set(t) == fields, "Unexpected target fields")
            seen.add(t["task"])
            row = tasks[t["task"]]
            contract = approved(row, name, before, after, t.get("then"))
            require(bool((contract or {}).get("hook")) == hook, "Separate hook and in-place mutations")
            require(selectors[row["file"], row["name"].casefold()] == 1,
                    "Duplicate test names under case-insensitive filtering")
            current = (row["file"], row["level"])
            require(pair in (None, current), "Separate test files and levels into different groups")
            pair = current
            test = path_in_module(root, row["file"])
            if test not in test_lines:
                raw = test.read_bytes()
                test_lines[test] = raw.decode("utf-8").splitlines()
                if test_bytes is not None:
                    test_bytes[row["file"]] = raw
            lines = test_lines[test]
            require(TEST.search(test.name) and type(t["line"]) is int and 0 < t["line"] <= len(lines)
                    and re.fullmatch(r"[a-zA-Z]\w*", t["matcher"])
                    and isinstance(t["then"], str) and len(t["then"].strip()) >= 8,
                    "Expected test path, assertion line, matcher and THEN")
            line = checker.assertion_context(lines, t["line"])
            mode, reason = checker.matcher_route(t["matcher"], line)
            if mode not in ("batch", "batch-detail"):
                action = "inspect" if hook else mode
                incompatible.append(f'{t["task"]} {row["file"]}:{t["line"]} {action} - {reason}')
            require(not source.samefile(test), "Cannot mutate the test itself")
            targets.append(dict(t, name=row["name"], ancestors=row["ancestors"], title=row["title"]))
        require(len(set(t["name"].casefold() for t in targets)) == len(targets), "Duplicate test names")
        require(pair[1] == "unit" or group["reuse"] == "never", "Always rerun integration mutations")
        if pair[1] not in flags_by_level:
            flags_by_level[pair[1]] = jest_flags(root, pair[1], package)
        flags = flags_by_level[pair[1]]
        require(not source.name.casefold().startswith("jest.") and
                ("--config" not in flags or not source.samefile(flags[1])), "Cannot mutate a Jest config")
        job = dict(group, file=pair[0], level=pair[1], targets=targets, flags=flags, adapter=adapter)
        if hook:
            require(group["reuse"] == "never" and len(targets) == 1, "Use a fresh single hook per group")
            job["hook"] = True
        jobs.append(job)
    require(not incompatible, "Jest не запускался. Сверь способ проверки до запуска. " + " | ".join(incompatible))
    require_family(tasks, seen - set(manual))
    if any(row.get("contract", {}).get("hook") for row in tasks.values()):
        hook_settings(root, package)
    if combine:
        require(not any(j.get("hook") for j in jobs), "Do not merge isolated hooks")
        # Only combine explicitly approved independent tests of the exact same edit.
        # One file, level, assertion per target and identical reuse policy per launch.
        merged = {}
        for job in jobs:
            key = group_key(job)
            batch = merged.setdefault(key, dict(job, targets=[]))
            batch["targets"].extend(job["targets"])
        for job in merged.values():
            names = [target["name"].casefold() for target in job["targets"]]
            require(len(set(names)) == len(names), "Duplicate merged test names")
        jobs = list(merged.values())
    return jobs


def approvals(state):
    return [pc.digest(io.file(Path(state["reports"][k]["path"]))) for k in ("plan", "begin")]


def transfer_key(state, inventory, spec, runtime):
    """Compare code, configs, full specification sources, task identities and all mutation details."""
    prefix = pc.scope(state["change"])
    folder = Path(state["directory"])
    # Allow spelling and trailing punctuation in task explanations. The spec, all
    # headings, service tasks, pairings with old tests and test paths stay pinned.
    tasks = []
    for line in io.file(folder / "tasks.md").read_text(encoding="utf-8").splitlines():
        line = re.sub(r"^(\s*[-+*]\s+\[)[xX]\]", r"\1 ]", line)
        tasks.append(pc.normalize_explanation(line.strip()).rstrip("."))
    # Only an explicitly nominated, accepted unit result can be transferred.
    # Keep design content, except whitespace, punctuation and declared editorial notes.
    design = io.file(folder / "design.md").read_text(encoding="utf-8")
    critical = [s for s in design.splitlines() if re.search(r"coverage-policy:|base-spec:|OLD-|OQ-|\b(?:SHALL|MUST)\b", s)]
    design = re.sub(r"(?ms)^## (?:Editorial notes?|Редакторские пометки)[ \t]*\n.*?(?=^##? |\Z)", "", design)
    design = [s.strip().rstrip(".") for s in design.splitlines() if s.strip()]
    fixed = {p:v for p,v in inventory.items() if p != prefix+"design.md"}
    return io.key([state["module"], state["change"], runtime, fixed, design, critical, tasks,
                   state["reports"]["plan"].get("review_inputs"), spec["groups"], spec.get("combine", False),
                   spec.get("individual", []), spec.get("adapter", "native")])


def editorial_inputs(state, task, run_id, signature, jobs):
    run = io.folder(task, "mutation-runs", run_id)
    old = io.load(run / "result.json")
    notes = io.load(run / "assessment.json")
    log = io.file(task / "mutations.md").read_text(encoding="utf-8").splitlines()
    require(state["reports"]["begin"].get("verified_start") and old.get("transfer") == signature
            and old["contract"] != state["plan_id"] and old["id"] == run_id
            and old == io.latest_result(task, old["begin"], journal_lines=log) and len(old["evidence"]) == len(jobs)
            and "QM-ACCEPT | " + run_id + " | " + io.key([old, notes]) in log,
            "Editorial reuse not eligible. Remove editorial_from and preview the current plan")
    for job, item in zip(jobs, old["evidence"]):
        if job["level"] == "unit" and job["reuse"] != "never":
            job["editorial"] = item
            job["proof_plan"] = old["contract"]
            job["proof_begin"] = old["begin"]


_CASE = re.compile(r"""[ \t]*(?:it|test)\s*\(\s*(['"])([^'"\\\r\n]+)\1\s*,\s*(?:async\s+)?\(\s*\)\s*=>""")
_SUITE = re.compile(r"""[ \t]*describe\s*\(\s*(['"])[^'"\\\r\n]+\1\s*,\s*\(\s*\)\s*=>\s*""")


def unit_parts(raw):
    """Only recognize plain, static Jest registrations. Unknown JS stays file-bound."""
    lines = raw.decode("utf-8").splitlines(keepends=True)
    if any(c in raw for c in (b"\x60", b"/*", b"//", b"\\", b"\xe2\x80\xa8", b"\xe2\x80\xa9")):
        return None
    structure, cases = [], {}
    i = 0
    while i < len(lines):
        start, line = i, lines[i]
        i += 1
        match = _CASE.match(line)
        if not match:
            rest = _SUITE.sub("", line)
            if (not line.strip() or re.fullmatch(r"[{});\s]+", rest)
                    or (not re.search(r"\b(?:it|test|describe|jest)\b", line.split("=", 1)[0])
                        and re.fullmatch(r"""\s*const\s+\w+\s*=\s*require\(['"][\w./-]+['"]\);?\s*""", line))
                    or (not re.search(r"\b(?:it|test|describe|jest)\b", line.split(" from ", 1)[0])
                        and re.fullmatch(r"""\s*import [\w{}, ]+ from ['"][\w./-]+['"];?\s*""", line))):
                structure.append(line)
                continue
            return None
        title = match[2].casefold()
        if title in cases:
            return None
        # A skipped sibling must be a complete arrow callback. Never mask a registration,
        # a hook, a hoisted mock, nested code, dynamic evaluation or a second call argument.
        body = line[match.end():]
        if body.strip() == "{":
            while i < len(lines) and not re.fullmatch(r"\s*}\s*\)\s*;?\s*", lines[i]):
                i += 1
            if i == len(lines):
                return None
            i += 1
            body += "".join(lines[start+1:i])
        body = body.rstrip().removesuffix(";").rstrip()
        if not body.endswith(")"):
            return None
        body = body[:-1].strip()
        simple = re.sub(r"'[^'\r\n]*'|\"[^\"\r\n]*\"", "S", body)
        if (not re.fullmatch(r"[\w\s.,;:(){}\[\]+*=!<>?-]+", simple)
                or re.search(r"[+=*<>?:!-]\s*[])}]", simple)
                or not simple.startswith(("{", "expect("))
                or re.search(r"\b(?:jest|describe|it|test|import|require|eval|function|mock|globalThis)\b|=>", simple)):
            return None
        stack = []
        for char in simple:
            if char in "([{":
                stack.append(char)
            elif char in ")]}":
                if not stack or stack.pop() != {")":"(", "]":"[", "}":"{"}[char]:
                    return None
            elif not stack and char in ",;":
                return None
        if stack:
            return None
        structure.append([match[0], start, i])
        cases[title] = (start + 1, i, io.sha("".join(lines[start:i]).encode()))
    return io.key(structure), cases


def unit_footprint(job, parts, whole):
    if parts:
        structure, cases = parts
        wanted = {t["title"].casefold() for t in job["targets"]}
        if (len(wanted) == len(job["targets"]) and wanted < cases.keys()
                and all(cases[t["title"].casefold()][0] <= t["line"] <= cases[t["title"].casefold()][1]
                        for t in job["targets"])):
            return io.key([structure, {key: cases[key] for key in wanted}])
    return whole


def target_issues(spec, tasks):
    """Report all stale structured targets together before inspecting a Jest installation."""
    require(isinstance(spec, dict) and isinstance(spec.get("groups"), list), "Expected a list of mutation groups")
    issues, seen = [], set()
    for group in spec["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("targets"), list):
            issues.append("invalid group or targets")
            continue
        for item in group["targets"]:
            label = item.get("task") if isinstance(item, dict) else None
            if not isinstance(label, str) or label not in tasks or label in seen:
                issues.append(str(label) + " - unknown or repeated task")
                continue
            seen.add(label)
            row = tasks[label]
            if row.get("deferred"):
                issues.append(label + " - deferred")
            elif "contract" in row:
                fields = [k for k in ("source", "before", "after") if group.get(k) != row["contract"][k]]
                if item.get("then") != row["contract"]["effect"]:
                    fields.append("effect")
                if item.get("contract") != contract_id(label, row):
                    fields.append("contract")
                if fields:
                    issues.append(label + " - " + ", ".join(fields))
            elif "contract" in item:
                issues.append(label + " - target removed")
    return issues


def context(state, spec, files=None, *, measured=None, preview=False):
    root, task = Path(state["module"]), Path(state["task"])
    require("begin" in state["current"], "Needs the current approved plan")
    tasks = targets(task_map(Path(state["directory"]) / "tasks.md"))
    issues = target_issues(spec, tasks)
    if spec.get("plan_id") != state["plan_id"]:
        issues.insert(0, "Needs the current approved plan. Rebuild targets for plan_id " + state["plan_id"])
    require(not issues, "Stale target. Rebuild --template before Jest. Do not copy the ID into obsolete edits. " +
            " | ".join(issues))
    package = io.load(root / "package.json")
    inputs = jest_inputs(root, package)
    test_bytes = {}
    jobs = groups(root, spec, tasks, inputs=inputs, package=package, test_bytes=test_bytes)
    warnings, indices = [], {}
    for job in jobs if preview else ():
        name = job["file"]
        if name not in indices:
            indices[name] = checker.assertion_index(test_bytes[name])
        for target in job["targets"]:
            warning = checker.coordinate_warning(indices[name], target["task"], name,
                                                 target["line"], target["matcher"])
            if warning:
                warnings.append(warning)
    command = io.executable(root)
    # Only use the inventory captured by the same handoff inspection, never across a Jest launch.
    inventory = dict(files) if files is not None else pc.inventory(root)["files"]
    inventory.pop("openspec/changes/" + state["change"] + "/tasks.md")
    require(not any(v.startswith("link:") for v in inventory.values()), "Review linked inputs individually")
    parts, timings = {}, {}
    sampled = time.monotonic()
    runtime = measured if measured is not None else io.runtime(root, parts, timings)
    runtime_seconds = time.monotonic() - sampled
    reviewed = approvals(state)
    base = io.key([state["module"], str(task), state["plan_id"], runtime, reviewed])
    full = io.key(inventory)
    isolated = io.key({p: d for p, d in inventory.items() if not TEST.search(p) or root / p in inputs})
    units = {}
    for job in jobs:
        require(job["source"] in inventory and job["file"] in inventory, "Non-canonical source or test path")
        footprint = full
        if job["reuse"] == "isolated-unit":
            name = job["file"]
            if name not in units:
                raw = test_bytes[name]
                require(io.sha(raw) == inventory[name], "Test changed during preview")
                units[name] = unit_parts(raw)
            scoped = unit_footprint(job, units[name], inventory[name])
            footprint = [isolated, scoped]
            if scoped != inventory[name] and root / name not in inputs:
                job["case_scope"] = scoped
        job["key"] = io.key([base, footprint, job])
        if job.get("case_scope"):
            # Guards a race within this preview. Across previews only the scope enters the key.
            job["test_hash"] = inventory[job["file"]]
    transfer = transfer_key(state, inventory, spec, runtime)
    if "editorial_from" in spec:
        editorial_inputs(state, task, spec["editorial_from"], transfer, jobs)
    return dict(jobs=jobs, original_groups=len(spec["groups"]), command=command, runtime=runtime,
                coordinate_warnings=warnings,
                runtime_parts=parts, runtime_seconds=runtime_seconds, timings=timings,
                token=io.key([base, inventory, spec]), tasks=tasks, approvals=reviewed, transfer=transfer)


def unfinished(task, journal=None):
    # Mutations are strictly serial. An orphan closing line also needs inspection.
    active = None
    if journal is None:
        journal = io.read_journal(task)
    for line in journal:
        status = re.match(r"^\s*(?:[-*]\s*)?\|?\s*(АКТИВНА|СНЯТА)\b", line)
        if status:
            cells = [part.strip() for part in line[status.end():].strip(" |").split("|")]
            identity = tuple(cells[:2])
            if len(identity) != 2 or not all(identity):
                return True
            if status[1] == "АКТИВНА":
                if active is not None:
                    return True
                active = identity
            elif active != identity:
                return True
            else:
                active = None
    return active is not None


def partial_evidence(state):
    reports = state["reports"]
    return ({"apply", "tests"}.issubset(state["current"])
            and reports["apply"]["result"] == "partial" and state["route"]["action"] == "collect-evidence"
            and reports["tests"]["result"] in ("ok", "changes", "limited")
            and ("verify" not in state["current"] or reports["verify"]["result"] == "discussion"))


def check_route(root, change, *, capture_files=None, capture_log=None):
    state = handoff.inspect(root, change, capture_files=capture_files)
    questions = state.get("questions", {})
    require(not questions.get("pending") and not questions.get("issues"),
            "Resolve pending questions in qa-update before the next mutation")
    require("begin" in state.get("current", ()) and state["reports"]["plan"]["result"] == "ok"
            and state["reports"]["begin"]["result"] == "started", "Approve the current plan first")
    if "tests" in state["current"] and state["route"]["action"] == "review-tests":
        raise ValueError("No new evidence needed before review-tests. Recheck the independent review first.")
    require("apply" not in state["current"] or
            ("tests" in state["current"] and state["reports"]["tests"]["result"] in ("changes", "limited"))
            or ("verify" in state["current"] and state["reports"]["verify"]["result"] == "blocked")
            or partial_evidence(state),
            "A current delivery is awaiting review or already approved")
    require(state.get("route", {}).get("action") not in ("qa-update", "team-decision", "qa-verify"),
            "No pending test changes. Resolve outstanding decisions first.")
    task = Path(state["task"])
    journal = io.read_journal(task)
    require(not unfinished(task, journal), "Unresolved mutation. Inspect mutations.md")
    if capture_log is not None:
        capture_log.extend(journal)
    return state


def hook_files(job, folder, phase):
    source = folder / ("hook-" + phase) / "module" / job["source"]
    trace = folder / (phase + ".hook.json")
    original = "source.mutant" if phase == "during" else "source.orig"
    return source, trace, io.file(folder / original).read_bytes()


def hook_proof(job, folder, phases=PHASES):
    checks, fixtures = {}, set()
    for phase in phases:
        source, trace, data = hook_files(job, folder, phase)
        require(io.local(trace).is_file(), "Missing successful child trace in " + phase)
        body = io.load(trace)
        require(io.file(source).read_bytes() == data and body.get("source") == str(source)
                and body.get("sha") == io.sha(data) and type(body.get("code")) is int and body["code"] == 0
                and re.fullmatch("[a-f0-9]{64}", body.get("fixtures", "")),
                "Missing or mismatched compiled hook version in " + phase)
        fixtures.add(body["fixtures"])
        for path in (source, trace):
            checks[path.relative_to(folder).as_posix()] = pc.digest(path)
    require(len(fixtures) == 1, "Hook fixtures differ across phases")
    checks.update(io.hook_outputs(folder))
    return checks


def hook_config(root, command, package, jobs, timeout):
    hooks = {str(root / job["source"]) for job in jobs if job.get("hook")}
    if not hooks:
        return 0
    hook_settings(root, package)
    for level in ("unit", "int"):
        config = subprocess.run([*command, *jest_flags(root, level, package), "--showConfig"],
                                cwd=root, env=io.environment(), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=True)
        data = json.loads(config.stdout, object_pairs_hook=io.unique)
        require(len(data["configs"]) == 1 and data["configs"][0]["rootDir"] == str(root),
                "Expected one local Jest project for hooks")
        # Even an innocently named local preloader can import the product hook indirectly.
        for key in ("setupFiles", "setupFilesAfterEnv", "globalSetup", "globalTeardown"):
            require(not data["configs"][0].get(key) and not data["globalConfig"].get(key),
                    "Isolated product hooks require a dedicated Jest project without other setup scripts")
        for options in (data["configs"][0], data["globalConfig"]):
            for key in ("setupFiles", "setupFilesAfterEnv", "globalSetup", "globalTeardown", "runner",
                        "testRunner", "testEnvironment", "transform", "resolver", "reporters", "snapshotSerializers",
                        "testResultsProcessor", "watchPlugins", "dependencyExtractor"):
                rendered = json.dumps(options.get(key), ensure_ascii=False)
                require(not any(h in rendered or Path(h).name in rendered for h in hooks),
                        "Product hook participates in Jest configuration")
    return 2


def stage(job, command, root, directory, phase, timeout, attempts):
    pattern = "|".join(re.sub(r"([.*+?^$}{()\[\]|\\])", r"\\\1", t["name"]) for t in job["targets"])
    report = directory / (phase + ".json")
    argv = command + job["flags"] + ["--runTestsByPath", str(root / job["file"]),
                                    "-t", "^(" + pattern + ")$", "--json", "--outputFile=" + str(report)]
    require(not report.exists(), "Use a fresh report destination")
    start = time.monotonic()
    try:
        extra = {}
        if job.get("hook"):
            source, trace, raw = hook_files(job, directory, phase)
            io.local(source.parent).mkdir(mode=0o700, parents=True, exist_ok=False)
            io.put(source, raw)
            extra["hook"] = dict(JEST_QA_HOOK=str(source), JEST_QA_TRACE=str(trace),
                                 JEST_QA_PROBE=str(io.file(HERE.with_name("hook_probe.cjs"))))
        code, seconds = io.timed_process(argv, root, directory / (phase + ".log"), timeout, **extra)
    except subprocess.TimeoutExpired:
        attempts.append(dict(id=directory.name, phase=phase, timeout=True,
                             seconds=round(time.monotonic() - start, 4)))
        raise
    attempts.append(dict(id=directory.name, phase=phase, code=code, seconds=seconds))
    if job.get("hook"):
        # A failed mutant still requires an independent restoration check. Do not
        # misreport the first failure as an error in the restored phase.
        hook_proof(job, directory, ("before", phase) if phase != "before" else (phase,))
    require(code == int(phase == "during"), "Unexpected Jest exit in " + phase + ": " + str(code))
    data = io.load(report)
    if job["adapter"] == "circus27":
        data = legacy.supplement(io, report, data)
    checker.check_stage(data, root / job["file"], job["targets"], phase == "during")
    return code, seconds


def verify_group(state, job, identifier, codes, *, receipt=None):
    root, task = Path(state["module"]), Path(state["task"])
    folder = io.folder(task, "mutation-backup", identifier)
    meta = io.load(folder / "meta.json")
    targets = io.load(folder / "targets.json")
    if receipt is not None:
        require(io.key(meta) == receipt["meta"] and io.key(targets) == receipt["targets"],
                "Metadata no longer matches proof")
    original_test = receipt.get("test") if receipt else None
    source, original, changed = io.snapshot(state, meta)
    require(source == root / job["source"] and source.read_bytes() == original
            and original.count(job["before"].encode()) == 1
            and changed == original.replace(job["before"].encode(), job["after"].encode(), 1)
            and targets == job["targets"], "Inputs no longer match proof")
    files = {phase: io.file(folder / (phase + ".json")) for phase in PHASES}
    extra = job["adapter"] == "circus27"
    # Only the transferred proof uses the earlier approval. A fresh run of that job uses today's begin.
    if job.get("editorial", {}).get("id") == identifier:
        begin = io.child(task, job["proof_begin"])
    else:
        begin = io.file(Path(state["reports"]["begin"]["path"]))
    test = io.child(root, job["file"])
    modified = test.stat().st_mtime_ns
    if original_test and job.get("case_scope"):
        require(job["test_hash"] == pc.digest(test), "Test changed during recheck")
    if (original_test and job.get("case_scope") and job["reuse"] == "isolated-unit"
            and job["level"] == "unit" and not job.get("editorial")
            and original_test["scope"] == job["case_scope"] and original_test["hash"] != job["test_hash"]):
        # The keyed registration and exact target text are still identical. Only a
        # skipped sibling changed. Check timestamps against the signed original file.
        modified = original_test["mtime"]
    since = max(begin.stat().st_mtime_ns, modified) // 1_000_000
    proof = checker.inspect(argparse.Namespace(source=source, file=test, since=since,
                            original=folder / "source.orig", changed=folder / "source.mutant",
                            supplement=(lambda path, data: legacy.supplement(io, path, data)) if extra else None,
                            targets=job["targets"], codes=codes, **files))
    if job.get("hook"):
        require(meta.get("isolated") is True, "Missing hook isolation")
        proof["isolated"] = hook_proof(job, folder)
    if extra:
        proof["circus27"] = legacy.hashes(io, folder)
    return proof


def measure(state, job, command, timeout, attempts, *, with_timing=False, boundary=None):
    task, root = Path(state["task"]), Path(state["module"])
    folder, meta = io.backups(state, job)
    test = root / job["file"]
    test_hash = pc.digest(io.file(test))
    require(job.get("test_hash", test_hash) == test_hash, "Test changed after preview")
    test_time = test.stat().st_mtime_ns
    codes, times = [], {}
    start = time.monotonic()
    failure = None
    for phase in PHASES:
        if "position" in job:
            job["position"].update(phase=phase)
        require(pc.digest(io.file(test)) == test_hash, "Test file changed")
        if phase == "during":
            with io.mutated(state, meta):
                try:
                    code, times[phase] = stage(job, command, root, folder, phase, timeout, attempts)
                except (ValueError, KeyError, TypeError) as error:
                    # Check the restored state even when a test survived. Never credit this group.
                    failure, code = error, None
        else:
            code, times[phase] = stage(job, command, root, folder, phase, timeout, attempts)
        codes.append(code)
        require(pc.digest(io.file(test)) == test_hash, "Test changed during Jest")
        if boundary is not None and phase != "after":
            # 'during' has restored the source. Never execute another phase on a changed module.
            check_started = time.monotonic()
            boundary()
            times["input_checks"] = times.get("input_checks", 0) + round(time.monotonic()-check_started, 6)
    if failure:
        if "position" in job:
            job["position"].update(phase="during")
        raise failure
    result = verify_group(state, job, folder.name, codes)
    times["elapsed"] = round(time.monotonic() - start, 4)
    receipt = dict(key=job["key"], id=folder.name, codes=codes, seconds=times, proof=result,
                   meta=io.key(meta), targets=io.key(job["targets"]))
    if job.get("case_scope"):
        receipt["test"] = dict(scope=job["case_scope"], hash=test_hash, mtime=test_time)
    io.put(folder / "proof.json", receipt)
    io.journal(task, "QM-PROOF | " + folder.name + " | " + io.key(receipt))
    item = dict(id=folder.name, checksum=io.key(receipt), key=job["key"])
    return (item, times) if with_timing else item


def previous(task, journal, wanted, latest):
    """Only a completed series or a verified unit checkpoint. A later try supersedes both."""
    rows, retried = {}, set()
    for line in reversed(journal):
        if wanted <= rows.keys():
            break
        if line.startswith("QM-TRY | "):
            retried.update(line.split(" | ")[-1].split(","))
        if line.startswith("QM-PART | "):
            try:
                _, identifier, stamp = line.split(" | ")
                folder = io.folder(task, "mutation-backup", identifier)
                item = io.load(folder / "checkpoint.json")
                if (io.key(item) == stamp and item["evidence"]["id"] == identifier
                        and not retried.intersection(item["tasks"])):
                    rows.setdefault(item["evidence"]["key"], item["evidence"])
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if not line.startswith("QM-RUN | "):
            continue
        try:
            _, identifier, digest = line.split(" | ")
            path = io.folder(task, "mutation-runs", identifier)
            data = latest if latest and identifier == latest["id"] else io.load(path / "result.json")
            if io.key(data) != digest or data["id"] != identifier:
                continue
            for item, stats in zip(data["evidence"], data["metrics"]):
                if not retried.intersection(stats["tasks"]):
                    rows.setdefault(item["key"], item)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return rows


def recheck(state, job, item):
    task = Path(state["task"])
    folder = io.folder(task, "mutation-backup", item["id"])
    data = io.load(folder / "proof.json")
    transferred = job.get("editorial") == item
    require(item["key"] == data["key"] and (transferred or data["key"] == job["key"]) and item["id"] == data["id"]
            and io.key(data) == item["checksum"], "Invalid proof binding")
    if transferred:
        state = dict(state, plan_id=job["proof_plan"])
    require(verify_group(state, job, item["id"], data["codes"], receipt=data) == data["proof"],
            "Evidence changed, perform a fresh mutation")
    return data


def accepted_run(batch, spec, state, last, journal):
    """A second preview of the same accepted work is read-only. Do not mint another run ID."""
    if not last or not all(batch["reuse"]):
        return None
    lines = {t["task"]: batch["tasks"][t["task"]]["index"]
             for job in batch["jobs"] for t in job["targets"]}
    if (last["files"] != state["files_id"] or last["contract"] != state["plan_id"]
            or last["runtime"] != batch["runtime"] or last["lines"] != lines
            or not all(batch["tasks"][label]["done"] for label in lines)
            or sorted(map(io.key, last["evidence"])) != sorted(map(io.key, batch["reuse"]))
            or sorted(last.get("individual", [])) != sorted(spec.get("individual", []))):
        return None
    identifier = last["id"]
    prefix = "QM-ACCEPT | " + identifier + " | "
    receipts = [line for line in journal if line.startswith(prefix)]
    if not receipts:
        return None
    folder = io.folder(Path(state["task"]), "mutation-runs", identifier)
    original = io.load(folder / "plan.json")
    require(io.key(original) == last["plan"], "Batch plan changed")
    # Matched evidence keys already pin every effective group, adapter, approval
    # and target. Differences in order or spelling of defaults do not create work.
    notes = io.load(folder / "assessment.json")
    require(receipts == [prefix + io.key([last, notes])], "Previously accepted assessment changed")
    proof_log = set(journal)
    require(all("QM-PROOF | " + item["id"] + " | " + item["checksum"] in proof_log
                for item in last["evidence"]), "Missing proof entry")
    return identifier


def prepare(state, spec, fresh, files=None, *, journal=None):
    batch = context(state, spec, files, preview=True)
    task, begin = Path(state["task"]), Path(state["reports"]["begin"]["path"]).name
    if journal is None:
        journal = io.read_journal(task)
    prior, started, completed = io.batch_scope(task, begin, journal_lines=journal)
    included = {t["task"] for job in batch["jobs"] for t in job["targets"]}
    declared = included | set(spec.get("individual", []))
    require(prior <= declared, "Restore missing batch targets in mutation-plan.json: " + ", ".join(sorted(prior - declared)))
    if partial_evidence(state):
        require(all(batch["tasks"][label]["done"] for label in declared),
                "Evidence only. Cannot check new tasks after review")
    if started and not completed:
        batch["retry_of"] = started
    wanted = {j["key"] for j in batch["jobs"] if j["reuse"] != "never"}
    wanted.update(j["editorial"]["key"] for j in batch["jobs"] if "editorial" in j)
    last = None
    if not fresh and wanted and completed:
        try:
            data = io.load(io.folder(task, "mutation-runs", started) / "result.json")
            if data["id"] == started and data["begin"] == begin and io.key(data) == completed:
                last = data
        except (OSError, ValueError, TypeError, KeyError):
            pass  # Corrupt or incomplete results cannot supply a replay.
    cache = {} if fresh else previous(task, journal, wanted, last)
    trace = io.proof_chain(journal) if cache else None
    pending, reasons = [], []
    for job in batch["jobs"]:
        reason = "forced" if fresh else "no-reuse" if job["reuse"] == "never" else (
            "no-matching-proof" if completed or cache else "no-prior-complete-batch")
        item = cache.get(job["key"]) if job["reuse"] != "never" else None
        if item is None and "editorial" in job and cache.get(job["editorial"]["key"]) == job["editorial"]:
            item = job["editorial"]
        if item:
            try:
                folder = io.folder(task, "mutation-backup", item["id"])
                io.check_chain(trace, io.load(folder / "meta.json"), item, job["targets"])
                recheck(state, job, item)
                reason = "reused"
            except (ValueError, KeyError, OSError, TypeError, IndexError, AttributeError):
                item = None
                reason = "recheck-failed"
        pending.append(item)
        reasons.append(reason)
    batch["reuse_reasons"] = reasons
    batch["reuse"] = pending
    batch["individual"] = spec.get("individual", [])
    batch["prior_cache"] = bool(cache) or bool(completed)
    batch["existing_run"] = accepted_run(batch, spec, state, last, journal)
    batch["preview"] = io.key([batch["token"], fresh, pending, state["state_id"], started, completed,
                               batch["existing_run"]])
    return batch


def grouping_savings(batch):
    merged = batch["original_groups"] - len(batch["jobs"])
    # A merged key differs from the original keys. Do not promise savings over unmeasured cache hits.
    if merged and (batch.get("prior_cache") or any(batch["reuse"])):
        return None
    return 3 * merged


def overview(batch):
    jobs, reuse = batch["jobs"], batch["reuse"]
    options = {}
    for job, cached in zip(jobs, reuse):
        options.setdefault(group_key(job), []).append((job, cached))
    suggestions = []
    for subset in options.values():
        if len(subset) < 2:
            continue
        targets = [t for job, _ in subset for t in job["targets"]]
        cached_tasks = [t["task"] for job, cached in subset if cached for t in job["targets"]]
        entry = dict(tasks=[t["task"] for t in targets], possible_savings=3 * (len(subset) - 1))
        if cached_tasks:
            entry.update(possible_savings=None, cached_tasks=cached_tasks, manual_grouping=True)
        if len({t["name"].casefold() for t in targets}) != len(targets):
            entry.update(possible_savings=None, blocked="Duplicate merged test names")
        suggestions.append(entry)
    checks = {}
    for job in jobs:
        for target in job["targets"]:
            checks.setdefault(target["matcher"], []).append(target["task"])
    return dict(preview=batch["preview"], retry_of=batch.get("retry_of"), groups=len(jobs), adapter=jobs[0]["adapter"],
                coordinate_warnings=batch.get("coordinate_warnings", []),
                checks=[dict(matcher=m, tasks=ids, mode=mode, reason=reason)
                        for m, ids in checks.items()
                        for mode, reason in [checker.batch_description(m)]],
                existing_run=batch.get("existing_run"), timings=batch.get("timings", {}),
                reuse_reasons=batch.get("reuse_reasons", []),
                individual=batch.get("individual", []),
                extra_helpers=(["assertions27.cjs", "circus27.cjs"] if jobs[0]["adapter"] == "circus27" else [])
                              + (["hook_probe.cjs"] if any(j.get("hook") for j in jobs) else []),
                next_action="reuse-accepted" if batch.get("existing_run") else "review-preview-before-execute",
                review_before_combining=suggestions,
                saved_by_grouping=grouping_savings(batch),
                targets=sum(len(j["targets"]) for j in jobs),
                planned_launches=3 * reuse.count(None), cached_groups=len(reuse) - reuse.count(None),
                scope=[dict(source=j["source"], file=j["file"], level=j["level"], reuse=j["reuse"],
                            case_scope=bool(j.get("case_scope")),
                            tasks=[t["task"] for t in j["targets"]],
                            cached=bool(c)) for j, c in zip(jobs, reuse)])


def execute(state, spec, batch, args):
    require(args.execute == batch["preview"], "Stale preview. Review the current batch")
    if batch.get("existing_run"):
        # main() built this preview inside the current lock, with fresh raw proof checks.
        return dict(status="existing", run=batch["existing_run"], launches=0, config_launches=0,
                    files_id=state["files_id"], plan_id=state["plan_id"],
                    planned_launches=0, tasks=sorted(t["task"] for j in batch["jobs"] for t in j["targets"]))
    start = time.monotonic()
    run = io.folder(Path(state["task"]), "mutation-runs", uuid.uuid4().hex, create=True)
    attempts = []
    batch["position"] = dict(phase="configuration")
    try:
        return execute_groups(state, spec, batch, args, start, run, attempts)
    except (Exception, KeyboardInterrupt) as error:
        # Diagnostics only. Never publish an incomplete result as a reusable receipt.
        if not (run / "result.json").exists():
            try:
                pending = unfinished(Path(state["task"]))
            except (OSError, ValueError):
                pending = True
            phase = batch["position"]["phase"]
            reason = ("restoration" if pending else
                      "timeout" if isinstance(error, subprocess.TimeoutExpired) else
                      "interrupted" if isinstance(error, (KeyboardInterrupt, InterruptedError)) else
                      "input-change" if "changed" in str(error).casefold() else
                      "survived" if phase == "during" and "Unexpected Jest exit in during: 0" in str(error) else
                      "configuration" if phase == "configuration" else "verification")
            io.put(run / "stopped.json", dict(id=run.name, status="stopped", error=type(error).__name__,
                   position=batch["position"], category=reason, restoration="pending" if pending else "no-active-edit",
                   plan_id=state["plan_id"], files_id=state["files_id"],
                   next="recover-mutation" if pending else "inspect-target",
                   adapter=batch["jobs"][0]["adapter"], planned_launches=3 * batch["reuse"].count(None),
                   launches=len(attempts), attempts=attempts, elapsed=round(time.monotonic()-start, 4)))
        raise


def execute_groups(state, spec, batch, args, start, run, attempts):
    root, task = Path(state["module"]), Path(state["task"])
    io.put(run / "plan.json", spec)
    begin = Path(state["reports"]["begin"]["path"]).name
    # A rejected configuration before the first attempt must still allow manual verification.
    log = io.local(task / "mutations.md")
    prior = log.exists() and any(line.startswith(("QM-START | " + begin + " | ", "QM-SCOPE | " + begin + " | "))
                                 for line in io.file(log).read_text(encoding="utf-8").splitlines())

    def forced(job):
        # A stopped retry must not revive the disputed proof if reuse later returns to exact.
        return args.fresh or job["reuse"] == "never"

    def start_attempt():
        targets = sorted(t["task"] for job in batch["jobs"] for t in job["targets"])
        lines = ["QM-START | " + begin + " | " + run.name + " | " + ",".join(targets)]
        for index, job in enumerate(batch["jobs"]):
            if forced(job) or (not prior and index == 0 and not batch["reuse"][index]):
                lines.append("QM-TRY | " + job["key"] + " | " + ",".join(t["task"] for t in job["targets"]))
        # Publish scope and forced invalidations together before any mutation.
        io.journal(task, "\n".join(lines))

    if prior:
        start_attempt()
    # Never evaluate project config in preview, --check, or from the routing helper.
    extras = {}
    config_start = time.monotonic()
    hook_calls = hook_config(root, batch["command"], io.load(root / "package.json"), batch["jobs"], args.timeout)
    for job, cached in zip(batch["jobs"], batch["reuse"]):
        flags = tuple(job["flags"])
        if not cached and job["adapter"] == "circus27" and flags not in extras:
            extras[flags] = legacy.configuration(io, batch["command"], root, flags, args.timeout)
    config_elapsed = time.monotonic() - config_start
    evidence, stats = [], []
    checkpoint = None
    def unchanged(current):
        # state_id covers tasks and all module files except dependency trees.
        # Re-read dependencies and approval digests, never reparse every target for every group.
        return (current["state_id"] == state["state_id"] and approvals(current) == batch["approvals"]
                and io.runtime(root) == batch["runtime"])

    def boundary():
        require(unchanged(check_route(root, state["change"])), "Batch inputs changed between phases")

    if extras or hook_calls:
        boundary()
    for job, cached in zip(batch["jobs"], batch["reuse"]):
        batch["position"] = dict(group=len(stats)+1, tasks=[t["task"] for t in job["targets"]], phase="inputs")
        # No project code runs between adjacent cache hits. Keep a fresh boundary
        # before each actual launch, before checkpoints and before committing the run.
        if not cached or checkpoint:
            current = check_route(root, state["change"])
            require(current["state_id"] == state["state_id"], "Module changed between groups")
            if evidence:
                require(unchanged(current), "Inputs changed before checkpoint or next group")
        if checkpoint:
            identifier = checkpoint["evidence"]["id"]
            io.put(io.folder(task, "mutation-backup", identifier) / "checkpoint.json", checkpoint)
            io.journal(task, "QM-PART | " + identifier + " | " + io.key(checkpoint))
            checkpoint = None
        if not prior and not evidence:
            start_attempt()
        elif not cached and not forced(job):
            io.journal(task, "QM-TRY | " + job["key"] + " | " + ",".join(t["task"] for t in job["targets"]))
        launch = dict(job, flags=job["flags"] + extras.get(tuple(job["flags"]), []), position=batch["position"])
        if cached:
            if attempts or extras or job.get("editorial"):
                recheck(state, job, cached)
            item, times = cached, {}
        else:
            item, times = measure(state, launch, batch["command"], args.timeout, attempts,
                                  with_timing=True, boundary=boundary)
        evidence.append(item)
        stats.append(dict(id=item["id"], tasks=[t["task"] for t in job["targets"]],
                          edit=io.key([job["source"], job["before"], job["after"]]),
                          reuse_reason=batch["reuse_reasons"][len(stats)],
                          cached=bool(cached), seconds=times))
        if args.progress:
            count = sum(len(row["tasks"]) for row in stats)
            print(f"[5/8] Мутации | групп {len(stats)}/{len(batch['jobs'])} | целей {count} | "
                  f"прошло {time.monotonic()-start:.1f} с | исходник восстановлен", file=sys.stderr, flush=True)
        if (len(evidence) < len(batch["jobs"]) and not cached
                and job["level"] == "unit" and job["reuse"] != "never"):
            # The next boundary checks the module once for both the checkpoint and the new group.
            checkpoint = dict(evidence=item, tasks=stats[-1]["tasks"])
    latest = check_route(root, state["change"])
    require(unchanged(latest), "Batch inputs changed")
    result = dict(id=run.name, token=batch["token"], plan=io.key(spec), evidence=evidence,
                  begin=begin, runtime=batch["runtime"], individual=spec.get("individual", []),
                  runtime_parts=batch["runtime_parts"], runtime_seconds=round(batch["runtime_seconds"], 6),
                  kit=handoff.KIT_VERSION, schema=handoff.RECEIPT_VERSION,
                  timings=dict(batch["timings"], configuration=round(config_elapsed, 6)),
                  transfer=batch["transfer"],
                  files=state["files_id"], contract=state["plan_id"],
                  lines={t["task"]: batch["tasks"][t["task"]]["index"]
                         for job in batch["jobs"] for t in job["targets"]},
                  saved_by_grouping=grouping_savings(batch),
                  adapter=batch["jobs"][0]["adapter"], planned_launches=3 * batch["reuse"].count(None),
                  metrics=stats, launches=len(attempts), config_launches=2 * len(extras) + hook_calls,
                  elapsed=round(time.monotonic() - start, 4))
    io.put(run / "result.json", result)
    io.journal(task, "QM-RUN | " + run.name + " | " + io.key(result))
    return dict(status="needs_assessment", run=run.name, assessment=str(run / "assessment.json"),
                launches=result["launches"], config_launches=result["config_launches"],
                planned_launches=result["planned_launches"], saved_by_grouping=result["saved_by_grouping"],
                elapsed=result["elapsed"], groups=stats)


def assess(state, run, args, files=None, *, result=None, measured=None, journal=None):
    root, task = Path(state["module"]), Path(state["task"])
    log = io.read_journal(task) if journal is None else journal
    if result is None:
        result = io.latest_result(task, Path(state["reports"]["begin"]["path"]).name, journal_lines=log)
    require(result and result["id"] == run.name, "Superseded batch")
    spec = io.load(run / "plan.json")
    require(io.key(spec) == result["plan"]
            and "QM-RUN | " + run.name + " | " + io.key(result) in log, "Run receipt mismatch")
    batch = context(state, spec, files, measured=measured)
    require(batch["token"] == result["token"] and len(result["evidence"]) == len(batch["jobs"])
            and spec.get("individual", []) == result.get("individual", []),
            "Recheck the current versions and run a new batch")
    ids = set()
    require(not unfinished(task, log), "Unresolved mutation. Inspect mutations.md")
    trace = io.proof_chain(log)
    for job, item in zip(batch["jobs"], result["evidence"]):
        folder = io.folder(task, "mutation-backup", item["id"])
        io.check_chain(trace, io.load(folder / "meta.json"), item, job["targets"])
        recheck(state, job, item)
        require("QM-PROOF | " + item["id"] + " | " + item["checksum"] in log, "Missing proof entry")
        ids.update(t["task"] for t in job["targets"])
    require((run / "assessment.json").exists(), "Missing semantic assessment")
    notes = io.load(run / "assessment.json")
    require(isinstance(notes, dict) and set(notes) == ids, "Assess every task and only this batch")
    for value in notes.values():
        require(isinstance(value, dict) and set(value) == {"verified", "reason"}
                and value["verified"] is True and isinstance(value["reason"], str)
                and len(value["reason"].strip()) >= 16, "Confirm the actual THEN failure for each task")
    receipt = io.key([result, notes])
    marker = "QM-ACCEPT | " + run.name + " | " + receipt
    if args.accept:
        require(io.load(task / "mutation-plan.json") == spec, "The selected plan has changed")
        require(not any(s.startswith("QM-ACCEPT | " + run.name + " | ") and s != marker for s in log),
                "Previously accepted assessment changed")
        current = check_route(root, state["change"])
        require(current["state_id"] == state["state_id"], "Tasks or module changed")
        if partial_evidence(state) or partial_evidence(current):
            require(all(batch["tasks"][label]["done"] for label in ids),
                    "Evidence only. Cannot check new tasks after review")
        path = io.file(Path(current["directory"]) / "tasks.md")
        raw = path.read_bytes()
        rows = raw.decode("utf-8").splitlines(keepends=True)
        for label in ids:
            row = batch["tasks"][label]
            index, column = row["index"], row["column"]
            line = rows[index]
            require(TASK.match(line) and TASK.match(line)[4] == row.get("parent", label), "Task moved")
            if not row["done"]:
                rows[index] = line[:column] + "x" + line[column+1:]
        updated = "".join(rows).encode("utf-8")
        with io.critical():
            if marker not in log:
                io.journal(task, "QM-SCOPE | " + result["begin"] + " | " + ",".join(sorted(ids)))
                io.journal(task, marker)
            if raw != updated:
                slot = run / ("prior-tasks-" + uuid.uuid4().hex)
                io.prepare_slot(path, slot, updated)
                io.replace(path, raw, updated, slot)
    else:
        require(marker in log, "No semantic acceptance for this run")
    after = targets(task_map(Path(state["directory"]) / "tasks.md"))
    require(all(after[label]["done"] for label in ids), "Tasks not checked")
    return dict(status="accepted", run=run.name, tasks=sorted(ids), launches=result["launches"],
                files_id=state["files_id"], plan_id=state["plan_id"], reference="qa-batch: " + run.name)


def individual_plan(state, label, name, matcher=None, line=None):
    """Prepare paths and literals only. Never write a journal entry or predict an outcome."""
    root, task = Path(state["module"]), Path(state["task"])
    rows = targets(task_map(Path(state["directory"]) / "tasks.md"))
    require(label in rows and (not partial_evidence(state) or rows[label]["done"]), "Check task and route")
    require(isinstance(name, str) and name.isprintable() and "|" not in name, "Use --source with a relative path")
    row = rows[label]
    meta = approved(row, name)
    require(not meta or not meta.get("hook"), "Product hooks require the isolated batch runner")
    require(sum(r["file"] == row["file"] and r["name"].casefold() == row["name"].casefold()
                for r in rows.values()) == 1, "Ambiguous Jest name under case-insensitive filtering")
    source = implementation(root, name, jest_inputs(root) | {root / r["file"] for r in rows.values()})
    test = path_in_module(root, row["file"])
    require(not source.samefile(test), "Cannot mutate the test itself")
    check = dict(mode="unconfirmed", reason="Укажи --matcher и --line до запуска")
    if matcher is not None or line is not None:
        lines = test.read_text(encoding="utf-8").splitlines()
        require(isinstance(matcher, str) and re.fullmatch(r"[a-zA-Z]\w*", matcher)
                and type(line) is int and 0 < line <= len(lines), "Expected --matcher and --line")
        route, reason = checker.matcher_route(matcher, checker.assertion_context(lines, line))
        require(route != "inspect", f"{label} inspect - {reason}")
        check = dict(mode="individual", matcher=matcher, line=line, batch=route, reason=reason)
        check["coordinate_warning"] = checker.coordinate_warning(
            checker.assertion_index("\n".join(lines).encode("utf-8")), label, row["file"], line, matcher)
    identifier = uuid.uuid4().hex
    folder = io.local(task / "mutation-individual" / identifier)
    require(not folder.exists(), "Use a new individual folder")
    begin = io.file(Path(state["reports"]["begin"]["path"])).name
    key = "I-" + identifier + " | " + name
    return dict(status="preview", task=label, id=identifier, source=name, file=row["file"], level=row["level"],
                check=check, planned_launches=3,
                pattern="^" + re.sub(r"([\\^$.|?*+(){}\[\]])", r"\\\1", row["name"]) + "$",
                folder=str(folder), reports={p: str(folder / (p + ".json")) for p in PHASES},
                opened="АКТИВНА | " + key + " | " + begin + " | " + state["files_id"],
                closed="СНЯТА | " + key)


def individual_proof(state, row, data, log, protected=None, *, on_failure=None):
    root, task = Path(state["module"]), Path(state["task"])
    begin = io.file(Path(state["reports"]["begin"]["path"]))
    label, identifier = data["task"], data["id"]
    require(set(data) == {"task", "id", "source", "matcher", "line", "codes", "reason"}
            and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", identifier)
            and isinstance(data["reason"], str) and len(data["reason"].strip()) >= 16
            and data["codes"] == [0, 1, 0] and all(type(n) is int for n in data["codes"]),
            "Incomplete qa-individual entry for " + label)
    test = path_in_module(root, row["file"])
    source = implementation(root, data["source"], protected if protected is not None else jest_inputs(root))
    require(not source.samefile(test), "Cannot mutate the test itself")
    lines = test.read_text(encoding="utf-8").splitlines()
    line, matcher = data["line"], data["matcher"]
    require(type(line) is int and 0 < line <= len(lines) and re.fullmatch(r"[a-zA-Z]\w*", matcher),
            "Ambiguous matcher in " + row["file"])
    route, reason = checker.matcher_route(matcher, checker.assertion_context(lines, line))
    require(route != "inspect", f"{label} inspect - {reason}")
    key = "I-" + identifier + " | " + data["source"]
    opened = "АКТИВНА | " + key + " | " + begin.name + " | " + state["files_id"]
    closed = "СНЯТА | " + key
    require(log.count(opened) == log.count(closed) == 1 and log.index(opened) < log.index(closed),
            "Missing matched, current individual journal entries for " + label)
    for event in log[log.index(opened) + 1:]:
        if event.startswith("QM-START | " + begin.name + " | "):
            fields = event.split(" | ")
            require(len(fields) == 4 and label not in fields[3].split(","),
                    "A later batch attempt invalidates individual evidence for " + label)
    folder = io.local(task / "mutation-individual" / identifier)
    contract = approved(row, data["source"])
    if contract:
        require(not contract.get("hook"), "Missing isolated hook proof")
        original = io.file(folder / "source.orig").read_bytes()
        mutant = io.file(folder / "source.mutant").read_bytes()
        old, new = contract["before"].encode(), contract["after"].encode()
        require(original.count(old) == 1 and mutant == original.replace(old, new, 1),
                "Individual mutation differs from plan")
    reports = {phase:io.file(folder / (phase+".json")) for phase in PHASES}
    target = dict(name=row["name"], title=row["title"], ancestors=row["ancestors"], matcher=matcher, line=line,
                  task=label)
    extras = [folder / (p + ".json" + suffix) for p in PHASES for suffix in (".circus", ".assertions")]
    adapter = any(io.local(p).exists() for p in extras)
    proof = checker.inspect(argparse.Namespace(source=source, file=test, targets=[target], individual=True,
                on_failure=on_failure if contract else None,
                original=io.file(folder / "source.orig"), changed=io.file(folder / "source.mutant"),
                codes=data["codes"], supplement=(lambda path, report: legacy.supplement(io, path, report))
                if adapter else None, since=max(begin.stat().st_mtime_ns, test.stat().st_mtime_ns)//1000000, **reports))
    if adapter:
        proof["circus27"] = legacy.hashes(io, folder)
    return proof


def verified_targets(state, *, strict=False, files=None, bindings=None, on_failure=None, draft_fields=None):
    """Every checked scenario must have exactly one current, attributable proof."""
    task = Path(state["task"])
    log = io.read_journal(task)
    require(not unfinished(task, log), "Unresolved mutation. Inspect mutations.md")
    original_rows = task_map(io.file(Path(state["directory"]) / "tasks.md"))
    rows = targets(original_rows)
    expected = {k for k, row in rows.items() if row["done"]}
    manual, identifiers, protected = {}, {}, None
    body = io.file(Path(state["reports"]["apply"]["path"])).read_text(encoding="utf-8")
    for line in body.splitlines():
        if not line.startswith("qa-individual:"):
            continue
        data = json.loads(line.partition(":")[2], object_pairs_hook=io.unique)
        require(isinstance(data, dict) and isinstance(data.get("task"), str) and data["task"] in expected
                and data["task"] not in manual and isinstance(data.get("id"), str)
                and data["id"] not in identifiers, "Unknown or duplicate qa-individual entry")
        if protected is None:
            root = Path(state["module"])
            protected = jest_inputs(root) | {root / row["file"] for row in rows.values()}
        try:
            manual[data["task"]] = individual_proof(state, rows[data["task"]], data, log, protected,
                                                    on_failure=on_failure)
            identifiers[data["id"]] = data["source"]
        except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError) as err:
            raise ValueError(f"Check individual evidence for {data['task']}: {err}") from err

    def semantic_check(run, result, measured):
        return assess(state, run, argparse.Namespace(accept=False), files, result=result, measured=measured, journal=log)

    result = io.delivery(state, manual=manual, assess=semantic_check if strict else None,
                         journal_lines=log, body=body, on_failure=on_failure, draft_fields=draft_fields)
    covered = set(result["lines"]) if result else set()
    require(not covered.intersection(manual), "Duplicate batch and individual targets")
    actual = covered.union(manual)
    require(expected == actual, "Unverified mutation targets: " + ", ".join(sorted(expected ^ actual)))
    if bindings is not None:
        # Only the selected receipts belong to this delivery, including reused groups.
        bindings["proof_dirs"] = ["mutation-individual/" + name for name in identifiers]
        if result:
            bindings["proof_dirs"].append("mutation-runs/" + result["id"])
            bindings["proof_dirs"].extend("mutation-backup/" + e["id"] for e in result["evidence"])
        if on_failure:
            bindings["review_rows"] = {
                k:dict(rows[k], scenario=original_rows[rows[k].get("parent", k)]["title"])
                for k in sorted(actual) if "contract" in rows[k]}
        bindings.update(runtime=result["runtime"] if result else None, manual=identifiers, apply_body=body,
                        expected_cases=[(str(Path(state["module"]) / row["file"]), tuple(row["ancestors"]), row["title"])
                                        for row in rows.values() if row["done"]],
                        planned=[(str(Path(state["module"]) / row["file"]),
                                  "integration" if row["level"] == "int" else "unit")
                                 for row in rows.values() if row["done"]])
    mode = "mixed" if manual and covered else "manual-review-required" if manual else "batch" if covered else "none"
    proof = dict(mode=mode, targets=sorted(actual), manual=sorted(manual), proof=io.key([manual, result]))
    if any("contract" in rows[k] for k in actual):
        proof["scenarios"] = sorted({rows[k].get("parent", k) for k in actual})
        proof["properties"] = {k:rows[k]["contract"]["property"] for k in actual if "contract" in rows[k]}
    if result:
        # Compare actual proofs on resubmission, retaining the full run binding for Verify.
        proof["evidence_id"] = io.key([manual, sorted(io.key(item) for item in result["evidence"])])
    return proof


def suite_evidence(root, args):
    """Run selected approved suites in order. Never fall through to a different launcher."""
    state = check_route(root, args.change)
    require(automatic_adapter(root, local_version(root)) == "circus27", "Expected local Jest 27.5.1")
    levels = ("integration", "unit") if args.suite_evidence == "both" else (args.suite_evidence,)
    package = io.load(root / "package.json")
    if any(row.get("contract", {}).get("hook") for row in task_map(Path(state["directory"]) / "tasks.md").values()):
        hook_settings(root, package)
    plans = {level: jest_flags(root, "int" if level == "integration" else level, package) for level in levels}
    require(len(plans) == 1 or plans["integration"] != plans["unit"], SAME_SUITE)
    command = io.executable(root)
    results, seen = {}, set()
    for level, flags in plans.items():
        # The final guard in measure_suite also checks the boundary before the next suite.
        results[level] = measure_suite(root, state, level, flags, command, args.timeout, seen)
    if len(results) == 1:
        return results[levels[0]]
    return dict(status="measured", suites=results, paths={k: v["path"] for k, v in results.items()})


def measure_suite(root, state, level, flags, command, timeout, seen):
    start = time.monotonic()
    extra = legacy.configuration(io, command, root, flags, timeout)
    task = Path(state["task"])
    folder = io.folder(task, "suite-runs", uuid.uuid4().hex, create=True)
    path = folder / (level + ".json")
    code = seconds = None
    try:
        code, seconds = io.timed_process([*command, *flags, *extra, "--json", "--outputFile=" + str(path)],
                                         root, folder / "jest.log", timeout)
    finally:
        io.put(folder / "timing.json", dict(level=level, seconds=seconds, code=code, config_launches=2,
               elapsed=round(time.monotonic()-start, 4), plan_id=state["plan_id"], state_id=state["state_id"]))
    require(code == 0, "Full suite failed. Inspect " + str(folder))
    data = io.load(path)
    artifacts = {path.name:io.digest_file(io.file(path))}
    for suite in data["testResults"]:
        prefix = path.name + "." + io.sha(suite["name"].encode())
        names = [prefix + ".circus.json", prefix + ".assertions.json"]
        legacy.merge(require, suite, *(io.load(folder / name) for name in names))
        for name in names:
            artifacts[name] = io.digest_file(io.file(folder / name))
    reader = module(SKILLS / "unit-tests/scripts/spec_coverage.py")
    tests, broken, names = reader.tests_from_jest(data, str(path), int(level == "unit"))
    require(tests and not broken, "Incomplete full suite. Inspect " + str(folder))
    for name in names:
        actual = (root / name).resolve()
        require(actual not in seen, "Duplicate or overlapping Jest test file: " + name)
        seen.add(actual)
    require(check_route(root, state["change"])["state_id"] == state["state_id"], "Module changed during suite")
    io.put(folder / "measurements.json", dict(level=level, artifacts=artifacts, version=1))
    return dict(status="measured", level=level, path=path.relative_to(task).as_posix(), seconds=seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--progress", action="store_true", help="print verified group progress to stderr")
    parser.add_argument("--timeout", type=int, default=120, help="seconds per Jest invocation")
    parser.add_argument("--fresh", action="store_true", help="ignore previous evidence")
    parser.add_argument("--record", action="store_true", help="save a probe under the current approved begin")
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument("--source", help="Module-relative implementation file for --individual-plan")
    mode.add_argument("--individual-plan", metavar="TASK", help="Preview one individual mutation without writes")
    parser.add_argument("--matcher", help="Individual Jest matcher without the dot")
    parser.add_argument("--line", type=int, help="Individual assertion line")
    mode.add_argument("--probe", action="store_true", help="inspect local Jest without running it")
    mode.add_argument("--template", action="store_true", help="read-only skeleton for the approved tasks")
    mode.add_argument("--suite-evidence", choices=("unit", "integration", "both"), help="measure full Jest 27 suites")
    mode.add_argument("--execute", metavar="PREVIEW", help="run the approved preview")
    mode.add_argument("--check", metavar="RUN", help="verify saved evidence without writing")
    mode.add_argument("--accept", metavar="RUN", help="apply reviewed assessment to tasks.md")
    mode.add_argument("--recover", metavar="ID", help="restore only the exact pending mutation")
    args = parser.parse_args()
    require(0 < args.timeout <= 3600, "Invalid timeout")
    root = Path.cwd().resolve()
    require(not args.record or args.probe, "--record requires --probe")
    require((args.individual_plan is None) == (args.source is None), "Use --individual-plan and --source together")
    require(args.individual_plan is not None or args.matcher is args.line is None, "Use --individual-plan for matcher options")
    if args.template:
        return template(check_route(root, args.change))
    if args.individual_plan is not None:
        return individual_plan(check_route(root, args.change), args.individual_plan, args.source, args.matcher, args.line)
    if args.probe:
        return record_probe(root, args.change) if args.record else probe(root)
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, io.interrupted)
    with io.locked(root):
        if args.suite_evidence:
            return suite_evidence(root, args)
        files, journal = {}, []
        if args.recover or args.check:
            state = handoff.inspect(root, args.change, capture_files=files)
            if args.recover:
                require(unfinished(Path(state["task"])), "No active mutation")
                return io.recover(state, args.recover)
        else:
            state = check_route(root, args.change, capture_files=files, capture_log=journal)
        task = Path(state["task"])
        if args.accept or args.check:
            return assess(state, io.folder(task, "mutation-runs", args.accept or args.check), args, files,
                          journal=journal if args.accept else None)
        spec = io.load(task / "mutation-plan.json")
        batch = prepare(state, spec, args.fresh, files, journal=journal)
        if args.execute is None:
            return overview(batch)
        return execute(state, spec, batch, args)


if __name__ == "__main__":
    started = time.monotonic()
    try:
        summary = main()
        summary["total_seconds"] = round(time.monotonic() - started, 4)
        print(json.dumps(summary, ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps(dict(status="stop", reason=str(error), elapsed=round(time.monotonic()-started, 4)),
                         ensure_ascii=False))
        sys.exit(2)
