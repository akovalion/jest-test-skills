"""Plan an independent manual review, then publish only a complete draft for that snapshot."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True

if "handoff" not in globals():  # Direct CLI or standalone import outside handoff.helper().
    source = Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py"
    if source.resolve() != source or not source.is_file():
        raise ValueError("Unexpected handoff path")
    spec = importlib.util.spec_from_file_location("handoff", source)
    handoff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handoff)
    handoff._self = handoff
AXES = {
    "plan": ("sources", "operations", "boundaries", "links", "legacy", "mutations"),
    "tests": ("coverage", "assertions", "isolation", "mutations", "legacy", "runs"),
}

MARK = "qa-proof: "
PLAN_CATEGORIES = ("plan_fixes", "team_decision", "evidence")
CATEGORIES = ("test_fixes", *PLAN_CATEGORIES)


def owners(role, categories):
    """Derive recipients from the category, never from a finding's wording or ID."""
    author = "Автор плана (qa-update)" if role == "plan" else "Автор реализации (qa-apply)"
    labels = {"plan_fixes": "Автор плана (qa-update)", "test_fixes": "Автор тестов (qa-apply)",
              "team_decision": "Владелец требования или команда", "evidence": author,
              "unclassified": "Рецензент (уточнить категорию)"}
    return {key: labels[key] for key, ids in categories.items() if ids}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read(path):
    return handoff.local(path).read_text(encoding="utf-8")


def task_outline(path):
    """Only a scenario's explanation is a candidate for a local plan edit."""
    rows = []
    for line in read(path).splitlines():
        identity = re.match(r"^\s*[-*+]\s+\[[ xX]\]\s+\d+(?:\.\d+)*[.)]?\s+"
                            r"«[^»]+» / «[^»]+» (?:-|в) `[^`]+`", line)
        if identity:
            links = re.findall(r"\b(?:OLD|OQ)-\d+\b|`[^`]+`", line[identity.end():])
            rows.append([identity[0], links, line.partition("qa-target:")[2]])
        else:
            rows.append(line)
    return digest(rows)


def groups(data):
    """Keep old finding IDs visible without guessing who owns them."""
    opened = data.get("open", {})
    result = {key: [] for key in (*CATEGORIES, "unclassified")}
    if "categories" not in data:
        result["unclassified"] = sorted(opened)
        return result
    result = data["categories"]
    require(isinstance(result, dict) and set(result) == {*CATEGORIES, "unclassified"}
            and all(isinstance(ids, list) for ids in result.values())
            and sorted(item for ids in result.values() for item in ids) == sorted(opened),
            "Категории не совпадают с открытыми ID")
    return result


def receipt(path, body=None):
    if body is None:
        body = read(path)
    tail = body.splitlines()[-1]
    if MARK not in body:
        return None
    require(body.count(MARK) == 1 and tail.startswith(MARK) and body.endswith(tail + "\n"),
            "Damaged review receipt")
    data = json.loads(tail[len(MARK):])
    require(data.pop("hash") == digest([path.name, body[:body.rindex(MARK)], data]),
            "Review receipt changed")
    groups(data)
    return data


def different(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def reviewed_inputs(proof):
    return {k: v for k, v in proof["fixed"].items()
            if k in ("/T/inputs.md", "/T/answers.md", "/T/oq-pending.md")}


def inputs_for(task):
    return {"/T/" + name: handoff.pc.digest(task / name)
            for name in ("inputs.md", "answers.md", "oq-pending.md") if handoff.local(task / name).exists()}


def unique_fields(pairs):
    row = dict(pairs)
    require(len(pairs) == len(row), "Duplicate JSON key")
    return row


def journals_for(task):
    """Keep factual notes, including legacy ticket/Received records. Ignore only the resume marker."""
    paths = [task / "mutations.md"]
    manual = handoff.local(task / "mutation-individual")
    if manual.exists():
        for folder in manual.iterdir():
            if handoff.local(folder).is_dir():
                paths.extend(folder.glob("*.json"))
    hashes = {path.relative_to(task).as_posix(): handoff.pc.digest(path) for path in paths
              if handoff.local(path).exists()}
    draft = handoff.local(task / "mutation-plan.json")
    if draft.exists():
        # Ignore formatting in the editable draft only. Run receipts and raw evidence stay byte-bound.
        plan = json.loads(read(draft), object_pairs_hook=unique_fields)
        hashes[draft.name] = digest(plan)
    progress = handoff.local(task / "progress.md")
    if progress.exists():
        lines = read(progress).split("\n")
        notes = "\n".join(line for line in lines if not re.match(r"^qa-resume:(?:\s|$)", line)).strip("\n")
        if notes.strip():
            hashes["progress.md"] = hashlib.sha256(notes.encode("utf-8")).hexdigest()
    return hashes


def declares_runs(verdict, body):
    # A partial delivery may already have the full pair of runs but lack external confirmation.
    return verdict == "done" or any(line.startswith("qa-runs:") for line in body.splitlines())


def run_paths(body):
    """Read the author's one set of run paths, relative to the task directory."""
    entries = [line.partition(":")[2] for line in body.splitlines() if line.startswith("qa-runs:")]
    require(len(entries) == 1, "Supply one qa-runs entry in the completed Apply")
    paths = json.loads(entries[0], object_pairs_hook=unique_fields)
    require(isinstance(paths, dict) and set(paths) == {"unit", "integration", "lists", "coverage_dir"}
            and isinstance(paths["lists"], list) and len(paths["lists"]) == 2, "Check qa-runs format")
    names = [paths["unit"], paths["integration"], *paths["lists"], paths["coverage_dir"]]
    require(all(isinstance(n, str) and n.isprintable() and n not in ("", ".") and not Path(n).is_absolute()
                and ".." not in Path(n).parts and Path(n).as_posix() == n for n in names)
            and len(set(names)) == len(names), "Use distinct relative paths under T in qa-runs")
    return paths


def submission(state, mutations, runs, bindings, parts):
    """Anchor the original observations in the author's immutable numbered Apply."""
    return dict(schema=handoff.RECEIPT_VERSION, begin=state["reports"]["begin"]["digest"],
                state=state["state_id"], mutations=digest(mutations), runs=digest(runs),
                runtime=bindings["runtime"], parts=parts,
                **({"package":digest(bindings["package"])} if "package" in bindings else {}))


def check_submission(state, bindings, mutations, runs, runner, *, final=False):
    body = bindings["apply_body"]
    rows = [line.partition(":")[2] for line in body.splitlines() if line.startswith("qa-submission:")]
    require(len(rows) == 1, "Missing or duplicate Apply binding. Restore the original submission.")
    saved = handoff.helper("qa-explore/scripts/evidence.py").read(body, runner.io)
    require(saved is not None, "Missing Apply inventory. Restore the original submission.")
    saved.pop("index")
    parts = {}
    if bindings["manual"] and not bindings["runtime"]:
        if saved.get("runtime"):
            measured = runner.io.verified_runtime(Path(state["module"]), parts)
            if measured != saved["runtime"]:
                raise runner.io.RuntimeMismatch(saved.get("parts"), parts)
            bindings["runtime"] = measured
        elif final or state["reports"]["apply"]["result"] == "done":
            raise runner.io.RuntimeUnavailable("unknown")
    require(saved == submission(state, mutations, runs, bindings, parts),
            "Evidence changed since Apply. Check the original reports and mutation phases.")


def checked_lists(state, files, paths, runs, bindings, io, *, complete):
    """Compare the exact pair with the local inventory, including manual restore evidence."""
    task = Path(state["task"])
    gate = handoff.helper("unit-tests/scripts/coverage_gate.py")
    pair = [task / name for name in paths["lists"]]
    list_hashes = {}
    restored = bindings["manual"] and io.local(task / "list-proofs").is_dir()
    selection = gate.lists(Path(state["module"]), files, pair, state, list_hashes=list_hashes,
                           partial=not complete and not restored,
                           bindings=(dict(bindings, io=io, inputs=inputs_for(task)) if restored else None))
    require(selection["status"] == "ok", "Check --listTests suite membership. Missing " +
            str(selection["omitted"]))
    require(all(runs[name] == checksum for name, checksum in list_hashes.items()),
            "Jest lists changed during submission or review")
    return selection.get("proof")


def checked_runs(task, paths, *, facts=None, planned=(), counts=None, progress=None, complete=None, report_data=None):
    """Reconcile the reports by level on the same reads used for the receipt."""
    levels = ("integration", "unit")
    names = [paths["unit"], paths["integration"], *paths["lists"]]
    bound, stamps, batches, cases = {}, {}, {}, {}
    for level in ("unit", "integration"):
        report = Path(paths[level])
        if report.parts[0] == "suite-runs":
            require(len(report.parts) == 3 and report.name == level + ".json", "Wrong Jest 27 report level")
            marker = (report.parent / "measurements.json").as_posix()
            bound[marker] = paths[level]
            names.append(marker)
    if progress is not None:
        progress.update(stage="coverage", discovery=True)
    folder = paths["coverage_dir"]
    scopes = [s for s in ("combined", "integration", "unit") if handoff.local(task / folder / s).is_dir()]
    require(scopes in (["combined"], ["integration", "unit"]), "Check coverage scope in qa-runs")
    names.extend(f"{folder}/{s}/{name}" for s in scopes for name in ("config.json", "coverage-summary.json", "run.json"))
    require(len(names) == len(set(names)), "Overlapping run evidence")
    hashes = {}
    reports = {paths[level]: level for level in levels}
    reports.update({f"{folder}/{s}/run.json": "coverage-" + s for s in scopes})
    reader = handoff.helper("unit-tests/scripts/spec_coverage.py") if bound else None
    gate = handoff.helper("unit-tests/scripts/coverage_gate.py")
    reduced, observed, actual_cases = set(), {}, {}
    code_time = 0
    if complete or report_data:
        state, inventory, expected_cases = complete or report_data
        root = Path(state["module"])
        code_time = max(((root / name).lstat().st_mtime_ns for name in inventory
                         if not name.startswith("openspec/")), default=0)

    def compare_cases(name, data):
        # Compare every case and the source timestamps on the same JSON reads.
        try:
            checked = gate.check_run(data, None, code_time, (task / name).stat().st_mtime_ns, reduced=name in reduced)
            if (complete or report_data) and name in (paths["unit"], paths["integration"]):
                for suite in data["testResults"]:
                    for case in suite["assertionResults"]:
                        key = suite["name"], tuple(case["ancestorTitles"]), case["title"]
                        actual_cases[key] = actual_cases.get(key, 0) + 1
            return checked
        except (KeyError, AttributeError, TypeError, IndexError) as error:
            raise ValueError("Incomplete Jest run: " + name) from error

    if progress is not None:
        progress.pop("discovery", None)
    coverage_names = {f"{folder}/{s}/{part}" for s in scopes
                      for part in ("config.json", "coverage-summary.json", "run.json")}
    for name in names:
        if progress is not None:
            progress["stage"] = ("lists" if name in paths["lists"] else
                                 "coverage" if name in coverage_names else "runs")
        path = handoff.local(task / name)
        require(path.is_file(), "Missing qa-runs file: " + name)
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw, object_pairs_hook=unique_fields)
        if (complete or report_data) and name in coverage_names:
            observed[name] = (data, hashes[name])
        if facts is not None:
            # Only for duplicate detection. Final approval still requires exact original bytes.
            if name in coverage_names and name.endswith("/config.json"):
                # Only the checked output directory may move. Never normalize the acceptance hashes.
                target = str(task / Path(name).parent)
                def portable(options):
                    if options.get("coverageDirectory") == target:
                        return dict(options, coverageDirectory="<coverage-output>")
                    return options
                facts.append(digest(dict(data, globalConfig=portable(data["globalConfig"]),
                                         configs=[portable(c) for c in data["configs"]])))
            else:
                facts.append(digest(data))
        if name in paths["lists"]:
            require(isinstance(data, list) and data and all(isinstance(s, str) and s.strip() for s in data),
                    "A done delivery requires two nonempty Jest lists. Use partial for a missing level.")
            level = levels[paths["lists"].index(name)]
            require(len(data) == len(set(data)) and set(data) == batches[level],
                    "Jest report does not match --listTests for " + level)
        else:
            require(isinstance(data, dict) and data, "Empty or invalid qa-runs report: " + name)
            if name in reports:
                require(data.get("success") is True and data.get("wasInterrupted") is False
                        and isinstance(data.get("testResults"), list) and data["testResults"],
                        "Missing or unsuccessful Jest run: " + name)
                files = [s.get("name") if isinstance(s, dict) else None for s in data["testResults"]]
                require(all(isinstance(f, str) and f for f in files) and len(files) == len(set(files)),
                        "Missing or duplicate suite in qa-runs: " + name)
                batches[reports[name]] = set(files)
                if name in bound.values():
                    stamps[name] = data
                elif not (complete or report_data) or reports[name] in levels:
                    cases[reports[name]] = compare_cases(name, data)
            elif name in bound:
                report = bound[name]
                full = stamps.pop(report)
                reader.observations(task / report, full, hashes[report], data)
                cases[reports[report]] = compare_cases(report, full)
            elif name.endswith("/config.json") and data.get("version") == "27.5.1":
                reduced.add(str(Path(name).with_name("run.json")))
    if progress is not None:
        progress["stage"] = "runs"
    require(not batches["integration"] & batches["unit"], "Overlapping Jest suites in qa-runs")
    for file, level in planned:
        require(file in batches[level], "Wrong or missing planned " + level + " suite: " + file)
    if complete:
        require(all(actual_cases.get(case) == 1 for case in expected_cases),
                "Expected one exact planned Jest fullName with the correct ancestors and file")
    if progress is not None:
        progress["stage"] = "coverage"
    for scope in (() if complete or report_data else scopes):
        expected = {**cases["integration"], **cases["unit"]} if scope == "combined" else cases[scope]
        require(cases["coverage-" + scope] == expected,
                "Coverage suites differ from qa-runs: check files and fullName for " + scope)
    if complete or report_data:
        details = {}
        try:
            result = gate.evaluate(dict(state, coverage_dir=folder), inventory, code_time,
                                   {level:cases[level] for level in levels}, observations=observed,
                                   details=details, measure_only=not complete)
            require(not complete or result["status"] == "ok", "Coverage goals or thresholds not met for done")
            require(result["artifacts"].keys() == observed.keys(), "Unexpected coverage scope in qa-runs")
        except (KeyError, AttributeError, IndexError, TypeError) as error:
            raise ValueError("Incomplete coverage inputs in qa-runs") from error
    if report_data:
        state, inventory, view = report_data
        folder_path = Path(state["directory"])
        runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
        tasks = runner.targets(runner.task_map(folder_path / "tasks.md"))
        view["scenarios"] = len({v.get("parent", k) for k,v in tasks.items()})
        view["cases"] = len(tasks)
        view["deferred"] = sum(bool(v.get("deferred")) for v in tasks.values())
        expected_rows = {(str(Path(state["module"]) / row["file"]), tuple(row["ancestors"]), row["title"]):k
                         for k,row in tasks.items()}
        view["unmatched"] = sorted(
            label for case, label in expected_rows.items() if actual_cases.get(case) != 1
            or case[0] not in batches["integration" if tasks[label]["level"] == "int" else "unit"])
        if any("contract" in row for row in tasks.values()):
            pairs = {item[1] for item in expected_rows}
            require(all(actual_cases[key] == 1 and key in expected_rows for key in actual_cases if key[1] in pairs),
                    "Unexpected or duplicate parameterized case. Compare exact titles and files.")
            require(not any(tasks[k]["done"] for k in view["unmatched"]),
                    "A checked scenario is missing a required variant")
        view["coverage"] = {scope: details[scope]["measurements"] for scope in scopes}
    if counts is not None:
        counts.update({k: sum(map(len, cases[k].values())) for k in levels})
    return hashes


def unresolved(history):
    """A missing receipt cannot close findings or authorize a narrower pass."""
    ids = set()
    for _, path in reversed(history):
        body = read(path)
        prior = receipt(path, body)
        if prior:
            ids.update(prior["open"])
            break
        ids.update(re.findall(r"(?m)^[ \t]*open[ \t]+([a-zA-Z0-9._-]{1,64})(?=\s|$)", body))
    return sorted(ids)


def supplemental(old, data):
    """Only new evidence or a changed handoff note. Never reuse replaced run results."""
    if (not old or "delivery" not in data or old.get("result") not in ("ok", "changes")
            or old.get("mutations") != data["mutations"] or not data["mutations"]
            or old.get("files") != data["files"] or old.get("fixed") != data["fixed"]):
        return []
    journals = different(old.get("journals", {}), data["journals"])
    if set(journals) - {"progress.md"}:
        return []
    added = []
    if old.get("delivery") != data["delivery"]:
        added.append("apply")
    if old.get("runs") != data["runs"]:
        if old.get("runs") or not added:
            return []
        added.append("qa-runs")
    return added + journals


def scope(force, old, data, changed, dependencies, later, added=(), *, reasons=None):
    """Preserve first-reason priority while making every full-review barrier visible."""
    why = []
    if force:
        why.append("Запрошен полный проход")
    if not data["verified"]:
        why.append("Не подтверждены результаты прогонов или мутаций")
    if data.get("plan_valid") is False:
        why.append("Есть ошибки в связях плана. Сверь plan_check.issues")
    if not old:
        why.append("Нет предыдущего ревью с проверенной квитанцией")
    else:
        if old.get("kit") != handoff.KIT_VERSION or old.get("schema") != handoff.RECEIPT_VERSION:
            why.append("Другая или неизвестная версия комплекта. Нужно полное ревью")
        if not old.get("verified"):
            why.append("В прошлом ревью не подтверждены доказательства")
        if old.get("evidence_mode") != data["evidence_mode"]:
            why.append("Изменился способ подтверждения мутаций")
        if old.get("mode") not in ("full", "focus"):
            why.append("Неизвестен объём предыдущего ревью")
        if later:
            why.append("После ревью был другой этап проверки или сменился план")
        if "fixed" not in old:
            why.append("В прежней квитанции нет списка зависимостей")
        if dependencies or old.get("base") != data["base"]:
            why.append("Изменились зависимости или границы проверки")
        if old["files"].keys() != data["files"].keys():
            why.append("Изменился состав проверяемых файлов")
        if not added:
            if old["result"] != "changes" or not old["open"]:
                why.append("Нет открытых ID прошлого ревью со статусом changes")
            if not changed:
                why.append("Локальных правок нет. Сверь актуальность прежнего заключения")
    if reasons is not None:
        reasons.extend(why)
    if why:
        return "full", why[0]
    if added:
        return "focus", "Файлы модуля прежние. Сверь новые данные, их влияние и открытые ID"
    return "focus", "Основа прежняя. Сверь изменения с прошлого и полного ревью, открытые ID и границы влияния"


def physical_changes(old, files):
    if not old or "fixed" not in old:
        return None
    # tasks.md appears in both sets. The raw digest wins over its structural digest.
    prior = {k: v for k, v in old["fixed"].items() if not k.startswith("/")}
    prior.update(old["files"])
    return different(prior, files)


def baseline(history, old, prior_hash):
    """Read at most one extra receipt, regardless of the number of local passes."""
    if old["mode"] == "full":
        return history[-1][1], prior_hash, old
    anchor = old.get("baseline")
    # Older focus receipts immediately followed a full review.
    if anchor:
        path = next((p for _, p in reversed(history[:-1]) if p.name == anchor["name"]), None)
    else:
        path = history[-2][1] if len(history) > 1 else None
    if path:
        raw = handoff.local(path).read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        if not anchor or anchor["digest"] == checksum:
            proof = receipt(path, raw.decode("utf-8").replace("\r\n", "\n"))
            if (proof and proof.get("mode") == "full" and proof.get("verified")
                    and proof.get("kit") == handoff.KIT_VERSION and proof.get("schema") == handoff.RECEIPT_VERSION
                    and proof.get("base") == old["base"] and proof.get("files", {}).keys() == old["files"].keys()):
                return path, checksum, proof
    return None


def source_file(task, value):
    require(re.fullmatch(r"[a-f0-9]{64}", value), "Invalid review source ID")
    return handoff.local(task / "review-sources" / (value + ".txt"))


def save_sources(root, task, files, io):
    """Keep only files eligible for a later local review, once per distinct content."""
    for name, value in files.items():
        dest = source_file(task, value)
        if dest.exists():
            require(handoff.pc.digest(io.file(dest)) == value, "Damaged review source: " + name)
            continue
        raw = io.file(root / name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == value, "Review source changed: " + name)
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        with dest.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def comparison(task, current, previous, baseline_files):
    """Resolve both versions from signed file hashes. Never trust a path from a draft."""
    sources, checked = {}, {}
    for label, saved in (("prior", previous), ("full", baseline_files)):
        for name in different(current, saved):
            value = saved[name]
            if value not in checked:
                path = source_file(task, value)
                require(path.is_file() and path.stat().st_nlink == 1 and handoff.pc.digest(path) == value,
                        "Нет подтверждённого текста прошлой версии " + name)
                checked[value] = str(path)
            sources.setdefault(name, {})[label] = checked[value]
    return sources


def prepare(root, change, force=False, expect=None, *, context=None, run_facts=None, prepared=None):
    if prepared is None:
        files, timeline = {}, {}
        state = handoff.inspect(root, change, capture_files=files, history=timeline, refresh=False)
    else:
        state, files, timeline = prepared
    if context is not None:
        context.update({k: v for k, v in state.items() if k not in ("delivery", "next", "route")})
    role = state["review_mode"]
    route = state.get("route", {})
    if state.get("needs_update") or state.get("questions", {}).get("pending") or state.get("questions", {}).get("issues"):
        raise ValueError("qa-update. " + route["reason"])
    orphan = route.get("action") == "check-apply"
    if role not in AXES or (expect and expect != role) or (orphan and not (expect == "plan" and force)):
        wanted = f"Ожидался этап {expect}. " if expect else ""
        reason = route.get("reason", "Сверь модуль и активное изменение.")
        raise ValueError(f"{wanted}review_mode={role}. {reason} "
                         f"{route.get('action', '')}".strip())
    task = Path(state["task"])
    local, fixed = {}, {}
    tasks = handoff.pc.scope(state["change"]) + "tasks.md"
    for path, value in files.items():
        mutable = (path == tasks if role == "plan" else
                   re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", path) and not path.startswith("openspec/"))
        if mutable and not value.startswith("link:"):
            local[path] = value
        else:
            fixed[path] = value
    if role == "plan":
        fixed[tasks] = task_outline(root / tasks)
        policy = {}
        lint = handoff.helper("qa-explore/scripts/plan_lint.py").check(
            root, state["change"], state=state, history=timeline.get("plan", []), record=policy)
        start = state["reports"].get("begin")
        if start and not start.get("verified_start") and any(
                t[2] != b" " for t in handoff.pc.TICK.finditer((root / tasks).read_bytes())):
            lint["status"] = "changes"
            lint["issues"].append("Восстановите подтверждённое начало или откройте все задачи до нового ревью.")
    fixed.update(inputs_for(task))
    history = timeline.get(role, [])
    old = receipt(history[-1][1]) if history else None
    changed = different(old["files"], local) if old else []
    pending = sorted(old["open"]) if old else unresolved(history)
    journals, verified, evidence_mode = {}, True, "plan"
    reports = {k: v["digest"] for k, v in state["reports"].items()}
    mutations = evidence_error = runs = None
    diagnostic, counts, view = {}, {}, {}
    observations, property_checks = {}, None
    if role == "tests":
        for key in ("plan", "begin"):
            fixed["/T/" + Path(state["reports"][key]["path"]).name] = reports[key]
        journals = journals_for(task)
        progress = dict(stage="mutations")
        try:
            # Final handoff just revalidated the same proof, including the semantic assessment.
            if (not force and "verify" in state["current"] and state["reports"]["verify"]["result"] == "final"
                    and old and old.get("mutations")):
                mutations = old["mutations"]
                runs = old["runs"]
                counts = old.get("suite_counts", {})
                view = old.get("observations", {})
            else:
                runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
                bindings = {}
                reviewer = handoff.helper("test-review/scripts/property_review.py")

                def collect(directory, selected, report):
                    reviewer.capture(observations, directory, selected, report)

                mutations = runner.verified_targets(state, files=files, bindings=bindings, on_failure=collect)
                delivery = state["reports"]["apply"]
                body = bindings["apply_body"]
                view["package"] = handoff.helper("qa-explore/scripts/delivery.py").check(
                    state, body, files, runner, complete=delivery["result"] == "done")
                if view["package"]["status"] != "unknown":
                    bindings["package"] = view["package"]
                if declares_runs(delivery["result"], body):
                    progress["stage"] = "runs"
                    paths = run_paths(body)
                    runs = checked_runs(task, paths, facts=run_facts, planned=bindings["planned"],
                                        counts=counts, progress=progress, report_data=(state, files, view),
                                        complete=(state, files, bindings["expected_cases"])
                                        if delivery["result"] == "done" else None)
                    for line in body.splitlines():
                        if line.startswith("qa-list-proof:"):
                            progress["stage"] = "binding"
                            _, name, checksum = line.split()
                            gate = handoff.helper("unit-tests/scripts/coverage_gate.py")
                            pair = [(task / p, runs[p], (task / p).stat().st_mtime_ns) for p in paths["lists"]]
                            proof = gate.list_proof_path(state, pair, runner.io)
                            require(proof == task / name and runner.io.digest_file(runner.io.file(proof)) == checksum,
                                    "Check the --listTests binding from Apply")
                            runs[name] = checksum
                progress["stage"] = "binding"
                check_submission(state, bindings, mutations, runs, runner)
                if mutations.get("properties"):
                    property_checks = reviewer.prepare(state, bindings["review_rows"], observations, runner, files)
                if runs:
                    progress["stage"] = "lists"
                    current_proof = checked_lists(state, files, paths, runs, bindings, runner.io,
                                                  complete=delivery["result"] == "done")
                    declared = [line for line in body.splitlines() if line.startswith("qa-list-proof:")]
                    expected = ["qa-list-proof: " + " ".join(current_proof)] if current_proof else []
                    require(declared == expected, "Check the --listTests binding from Apply")
            progress["stage"] = "mutations"
            evidence_mode = mutations["mode"]
            require(evidence_mode != "none", "Нет отмеченных тестовых задач с доказательствами")
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError, OverflowError) as err:
            verified, evidence_mode = False, "unverified"
            evidence_error = str(err)
            components = getattr(err, "components", None)
            stage = "runtime" if components else progress["stage"]
            order = ["runtime", "mutations", "runs", "lists", "coverage", "binding"]
            pending_checks = order[order.index(progress["stage"])+1:]
            if progress.get("discovery"):
                pending_checks = ["runs", "lists", "binding"]
            if components and progress["stage"] == "mutations":
                pending_checks.insert(0, "mutations")
            diagnostic = dict(failed=stage, components=components or [], pending=pending_checks,
                              next="recheck-environment" if components else "check-" + stage)
    base = digest([str(root), state["change"], role, fixed])
    data = dict(files=local, fixed=fixed, base=base, journals=journals, verified=verified, evidence_mode=evidence_mode)
    if role == "plan":
        data.update(policy)
        data["coverage"] = lint.get("coverage")
        data["plan_valid"] = lint["status"] == "ok"
        if not data["plan_valid"]:
            data["lint_digest"] = digest(lint["issues"])
    else:
        data.update(delivery=reports["apply"], mutations=mutations, evidence_error=evidence_error, runs=runs)
        if not verified:
            inventory = handoff.helper("qa-explore/scripts/evidence.py").inspect(state, files, handoff, diagnostic)
            if inventory is not None:
                data.update(inventory=inventory, diagnostic=diagnostic)
        if verified and view:
            data["observations"] = view
    active = role == "tests" and handoff.helper("qa-apply/scripts/mutation_runner.py").unfinished(task)
    current_tests = role == "tests" and role in state["current"]
    # Reopening an unchanged, verified review only shows its existing conclusion.
    # A Verify recall removes that role from current. A new review requires a new key.
    if (not force and old and role in state["current"]
            and old.get("kit") == handoff.KIT_VERSION and old.get("schema") == handoff.RECEIPT_VERSION
            and (old.get("result") in ("changes", "limited")
                 or (verified and data.get("plan_valid", True) and old.get("result") == "ok"))
            and str(history[-1][1]) == state["reports"][role]["path"]
            and all(k in old and old[k] == v for k, v in data.items())):
        categories = groups(old)
        reference = old
        if old.get("mode") == "focus":
            prior = baseline(history, old, None)
            reference = prior[2] if prior else None
        return dict(role=role, mode="existing", report=str(history[-1][1]), result=old["result"],
                    reason="Текущая версия уже проверена. Сверь внешние факты и ограничения.",
                    categories=categories, owners=owners(role, categories), pending=pending,
                    route=handoff.resolved(state, True, diagnostic, active), evidence_mode=evidence_mode, diagnostic=diagnostic,
                    evidence_ok=verified, evidence_error=evidence_error, suite_counts=counts, observations=view,
                    changed_files=[], files_since_full=physical_changes(reference, files), dependencies=[],
                    reasons=["Входы и заключение прежние"], prior_reasons=old.get("reasons", [])), data
    dependencies = [k.lstrip("/") for k in different(old["fixed"], fixed)] if old and "fixed" in old else []
    if old:
        dependencies.extend("T/" + k for k in sorted(old.get("journals", {}).keys() - journals.keys()))
    added = supplemental(old, data)
    barriers = ("verify", "plan", "begin") if role == "tests" else ("verify", "begin", "apply", "tests")
    later = history and any(seq > history[-1][0] and not (
        added and other == "verify" and read(path).splitlines()[0] == "discussion")
        for other in barriers for seq, path in timeline.get(other, []))
    reasons = []
    mode, reason = scope(force, old, data, changed, dependencies, later, added, reasons=reasons)
    prior_hash = handoff.pc.digest(handoff.local(history[-1][1])) if history else None
    focus = {}
    try:
        anchor = baseline(history, old, prior_hash) if old and old.get("mode") in ("full", "focus") else None
    except (OSError, KeyError, ValueError, TypeError, RuntimeError):
        anchor = None
    if mode == "focus":
        if not anchor:
            mode, reason = "full", "Не подтверждено исходное полное ревью"
        else:
            path, checksum, proof = anchor
            try:
                versions = comparison(task, local, old["files"], proof["files"])
            except (OSError, ValueError, RuntimeError) as error:
                mode, reason = "full", "Сравнение версий недоступно. " + str(error)
            else:
                data["baseline"] = dict(name=path.name, digest=checksum)
                if changed and role == "tests":
                    added = [name for name, key in (("apply", "delivery"), ("qa-runs", "runs"),
                                                    ("mutations", "mutations"), ("journals", "journals"))
                             if old.get(key) != data.get(key)]
                focus = dict(full_review=str(path), since_full=different(proof["files"], local),
                             added=added, sources=versions)
    if reason not in reasons:
        reasons.append(reason)
    changes = physical_changes(old, files)
    full_changes = physical_changes(anchor[2], files) if anchor else None
    data.update(mode=mode, reason=reason, reasons=reasons, diagnostic=diagnostic,
                kit=handoff.KIT_VERSION, schema=handoff.RECEIPT_VERSION, suite_counts=counts)
    stamp = [state["next"][role], base, local, reports, pending, mode, state["questions"]]
    stamp.extend((journals, verified, reason, evidence_mode, mutations, evidence_error, runs))
    stamp.extend((prior_hash, data.get("baseline"), focus, diagnostic, reasons, full_changes, data.get("inventory")))
    if property_checks is not None and verified:
        stamp.append(digest(property_checks))
    key = digest(stamp)
    if current_tests or active:
        route = handoff.resolved(state, False, diagnostic, active)
    info = dict(key=key, mode=mode, reason=reason, route=route, evidence_ok=verified, role=role, evidence_mode=evidence_mode,
                axes=AXES[role], pending=pending, categories=groups(old or {"open": pending}),
                changed=changed, dependencies=dependencies, report=state["next"][role],
                changed_files=changes, files_since_full=full_changes, reasons=reasons, diagnostic=diagnostic,
                prior=str(history[-1][1]) if history else None, draft=str(task / ("review-" + key + ".md")), **focus)
    info["owners"] = owners(role, info["categories"])
    may_approve = (verified and data.get("plan_valid", True) and
                   view.get("package", {}).get("status") != "mismatch" and not active)
    info["draft_format"] = dict(
        name=Path(info["draft"]).name, verdicts=["changes", "limited"] + (["ok"] if may_approve else []),
        pending={label:["repeat", "closed"] for label in pending},
        new_origins=["missed", "regression", "new-fact"] if history else ["initial"],
        categories=PLAN_CATEGORIES if role == "plan" else CATEGORIES,
        axes=["axis " + axis + " | " for axis in AXES[role]])
    if role == "plan":
        info["plan_check"] = lint
    else:
        info.update(mutations=mutations, evidence_error=evidence_error, suite_counts=counts, observations=view)
        if property_checks is not None and verified:
            info["property_checks"] = property_checks
    return info, data


def submit(root, change, force, key, started, expect=None, *, wait=None):
    # One writer for the numbered chain, including different roles at the same sequence.
    io = handoff.helper("qa-apply/scripts/mutation_io.py")
    with io.locked(root):
        return submit_locked(root, change, force, key, started, expect, io, wait)


def submit_locked(root, change, force, key, started, expect, io, wait=None):
    # Read the draft before revalidating the preview. Never accept a caller-supplied path.
    located = handoff.locate(root, change)
    if not re.fullmatch(r"[a-f0-9]{64}", key) or "review_mode" in located:
        prepare(root, change, force, expect)
        raise ValueError("Invalid review key")
    draft = Path(located["task"]) / ("review-" + key + ".md")
    require(handoff.local(draft).exists(), "Нет черновика или отчёт уже сдан. Сверьте состояние без --submit.")
    raw = read(draft)
    body = raw if raw.endswith("\n") else raw + "\n"
    run_facts = []
    info, data = prepare(root, change, force, expect, run_facts=run_facts)
    require(info["route"].get("action") != "recover-mutation", "Unverified. Unresolved mutation. Restore the original first.")
    require(info["mode"] != "existing", "Review already submitted. Check the current report.")
    require(key == info["key"] and draft == Path(info["draft"]), "Review snapshot changed")
    path = Path(info["report"])
    lines = body.splitlines()
    require(lines and lines[0] in ("ok", "changes", "limited") and "independent: yes" in lines
            and MARK not in body, "Expected independent review")
    require(not any(re.search(r"\|\s*(?:<[^>]+>|\[QA-DRAFT\]|\.{3}|…|TBD|TODO)\s*$", line, re.I)
                    for line in lines), "Replace review placeholders with observed facts")
    require(info["evidence_ok"] or lines[0] != "ok", "Unverified mutation or run evidence")
    if info["evidence_mode"] in ("manual-review-required", "mixed") and lines[0] == "ok":
        manual = [line.partition(" | ")[2] for line in lines if line.startswith("manual checked | ")]
        require(len(manual) == 1, "Supply the manual mutation review evidence")
        tasks, _, fact = manual[0].partition(" | ")
        require(sorted(t.strip() for t in tasks.split(",")) == info["mutations"]["manual"]
                and len(fact.strip()) >= 8, "Use manual checked | task IDs from mutations.manual | evidence")
    if info["role"] == "tests" and lines[0] == "ok":
        require(info["observations"].get("package", {}).get("status") != "mismatch",
                "Resolve package discrepancies before approval")
        properties = (data.get("mutations") or {}).get("properties", {})
        if properties:
            require(info.get("property_checks"), "Сверь первичные факты через --full")
            reviewer = handoff.helper("test-review/scripts/property_review.py")
            reviewer.validate(lines, info["property_checks"], properties, root, data["files"],
                              handoff.helper("qa-apply/scripts/mutation_runner.py"))
    if info["role"] == "plan" and lines[0] == "ok":
        data.pop("coverage_pending", None)
        require(info["plan_check"]["status"] == "ok",
                "Нельзя принять план. " + " | ".join(info["plan_check"]["issues"]))
        decision = info["plan_check"].get("coverage_decision")
        if decision:
            decisions = [line.split(" | ", 2) for line in lines if line.startswith("coverage checked | ")]
            require(len(decisions) == 1 and len(decisions[0]) == 3 and decisions[0][1] == decision["id"]
                    and len(decisions[0][2].strip()) >= 8,
                    "Сверь источник и причину изменения порогов. Укажи coverage checked | " +
                    decision["id"] + " | результат сверки")
    axes, opened, closed, categories = set(), {}, set(), groups({})
    if info["mode"] == "focus":
        local = [line for line in lines if line.startswith("scope local | ")]
        require(len(local) == 1 and len(local[0].partition(" | ")[2].strip()) >= 8,
                "Обоснуй границы diff и сохранность поведения или выполни --full")
    for line in lines[1:]:
        line = line.strip()
        if not re.match(r"^(?:axis|open|closed)(?:\s|$)", line):
            continue
        left, _, fact = line.partition(" | ")
        require(len(fact.strip()) >= 8, "Missing evidence")
        fields = left.split()
        require(len(fields) >= 2, "Use axis NAME, open ID or closed ID before the evidence")
        kind, name, *reason = fields
        require(re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name), "Bad review ID. Use 1-64 letters A-Z, a-z, digits, dot, underscore or hyphen, e.g. R-01")
        if kind == "axis":
            require(name not in axes and not reason, "Repeated axis")
            axes.add(name)
        elif kind == "closed":
            require(name not in closed and not reason, "Repeated closure")
            closed.add(name)
        else:
            allowed = ("repeat",) if name in info["pending"] else (
                ("missed", "new-fact", "regression") if info["prior"] else ("initial",))
            require(name not in opened and reason and reason[0] in allowed, "Invalid finding origin")
            choices = CATEGORIES if info["role"] == "tests" else PLAN_CATEGORIES
            require(len(reason) == 2 and reason[1] in choices,
                    f"Для open {name} нужна одна категория из списка " + ", ".join(choices))
            categories[reason[1]].append(name)
            opened[name] = reason[0]
    require(axes == set(info["axes"]) and closed == set(info["pending"]) - opened.keys()
            and (lines[0] == "ok") == (not opened), "Missing axes or unresolved findings")
    if info["prior"] and info["diagnostic"].get("failed") == "runtime":
        prior = receipt(Path(info["prior"]))
        if prior and prior.get("diagnostic") == info["diagnostic"]:
            previous = set(groups(prior)["evidence"])
            require(not previous or previous.intersection(categories["evidence"]),
                    "Keep the unresolved runtime evidence ID with repeat until it is rechecked")
    for ids in categories.values():
        ids.sort()
    clock = handoff.timing(started, wait)
    data.update(result=lines[0], open=opened, categories=categories, closed=sorted(closed), **clock)
    if run_facts and data["verified"]:
        data["run_facts"] = "levels:" + digest(run_facts)
    if lines[0] == "changes" and data["verified"] and data.get("plan_valid", True):
        save_sources(root, path.parent, data["files"], io)
    data["hash"] = digest([path.name, body, data])
    io.promote(draft, path, raw, MARK + json.dumps(data, sort_keys=True) + "\n")
    after = handoff.inspect(root, change)
    role = info["role"]
    require(role in after["current"] and after["reports"][role]["path"] == str(path)
            and after["reports"][role]["result"] == lines[0]
            and after["state_id"] == handoff.PATTERN.fullmatch(path.name)[5]
            and (role != "tests" or journals_for(path.parent) == data["journals"])
            and all(handoff.pc.digest(handoff.local(path.parent / p)) == h for p, h in (data.get("runs") or {}).items())
            and inputs_for(path.parent) == reviewed_inputs(data),
            "Recheck the current review snapshot")
    return dict(result=lines[0], report=str(path), mode=info["mode"], reason=info["reason"],
                checkpoint=handoff.checkpoint(after, role, clock, proof=data, view=data.get("observations")),
                categories=categories, owners=owners(role, categories),
                current=after["current"], route=after["route"], **clock)


def main():
    started = int(time.time())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--change")
    parser.add_argument("--expect", choices=AXES)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--started", type=int)
    parser.add_argument("--wait", type=int, help="measured seconds waiting for the user during this review")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit")
    mode.add_argument("--history", action="store_true")
    mode.add_argument("--cases", nargs=3, metavar=("KEY", "OFFSET", "COUNT"),
                      help="Read part of a truncated property view for the same key")
    args = parser.parse_args()
    require(args.wait is None or args.submit, "--wait применяется только при сдаче --submit")
    root = Path.cwd().resolve()
    if args.history:
        require(not args.expect, "--expect применяется при подготовке и сдаче ревью")
        timeline = {}
        # A timeline is not a readiness decision. Validate the reports, not the live Jest installation.
        location = handoff.locate(root, args.change)
        if "review_mode" not in location:
            handoff.reports(Path(location["task"]), timeline)
        rows = []
        for role in AXES:
            for seq,path in timeline.get(role, []):
                data = receipt(path) or {}
                categories = groups(data)
                rows.append(dict(number=seq, role=role, categories=categories, owners=owners(role, categories),
                                 **{k:data.get(k) for k in
                                    ("mode", "reason", "reasons", "diagnostic", "result", "open", "closed", "seconds", "wait", "work")}))
        return sorted(rows, key=lambda x:x["number"])
    if args.submit:
        return submit(root, args.change, args.full, args.submit, args.started, args.expect, wait=args.wait)
    context = {}
    info, _ = prepare(root, args.change, args.full, args.expect, context=context)
    if args.cases:
        return handoff.helper("test-review/scripts/property_review.py").page(info, *args.cases)
    context["preflight"] = handoff.preflight(root, args.workspace)
    # The client may truncate the tail. Preserve the key, time and routing before the cases.
    header = {k: info[k] for k in ("key", "draft", "role", "mode", "route") if k in info}
    return dict(dict(header, started=started, handoff=context), **info)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
