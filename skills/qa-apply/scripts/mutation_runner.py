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


def module(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("Check installed script: " + path.name)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


io = module(HERE.with_name("mutation_io.py"))
legacy = module(HERE.with_name("circus27.py"))
checker = module(SKILLS / "unit-tests/scripts/mutation_check.py")
handoff = module(SKILLS / "qa-explore/scripts/handoff.py")
pc = handoff.pc
require = io.require
TASK = re.compile(r'^(\s*[-+*]\s+\[)([ xX])(\]\s+(\d+(?:\.\d+)*)[.)]?\s+)'
                  r'«([^»]+)» / «([^»]+)» - ' + chr(96) + r'([^' + chr(96) + r']+)' + chr(96))
TITLE = re.compile(r'##\s+(?:\d+[.)]?\s+)?(Модульные тесты|Интеграционные тесты|unit|integration):\s+(.+?)\s*$', re.I)
TEST = re.compile(r'\.(?:test|spec)\.[cm]?[jt]sx?$', re.I)
SOURCE = re.compile(r'\.[cm]?[jt]sx?$')
PHASES = ("before", "during", "after")


def task_map(path):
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
    return rows


def path_in_module(root, name):
    path = io.child(root, name)
    require(not any(p.casefold() in pc.SKIP_DIRS or p.casefold() == "openspec" or pc.hidden_file(p)
                    for p in Path(name).parts), "Outside supported module inputs")
    return path


def jest_flags(root, level):
    scripts = io.load(root / "package.json")["scripts"]
    require(not any(scripts.get(hook + "test:" + level) for hook in ("pre", "post")),
            "npm hooks require the individual procedure")
    args = shlex.split(scripts["test:" + level])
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


def groups(root, spec, tasks):
    adapter = spec.get("adapter", "native")
    combine = spec.get("combine", False)
    require(type(combine) is bool and adapter in ("native", "circus27")
            and set(spec) - {"adapter", "combine"} == {"plan_id", "groups"}
            and isinstance(spec["groups"], list)
            and spec["groups"], "Expected plan_id and nonempty groups")
    if adapter == "circus27":
        require(io.load(io.child(root, "node_modules/jest/package.json"))["version"] == "27.5.1",
                "The circus27 adapter requires Jest 27.5.1")
    seen, jobs = set(), []
    test_files = {t["file"] for t in tasks.values()}
    for group in spec["groups"]:
        require(isinstance(group, dict) and set(group) == {"source", "before", "after", "reuse", "targets"}
                and group["reuse"] in ("never", "exact", "isolated-unit"), "Bad mutation group")
        name = group["source"]
        source = path_in_module(root, name)
        require(SOURCE.search(name) and not TEST.search(name) and name not in test_files
                and not any(p.casefold() in ("__tests__", "__mocks__") for p in source.parts)
                and "config" not in source.name.lower(), "Expected an implementation source")
        before, after = group["before"], group["after"]
        require(isinstance(before, str) and isinstance(after, str) and before.strip()
                and before != after and "\n" not in before + after and "\r" not in before + after
                and "\x00" not in before + after and source.read_bytes().count(before.encode()) == 1,
                "Require a unique single-line source change")
        targets, pair = [], None
        require(isinstance(group["targets"], list) and group["targets"], "Missing targets")
        for t in group["targets"]:
            require(set(t) == {"task", "matcher", "line", "then"} and t["task"] in tasks
                    and t["task"] not in seen, "Unknown or duplicate task")
            seen.add(t["task"])
            row = tasks[t["task"]]
            current = (row["file"], row["level"])
            require(pair in (None, current), "Separate test files and levels into different groups")
            pair = current
            test = path_in_module(root, row["file"])
            lines = test.read_text(encoding="utf-8").splitlines()
            require(TEST.search(test.name) and type(t["line"]) is int and 0 < t["line"] <= len(lines)
                    and re.fullmatch(r"[a-zA-Z]\w*", t["matcher"])
                    and isinstance(t["then"], str) and len(t["then"].strip()) >= 8,
                    "Expected test path, assertion line, matcher and THEN")
            line = lines[t["line"] - 1]
            require(len(re.findall(r"\." + re.escape(t["matcher"]) + r"\s*\(", line)) == 1
                    and ".not." not in line, "Ambiguous matcher. Check individually")
            require(not source.samefile(test), "Cannot mutate the test itself")
            targets.append(dict(t, name=row["name"], ancestors=row["ancestors"], title=row["title"]))
        require(len(set(t["name"].casefold() for t in targets)) == len(targets), "Duplicate test names")
        require(pair[1] == "unit" or group["reuse"] == "never", "Always rerun integration mutations")
        flags = jest_flags(root, pair[1])
        require(not source.name.casefold().startswith("jest.") and
                ("--config" not in flags or not source.samefile(flags[1])), "Cannot mutate a Jest config")
        jobs.append(dict(group, file=pair[0], level=pair[1], targets=targets, flags=flags, adapter=adapter))
    if combine:
        # Only combine explicitly approved independent tests of the exact same edit.
        # One file, level, assertion per target and identical reuse policy per launch.
        merged = {}
        for job in jobs:
            key = tuple(job[k] for k in ("source", "before", "after", "file", "level", "reuse"))
            batch = merged.setdefault(key, dict(job, targets=[]))
            batch["targets"].extend(job["targets"])
        for job in merged.values():
            names = [target["name"].casefold() for target in job["targets"]]
            require(len(set(names)) == len(names), "Duplicate merged test names")
        jobs = list(merged.values())
    return jobs


def context(state, spec):
    root, task = Path(state["module"]), Path(state["task"])
    require("begin" in state["current"] and spec["plan_id"] == state["plan_id"],
            "Needs the current approved plan")
    tasks = task_map(Path(state["directory"]) / "tasks.md")
    jobs = groups(root, spec, tasks)
    command = io.executable(root)
    inventory = pc.inventory(root)["files"]
    inventory.pop("openspec/changes/" + state["change"] + "/tasks.md")
    require(not any(v.startswith("link:") for v in inventory.values()), "Review linked inputs individually")
    runtime = io.runtime(root)
    base = io.key([state["module"], str(task), state["plan_id"], runtime,
                   [pc.digest(io.file(Path(state["reports"][k]["path"]))) for k in ("plan", "begin")],
                   [pc.digest(Path(m.__file__)) for m in (io, checker)], pc.digest(HERE)])
    isolated = {p: d for p, d in inventory.items() if not TEST.search(p)}
    for job in jobs:
        require(job["source"] in inventory and job["file"] in inventory, "Non-canonical source or test path")
        footprint = inventory
        if job["reuse"] == "isolated-unit":
            footprint = dict(isolated)
            footprint[job["file"]] = inventory[job["file"]]
        job["key"] = io.key([base, footprint, job])
    return dict(jobs=jobs, original_groups=len(spec["groups"]), command=command, runtime=runtime, token=io.key([base, inventory, spec]), tasks=tasks)


def unfinished(task):
    log = io.local(task / "mutations.md")
    if not log.exists():
        return False
    # Mutations are strictly serial. An orphan closing line also needs inspection.
    active = None
    for line in log.read_text(encoding="utf-8").splitlines():
        status = re.match(r"^\s*(?:[-*]\s*)?\|?\s*(АКТИВНА|СНЯТА)\b", line)
        if status:
            cells = [part.strip() for part in line[status.end():].strip(" |").split("|")]
            identity = tuple(cells[:2])
            if not all(identity):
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


def check_route(root, change):
    state = handoff.inspect(root, change)
    require("begin" in state.get("current", ()) and state["reports"]["plan"]["result"] == "ok"
            and state["reports"]["begin"]["result"] == "started", "Approve the current plan first")
    require("apply" not in state["current"] or
            ("tests" in state["current"] and state["reports"]["tests"]["result"] in ("changes", "limited"))
            or ("verify" in state["current"] and state["reports"]["verify"]["result"] == "blocked"),
            "A current delivery is awaiting review or already approved")
    require(not unfinished(Path(state["task"])), "Unresolved mutation. Inspect mutations.md")
    return state


def stage(job, command, root, directory, phase, timeout):
    pattern = "|".join(re.sub(r"([.*+?^$}{()\[\]|\\])", r"\\\1", t["name"]) for t in job["targets"])
    report = directory / (phase + ".json")
    argv = command + job["flags"] + ["--runTestsByPath", str(root / job["file"]),
                                    "-t", "^(" + pattern + ")$", "--json", "--outputFile=" + str(report)]
    require(not report.exists(), "Use a fresh report destination")
    code, seconds = io.timed_process(argv, root, directory / (phase + ".log"), timeout)
    require(code == int(phase == "during"), "Unexpected Jest exit in " + phase + ": " + str(code))
    data = io.load(report)
    if job["adapter"] == "circus27":
        data = legacy.supplement(io, report, data)
    checker.check_stage(data, root / job["file"], job["targets"], phase == "during")
    return code, seconds


def verify_group(state, job, identifier, codes):
    root, task = Path(state["module"]), Path(state["task"])
    folder = io.folder(task, "mutation-backup", identifier)
    source, original, changed = io.snapshot(state, io.load(folder / "meta.json"))
    require(source == root / job["source"] and source.read_bytes() == original
            and original.count(job["before"].encode()) == 1
            and changed == original.replace(job["before"].encode(), job["after"].encode(), 1)
            and io.load(folder / "targets.json") == job["targets"], "Inputs no longer match proof")
    files = {phase: io.file(folder / (phase + ".json")) for phase in PHASES}
    extra = job["adapter"] == "circus27"
    proof = checker.inspect(argparse.Namespace(source=source, file=root / job["file"],
                            original=folder / "source.orig", changed=folder / "source.mutant",
                            supplement=(lambda path, data: legacy.supplement(io, path, data)) if extra else None,
                            targets=job["targets"], codes=codes, **files))
    if extra:
        proof["circus27"] = legacy.hashes(io, folder)
    return proof


def measure(state, job, command, timeout):
    task, root = Path(state["task"]), Path(state["module"])
    folder, meta = io.backups(state, job)
    test = root / job["file"]
    test_hash = pc.digest(io.file(test))
    codes, times = [], {}
    start = time.monotonic()
    failure = None
    for phase in PHASES:
        require(pc.digest(io.file(test)) == test_hash, "Test file changed")
        if phase == "during":
            with io.mutated(state, meta):
                try:
                    code, times[phase] = stage(job, command, root, folder, phase, timeout)
                except (ValueError, KeyError, TypeError) as error:
                    # Check the restored state even when a test survived. Never credit this group.
                    failure, code = error, None
        else:
            code, times[phase] = stage(job, command, root, folder, phase, timeout)
        codes.append(code)
        require(pc.digest(io.file(test)) == test_hash, "Test changed during Jest")
    if failure:
        raise failure
    result = verify_group(state, job, folder.name, codes)
    times["elapsed"] = round(time.monotonic() - start, 4)
    receipt = dict(key=job["key"], id=folder.name, codes=codes, seconds=times, proof=result,
                   meta=io.key(meta), targets=io.key(job["targets"]))
    io.put(folder / "proof.json", receipt)
    io.journal(task, "QM-PROOF | " + folder.name + " | " + io.key(receipt))
    return dict(id=folder.name, checksum=io.key(receipt), key=job["key"])


def previous(task):
    """Only a completed series or a verified unit checkpoint. A later try supersedes both."""
    log = io.local(task / "mutations.md")
    if not log.exists():
        return {}
    rows, retried = {}, set()
    for line in reversed(io.file(log).read_text(encoding="utf-8").splitlines()):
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
            data = io.load(path / "result.json")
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
    require(io.key(io.load(folder / "meta.json")) == data["meta"] and
            io.key(io.load(folder / "targets.json")) == data["targets"], "Metadata no longer matches proof")
    require(item["key"] == data["key"] == job["key"] and item["id"] == data["id"]
            and io.key(data) == item["checksum"], "Invalid proof binding")
    require(verify_group(state, job, item["id"], data["codes"]) == data["proof"],
            "Evidence changed, perform a fresh mutation")
    return data


def prepare(state, spec, fresh):
    batch = context(state, spec)
    prior = io.required_tasks(Path(state["task"]), Path(state["reports"]["begin"]["path"]).name)
    included = {t["task"] for job in batch["jobs"] for t in job["targets"]}
    require(prior <= included, "Previously accepted targets missing: " + ", ".join(sorted(prior - included)))
    cache = {} if fresh else previous(Path(state["task"]))
    pending = []
    for job in batch["jobs"]:
        item = cache.get(job["key"]) if job["reuse"] != "never" else None
        if item:
            try:
                recheck(state, job, item)
            except (ValueError, KeyError, OSError, TypeError, IndexError, AttributeError):
                item = None
        pending.append(item)
    batch["reuse"] = pending
    batch["preview"] = io.key([batch["token"], fresh, pending, state["state_id"]])
    return batch


def overview(batch):
    jobs, reuse = batch["jobs"], batch["reuse"]
    return dict(preview=batch["preview"], groups=len(jobs), adapter=jobs[0]["adapter"],
                saved_by_grouping=3 * (batch["original_groups"] - len(jobs)),
                targets=sum(len(j["targets"]) for j in jobs),
                planned_launches=3 * reuse.count(None), cached_groups=len(reuse) - reuse.count(None),
                scope=[dict(source=j["source"], file=j["file"], tasks=[t["task"] for t in j["targets"]],
                            cached=bool(c)) for j, c in zip(jobs, reuse)])


def execute(state, spec, batch, args):
    root, task = Path(state["module"]), Path(state["task"])
    require(args.execute == batch["preview"], "Stale preview. Review the current batch")
    start = time.monotonic()
    run = io.folder(task, "mutation-runs", uuid.uuid4().hex, create=True)
    io.put(run / "plan.json", spec)
    begin = Path(state["reports"]["begin"]["path"]).name
    io.journal(task, "QM-START | " + begin + " | " + run.name)
    if args.fresh:
        for job in batch["jobs"]:
            io.journal(task, "QM-TRY | " + job["key"] + " | " + ",".join(t["task"] for t in job["targets"]))
    # Never evaluate project config in preview, --check, or from the routing helper.
    extras = {}
    for job, cached in zip(batch["jobs"], batch["reuse"]):
        flags = tuple(job["flags"])
        if not cached and job["adapter"] == "circus27" and flags not in extras:
            extras[flags] = legacy.configuration(io, batch["command"], root, flags, args.timeout)
    evidence, stats = [], []
    for job, cached in zip(batch["jobs"], batch["reuse"]):
        current = check_route(root, state["change"])
        require(current["state_id"] == state["state_id"], "Module changed between groups")
        if not cached and not args.fresh:
            io.journal(task, "QM-TRY | " + job["key"] + " | " + ",".join(t["task"] for t in job["targets"]))
        launch = dict(job, flags=job["flags"] + extras.get(tuple(job["flags"]), []))
        item = cached or measure(state, launch, batch["command"], args.timeout)
        receipt = recheck(state, job, item)
        evidence.append(item)
        stats.append(dict(id=item["id"], tasks=[t["task"] for t in job["targets"]],
                          cached=bool(cached), seconds={} if cached else receipt["seconds"]))
        if args.progress:
            count = sum(len(row["tasks"]) for row in stats)
            print(f"[5/8] Мутации | групп {len(stats)}/{len(batch['jobs'])} | целей {count} | "
                  f"прошло {time.monotonic()-start:.1f} с | исходник восстановлен", file=sys.stderr, flush=True)
        if (len(evidence) < len(batch["jobs"]) and not cached
                and job["level"] == "unit" and job["reuse"] != "never"):
            latest = check_route(root, state["change"])
            require(latest["state_id"] == state["state_id"] and context(latest, spec)["token"] == batch["token"],
                    "Inputs changed before checkpoint")
            part = dict(evidence=item, tasks=stats[-1]["tasks"])
            io.put(io.folder(task, "mutation-backup", item["id"]) / "checkpoint.json", part)
            io.journal(task, "QM-PART | " + item["id"] + " | " + io.key(part))
    latest = check_route(root, state["change"])
    require(latest["state_id"] == state["state_id"] and context(latest, spec)["token"] == batch["token"],
            "Batch inputs changed")
    result = dict(id=run.name, token=batch["token"], plan=io.key(spec), evidence=evidence,
                  begin=begin, runtime=batch["runtime"],
                  files=state["files_id"], contract=state["plan_id"],
                  lines={t["task"]: batch["tasks"][t["task"]]["index"]
                         for job in batch["jobs"] for t in job["targets"]},
                  saved_by_grouping=3 * (batch["original_groups"] - len(batch["jobs"])),
                  metrics=stats, launches=3 * batch["reuse"].count(None), config_launches=2 * len(extras),
                  elapsed=round(time.monotonic() - start, 4))
    io.put(run / "result.json", result)
    io.journal(task, "QM-RUN | " + run.name + " | " + io.key(result))
    return dict(status="needs_assessment", run=run.name, assessment=str(run / "assessment.json"),
                launches=result["launches"], config_launches=result["config_launches"],
                elapsed=result["elapsed"], groups=stats)


def assess(state, run, args):
    root, task = Path(state["module"]), Path(state["task"])
    spec = io.load(run / "plan.json")
    result = io.load(run / "result.json")
    log = io.file(task / "mutations.md").read_text(encoding="utf-8").splitlines()
    require(result["begin"] == Path(state["reports"]["begin"]["path"]).name,
            "The original approval is no longer current")
    require(io.latest_run(task, result["begin"]) == run.name, "Superseded batch")
    require(io.required_tasks(task, result["begin"]) <= result["lines"].keys(), "Incomplete batch")
    require(result["id"] == run.name and io.key(spec) == result["plan"]
            and "QM-RUN | " + run.name + " | " + io.key(result) in log, "Run receipt mismatch")
    batch = context(state, spec)
    require(batch["token"] == result["token"] and len(result["evidence"]) == len(batch["jobs"]),
            "Recheck the current versions and run a new batch")
    ids = set()
    for job, item in zip(batch["jobs"], result["evidence"]):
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
        path = io.file(Path(current["directory"]) / "tasks.md")
        raw = path.read_bytes()
        rows = raw.decode("utf-8").splitlines(keepends=True)
        for label in ids:
            row = batch["tasks"][label]
            index, column = row["index"], row["column"]
            line = rows[index]
            require(TASK.match(line) and TASK.match(line)[4] == label, "Task moved")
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
    after = task_map(Path(state["directory"]) / "tasks.md")
    require(all(after[label]["done"] for label in ids), "Tasks not checked")
    return dict(status="accepted", run=run.name, tasks=sorted(ids), launches=result["launches"])


def suite_evidence(root, args):
    """Run one approved full suite with the same additional Circus 27 observations."""
    state = check_route(root, args.change)
    level = args.suite_evidence
    flags = jest_flags(root, "int" if level == "integration" else level)
    command = io.executable(root)
    flags += legacy.configuration(io, command, root, flags, args.timeout)
    task = Path(state["task"])
    folder = io.folder(task, "suite-runs", uuid.uuid4().hex, create=True)
    path = folder / (level + ".json")
    code, seconds = io.timed_process([*command, *flags, "--json", "--outputFile=" + str(path)],
                                     root, folder / "jest.log", args.timeout)
    require(code == 0, "Full suite failed. Inspect " + str(folder))
    data = io.load(path)
    require(data.get("success") is True and data.get("testResults"), "No successful suite")
    artifacts = {path.name:io.digest_file(io.file(path))}
    for suite in data["testResults"]:
        prefix = path.name + "." + io.sha(suite["name"].encode())
        names = [prefix + ".circus.json", prefix + ".assertions.json"]
        legacy.merge(require, suite, *(io.load(folder / name) for name in names))
        for name in names:
            artifacts[name] = io.digest_file(io.file(folder / name))
    require(all(row.get("invocations") == 1
            for suite in data["testResults"] for row in suite["assertionResults"]),
            "Invalid execution count")
    io.put(folder / "measurements.json", dict(level=level, artifacts=artifacts, version=1))
    return dict(status="measured", level=level, path=path.relative_to(task).as_posix(), seconds=seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--progress", action="store_true", help="print verified group progress to stderr")
    parser.add_argument("--timeout", type=int, default=120, help="seconds per Jest invocation")
    parser.add_argument("--fresh", action="store_true", help="ignore previous evidence")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="inspect local Jest without running it")
    mode.add_argument("--suite-evidence", choices=("unit", "integration"), help="measure one full Jest 27 suite")
    mode.add_argument("--execute", metavar="PREVIEW", help="run the approved preview")
    mode.add_argument("--check", metavar="RUN", help="verify saved evidence without writing")
    mode.add_argument("--accept", metavar="RUN", help="apply reviewed assessment to tasks.md")
    mode.add_argument("--recover", metavar="ID", help="restore only the exact pending mutation")
    args = parser.parse_args()
    require(0 < args.timeout <= 3600, "Invalid timeout")
    root = Path.cwd().resolve()
    if args.probe:
        io.executable(root)
        version = io.load(io.child(root, "node_modules/jest/package.json"))["version"]
        levels = {}
        for level in ("unit", "int"):
            try:
                jest_flags(root, level)
                levels[level] = "circus27" if version == "27.5.1" else "native-check-required"
            except (ValueError, KeyError, TypeError, OSError):
                levels[level] = "individual"
        return dict(version=version, candidates=levels, executed=False)
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, io.interrupted)
    with io.locked(root):
        if args.suite_evidence:
            return suite_evidence(root, args)
        if args.recover or args.check:
            state = handoff.inspect(root, args.change)
            if args.recover:
                require(unfinished(Path(state["task"])), "No active mutation")
                return io.recover(state, args.recover)
        else:
            state = check_route(root, args.change)
        task = Path(state["task"])
        if args.accept or args.check:
            return assess(state, io.folder(task, "mutation-runs", args.accept or args.check), args)
        spec = io.load(task / "mutation-plan.json")
        batch = prepare(state, spec, args.fresh)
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
