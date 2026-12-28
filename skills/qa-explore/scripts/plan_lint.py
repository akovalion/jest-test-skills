"""Check OpenSpec task links before Apply. No project execution or test files required."""
import argparse
import fnmatch
import importlib.util
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
if "handoff" not in globals():  # Direct CLI or standalone import outside handoff.helper().
    source = Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py"
    if source.resolve() != source or not source.is_file():
        raise ValueError("Unexpected handoff path")
    spec = importlib.util.spec_from_file_location("handoff", source)
    handoff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handoff)
    handoff._self = handoff
runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
evidence = handoff.helper("unit-tests/scripts/verify_evidence.py")
gate = handoff.helper("unit-tests/scripts/coverage_gate.py")
norm = evidence.coverage.norm
CAP = re.compile(r"[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*)*")
NUMBER = r"\d+(?:\.\d+)*"
LABEL = re.compile(r"^\s*[-+*]\s+\[[ xX]\]\s+(" + NUMBER + r")[.)]?\s+")
OLD = re.compile(r"\bOLD-\d+\b")
ERRORS = (OSError, ValueError, RuntimeError)


def test_path(root, name):
    """Same module boundary as the runner, but the file may be planned for later."""
    path = Path(name)
    if (path.is_absolute() or path.as_posix() != name or name.startswith("-")
            or not name.isprintable() or name != norm(name) or re.search(r"[\\|:*?<>]", name)
            or not runner.TEST.search(path.name)
            or any(p in {"..", "...", "~"} or p.casefold() in handoff.pc.SKIP_DIRS | {"openspec"}
                   or handoff.pc.hidden_file(p) for p in path.parts)):
        return False
    try:
        target = handoff.local(root / path)
        if target.exists():
            runner.path_in_module(root, name)
        return all(not p.exists() or p.is_dir() for p in target.parents if root in p.parents)
    except ERRORS:
        return False


def task_rows(root, path, issues):
    lines = runner.io.file(path).read_text(encoding="utf-8").splitlines()
    try:
        evidence._task_rows(path)  # Reject hidden tasks and headings just as Verify does.
    except ValueError as error:
        issues.append(f"tasks.md - {error}")
    cap, level = None, None
    ids, keys, levels, expected, references = {}, {}, {}, {}, {}
    valid_paths = {}
    headers = set()
    auxiliary = 0
    for n, line in enumerate(lines, 1):
        here = f"tasks.md:{n}"
        if "[QA-DRAFT]" in line:
            issues.append(f"{here} - дополни проверку THEN и способ выявления поломки")
        if re.match(r"^\s*##(?:\s|$)", line):
            title = runner.TITLE.fullmatch(line) if line.startswith("## ") else None
            cap = None
            if title:
                cap = title[2].strip("`")
                level = "unit" if title[1].casefold() in ("unit", "модульные тесты") else "int"
                if not CAP.fullmatch(cap):
                    issues.append(f"{here} - неверное имя возможности")
                    cap = None
                elif (cap, level) in headers:
                    issues.append(f"{here} - повтор раздела {cap} {level}")
                else:
                    headers.add((cap, level))
            continue
        if not re.match(r"^\s*[-+*]\s+\[[ xX]\]", line):
            if re.match(r"^\s*(?:[-+*]\s*)?(?:\[[^\]]*\]\s*)?(?:" + NUMBER + r"[.)]?\s+)?«[^»]+» / «", line):
                issues.append(f"{here} - проверь флажок и номер задачи")
            continue
        label = LABEL.match(line)
        match = runner.TASK.match(line)
        if label:
            if label[1] in ids:
                issues.append(f"{here} - повтор номера {label[1]} из строки {ids[label[1]]}")
            ids[label[1]] = n
            for old in OLD.findall(line[match.end():] if match else line):
                refs = references.setdefault(old, set())
                if label[1] in refs:
                    issues.append(f"{here} - повтор связи {old} -> {label[1]}")
                refs.add(label[1])
        pair = re.search(r"«([^»]+)»\s*/\s*«([^»]+)»", line)
        if not cap:
            if pair and (not label or pair.start() == label.end()):
                issues.append(f"{here} - укажи уровень и возможность в заголовке")
            else:
                auxiliary += 1
            continue
        if not match:
            issues.append(f"{here} - нужен номер, «требование» / «сценарий» - `путь теста`")
        if not pair:
            continue
        # Preserve the identity of a malformed task to avoid reporting it twice as missing.
        key = cap, norm(pair[1]), norm(pair[2])
        if key in keys:
            issues.append(f"{here} - повтор сценария из строки {keys[key]}")
        keys[key] = n
        if match:
            filename = match[7]
            if key[1:] != (match[5], match[6]):
                issues.append(f"{here} - проверь пробелы и написание названий")
            if filename not in valid_paths:
                valid_paths[filename] = test_path(root, filename)
            if not valid_paths[filename]:
                issues.append(f"{here} - проверь относительный путь к файлу теста")
            if levels.setdefault(filename, level) != level:
                issues.append(f"{here} - один файл указан на двух уровнях")
            expected[match[4]] = (n - 1, level, cap, match[5], match[6], filename)
    try:
        rows = runner.task_map(path, errors=[])
        actual = {k: (v["index"], v["level"], *v["ancestors"], v["title"], v["file"])
                  for k, v in rows.items()}
        for key in sorted(expected.keys() | actual.keys()):
            if expected.get(key) != actual.get(key):
                issues.append(f"tasks.md - исполнитель иначе распознал задачу {key}")
    except ValueError as error:
        issues.append(f"tasks.md - {error}")
    for old, labels in references.items():
        if labels.isdisjoint(expected):
            issues.append(f"{old} - замена должна ссылаться на сценарий, одной служебной задачи недостаточно")
    return keys, {cap for cap, _ in headers}, len(expected), auxiliary, references


def legacy(design, references, issues):
    sections = re.findall(r"(?ms)^## Existing Tests[ \t]*\n(.*?)(?=^##? |\Z)", design)
    if len(sections) != 1 or not sections[0].strip():
        issues.append("design.md - нужен один непустой раздел Existing Tests")
        return
    links = set()
    for old, number in re.findall(r"\b(OLD-\d+)\s*->\s*(" + NUMBER + r")\b", sections[0]):
        if (old, number) in links:
            issues.append(f"design.md - повтор связи {old} -> {number}")
        links.add((old, number))
        if number not in references.get(old, set()):
            issues.append(f"design.md - задача {number} не ссылается на {old}")
    for old, numbers in references.items():
        for number in sorted(numbers):
            if (old, number) not in links:
                issues.append(f"tasks.md - нет {old} -> {number} в Existing Tests")


def catalog(root, folder, design, keys, headers, issues, warnings, *, skeleton=None):
    """Use Verify's source parser and selection rules. Never include unrelated main specs."""
    skip = handoff.pc.skip_specs(folder)
    delta = handoff.local(folder / "specs")
    files = sorted(delta.rglob("spec.md")) if not skip and delta.is_dir() else []
    if skip and delta.is_dir() and any(p.is_symlink() or p.is_file() for p in delta.rglob("*")):
        issues.append("При skip_specs не должно быть дельт")
    if not skip and not files:
        issues.append("Не найдены дельты OpenSpec")
    excluded, covered, cases = set(), set(), set()

    def add(path, cap, main):
        rel = path.relative_to(root)
        try:
            if not CAP.fullmatch(cap):
                raise ValueError("Проверь имя возможности")
            body = runner.io.file(path).read_text(encoding="utf-8")
            for row in evidence.scan(body, cap, main, excluded):
                key = tuple(row)
                if key in cases:
                    issues.append(f"{rel} - повтор сценария " + " / ".join(row))
                cases.add(key)
                if skeleton is not None:
                    skeleton.append(key)
            records, renames = handoff.pc.parse_source(body.removeprefix("\ufeff"), main)
            if not main and not (root / "openspec/specs" / cap / "spec.md").is_file():
                purpose = re.search(r"(?ms)^## Purpose[ \t]*\n(.*?)(?=^##? |\Z)", body)
                if not purpose or len(purpose[1].strip()) < 50:
                    warnings.append(f"{rel} - проверь Purpose до переноса новой возможности")
            if not records and not renames:
                issues.append(f"{rel} - нет требований OpenSpec")
            for (operation, requirement), (description, scenarios) in records.items():
                if not main and len("\n".join(description)) > 500:
                    issues.append(f"{rel} - описание {requirement} длиннее 500 символов")
                if operation != "REMOVED" and not scenarios:
                    issues.append(f"{rel} - нет сценариев у требования {requirement}")
            for direction, name in renames:
                if direction == "TO" and ("MODIFIED", name) not in records:
                    issues.append(f"{rel} - нет MODIFIED после переименования в {name}")
        except ERRORS as error:
            issues.append(f"{rel} - {error}")

    for path in files:
        cap = path.parent.relative_to(delta).as_posix()
        if skeleton is not None and cap not in headers:
            continue
        covered.add(cap)
        add(path, cap, False)
    excluded.update(key[:2] for key in cases)
    bases = [s.strip() for s in re.findall(r"(?m)^base-spec:[ \t]*(.*)$", design)]
    if len(set(bases)) != len(bases):
        issues.append("design.md - повтор base-spec")
    if bases:
        selected = set(bases)
    else:
        # Older plans select main specs by task headings and unchanged requirements.
        selected = headers - covered
        selected.update(c for c, r, _ in keys if (c, r) not in excluded)
    if skip and not selected:
        issues.append("Укажи основные возможности для skip_specs")
    for cap in sorted(selected):
        if skeleton is not None and cap not in headers:
            continue
        if not CAP.fullmatch(cap):
            issues.append("design.md - неверное имя в base-spec")
            continue
        add(root / "openspec/specs" / cap / "spec.md", cap, True)
    if not cases:
        issues.append("В выбранных спецификациях нет сценариев")
    if skeleton is not None:
        return
    for key in sorted(cases - keys.keys()):
        # Compare the complete catalog even when individual scaffolds selected only one capability.
        issues.append("Нет задачи - " + " / ".join(key))
    for key in sorted(keys.keys() - cases):
        issues.append(f"tasks.md:{keys[key]} - нет сценария " + " / ".join(key))
    return len(cases), sorted(selected)


def policy_diff(old, new):
    """Negative Jest limits count allowed misses. Changing units is incomparable."""
    if old.keys() != new.keys():
        return {"coverage-policy": [old, new]}, True
    changes, decision = {}, False
    for scope in sorted(old):
        before, after = old[scope], new[scope]
        a, b = set(before["files"]), set(after["files"])
        if a != b:
            changes[scope + ".files"] = [sorted(a), sorted(b)]
            decision |= bool(a - b)
        for field in ("goals", "baseline"):
            for metric in gate.KEYS:
                was, now = before[field].get(metric), after[field].get(metric)
                if was == now:
                    continue
                changes[f"{scope}.{field}.{metric}"] = [was, now]
                decision |= was is not None and (now is None or now < was or (was < 0) != (now < 0))
    return changes, decision


def policy_reference(state, history, before, original):
    """Prefer the last independent approval, including across intervening changes verdicts."""
    task = Path(state["task"])
    rel = handoff.pc.scope(state["change"]) + "design.md"
    if history is None:
        latest = state["reports"].get("plan")
        history = []
        if latest and latest.get("confirmed") and latest["result"] == "ok":
            history = [(None, Path(latest["path"]))]
        elif latest:
            timeline = {}
            handoff.reports(task, timeline)
            history = timeline.get("plan", [])
    approved = pending = None
    if history:
        review = handoff.helper("test-review/scripts/review_scope.py")
        for _, path in reversed(history):
            body = review.read(path)
            if not body.startswith("ok\n"):
                # Until the first approval, do not erase a proposed reduction by
                # fixing an unrelated review finding and taking a new snapshot.
                if pending is None:
                    prior = review.receipt(path, body)
                    if prior and prior.get("coverage_policy"):
                        pending = prior.get("coverage_pending") or dict(
                            source=path.name, policy=prior["coverage_policy"])
                continue
            proof = review.receipt(path, body)
            if not proof or proof.get("result") != "ok" or proof.get("open") or not proof.get("plan_valid"):
                continue
            if proof.get("coverage_policy"):
                return dict(source=path.name, policy=proof["coverage_policy"])
            # Older receipts pinned design.md but did not contain the numbers.
            approved = proof["fixed"][rel]
            if approved == handoff.pc.digest(Path(state["module"]) / rel):
                return None
            break
    if not approved:
        # A second Update may already have taken a snapshot of the lowered values.
        # Only the exceptional pre-review reduction needs an immutable original.
        origin = handoff.local(task / "coverage-origin.json")
        if origin.exists():
            saved = runner.io.load(origin)
            if saved.get("module") != state["module"] or saved.get("change") != state["change"]:
                raise ValueError("Check original coverage source for this module")
            return saved["reference"]
        if pending:
            return pending
    unknown = bool(approved)
    for snapshot, source in ((original, "begin"), (before, "snapshot")):
        if not snapshot or rel not in snapshot["files"]:
            continue
        checksum = snapshot["files"][rel]
        if approved and checksum != approved:
            continue
        if rel not in snapshot.get("coverage_policies", {}):
            unknown |= checksum != handoff.pc.digest(Path(state["module"]) / rel)
            continue
        raw = snapshot["coverage_policies"][rel]
        if not raw and not approved:
            continue
        try:
            # A former source may have disappeared. Do not validate its path against today's tree.
            previous = gate.read_policy(raw)
            for row in previous.values():
                gate.limits(row["goals"], False)
                gate.limits(row["baseline"], True)
                if not isinstance(row["files"], list) or not all(isinstance(s, str) for s in row["files"]):
                    raise ValueError("Invalid old coverage files")
            return dict(source=source, policy=previous, design=checksum, recovered=bool(approved))
        except (ValueError, KeyError, TypeError):
            unknown = True
    if before is None:
        # Carry a pre-edit comparison into review via the existing successful stage record.
        start = state["reports"].get("begin")
        records = [task / "stage-times" / (stage + "-" + state["plan_id"] + ".json")
                   for stage in ("update", "propose")]
        if start:
            records.insert(0, handoff.update_path(task, state["state_id"], start))
        for path in records:
            if handoff.local(path).is_file():
                note = runner.io.load(path)
                ref = note.get("coverage_reference")
                if ref and note.get("plan") == state["plan_id"] and (not approved or ref.get("design") == approved):
                    return ref
    return dict(source="legacy", policy=None) if unknown else None


def compare_policy(design, reference, policy, result, issues, *, stage_note=None):
    if not reference:
        return
    previous = reference["policy"]
    if previous is None:
        changes, required = {"coverage-policy": ["legacy", policy]}, True
    elif policy is None:
        changes, required = {"coverage-policy": [previous, None]}, True
    else:
        changes, required = policy_diff(previous, policy)
    if not changes:
        return
    result.update(coverage_from=reference["source"], coverage_changes=changes)
    if (required and stage_note is not None and reference["source"] in ("snapshot", "legacy")
            and not reference.get("recovered")):
        stage_note["coverage_origin"] = reference
    if not required or policy is None:
        return
    entries = [line.partition(":")[2] for line in design.splitlines()
               if line.strip().startswith("coverage-decision:")]
    decision = json.loads(entries[0], object_pairs_hook=gate.unique) if len(entries) == 1 else None
    if (not isinstance(decision, dict) or set(decision) != {"changes", "source", "reason"}
            or json.dumps(decision["changes"], sort_keys=True) != json.dumps(changes, sort_keys=True)
            or not all(isinstance(decision[k], str) and len(decision[k].strip()) >= n
                       and decision[k].strip().casefold() not in ("...", "нет", "уточнить", "tbd", "n/a")
                       and any(c.isalnum() for c in decision[k])
                       for k, n in (("source", 3), ("reason", 8)))):
        details = []
        for key, (was, now) in changes.items():
            if key == "coverage-policy":
                was = sorted(was) if isinstance(was, dict) else was
                now = sorted(now)
            details.append(f"{key} {was if was is not None else 'нет'} -> {now if now is not None else 'нет'}")
        issues.append("design.md - coverage-policy - " + ", ".join(details) +
                      ". Верни прежние условия или укажи решение владельца coverage-decision "
                      "с источником source, причиной reason и точными changes из coverage_changes")
        return
    result["coverage_decision"] = dict(id=handoff.fingerprint([reference, policy, decision]),
                                       source=decision["source"], reason=decision["reason"])
    result["warnings"].append("До согласования плана рецензент должен независимо проверить решение по покрытию.")


def source_groups(root, design, policy, issues):
    """Select by mask, compare with the whole directory minus explicit exceptions."""
    found, catalogues = [], {}
    layout = handoff.helper("qa-explore/scripts/layout.py")
    for line in design.splitlines():
        if not line.strip().startswith("qa-files:"):
            continue
        try:
            row = json.loads(line.partition(":")[2], object_pairs_hook=runner.io.unique)
            runner.io.require(isinstance(row, dict) and set(row) == {"directory","pattern","exclude","scopes"},
                              "Use directory, pattern, exclude and scopes")
            name, pattern = row["directory"], row["pattern"]
            directory = layout.location(root, name, handoff.pc, runner.io, True)
            runner.io.require(directory.is_dir() and isinstance(pattern, str) and pattern and "/" not in pattern
                              and isinstance(row["exclude"], list) and isinstance(row["scopes"], list)
                              and all(isinstance(s, str) for s in row["exclude"])
                              and row["scopes"] and all(isinstance(scope, str) and scope in policy for scope in row["scopes"]),
                              "Expected a local directory, filename pattern, exclusions and known scopes")
            if name not in catalogues:
                items = set()
                for path in directory.iterdir():
                    runner.io.require(not path.is_symlink(), "Check linked member in " + name)
                    if path.is_file() and not handoff.pc.hidden_file(path.name):
                        items.add(path.name)
                catalogues[name] = items
            all_files = catalogues[name]
            exclude = set(row["exclude"])
            runner.io.require(exclude <= all_files and len(exclude) == len(row["exclude"]), "Check exclusions")
            expected = all_files - exclude
            actual = {f for f in all_files if fnmatch.fnmatchcase(f, pattern)}
            missing, extra = sorted(expected-actual), sorted(actual-expected)
            if missing or extra or not expected:
                issues.append(f"{name} - expected {len(expected)}, selected {len(actual)}, missing {missing}, extra {extra}")
            for scope in row["scopes"]:
                outside = sorted({name+"/"+k for k in expected} - set(policy[scope]["files"]))
                if outside:
                    issues.append(f"{scope} - missing from coverage-policy {outside}")
            found.append(dict(directory=name, count=len(actual), missing=missing, extra=extra,
                              files=sorted(name+"/"+k for k in expected),
                              outside_group={scope:sorted(set(policy[scope]["files"]) -
                                  {name+"/"+k for k in expected}) for scope in row["scopes"]}))
        except ERRORS as error:
            issues.append("qa-files - " + str(error))
    return found


def target_checks(root, folder, design, policy, result, issues):
    delivery = handoff.helper("qa-explore/scripts/delivery.py")
    declaration = delivery.declaration(design, runner.io)
    if declaration:
        layout = handoff.helper("qa-explore/scripts/layout.py")
        for path in declaration["include"]:
            layout.location(root, path, handoff.pc, runner.io)
    rows = runner.task_map(folder / "tasks.md", errors=issues)
    if not declaration and (any("contract" in row or "deferred" in row for row in rows.values()) or
                            any(line.strip().startswith("qa-files:") for line in design.splitlines())):
        issues.append("Structured tasks and qa-files require qa-delivery")
    try:
        expanded = runner.targets(rows)
    except ValueError as error:
        issues.append(str(error))
        expanded = {}
    product = runner.jest_inputs(root) | {root / row["file"] for row in rows.values()}
    cached, denied, controls, risky, manual = {}, {}, [], [], []
    for label, row in rows.items():
        spec = row.get("contract")
        if row.get("invalid"):
            continue
        if not spec:
            if row.get("deferred"):
                denied[label] = row["deferred"]
            elif declaration:
                issues.append(label + " - declare qa-target or explain qa-defer")
            else:
                manual.append(label)
            continue
        name, hook = spec["source"], spec.get("hook", False)
        try:
            if (name, hook) not in cached:
                cached[name, hook] = runner.implementation(root, name, product, hook=hook).read_bytes()
            if cached[name, hook].count(spec["before"].encode()) != 1:
                issues.append(label + " - choose one unique source edit")
            scope = "combined" if "combined" in policy else "unit" if row["level"] == "unit" else "integration"
            if scope in policy and name not in policy[scope]["files"]:
                issues.append(label + " - mutation source outside " + scope + " coverage")
        except ERRORS as error:
            denied[label] = str(error)
            issues.append(label + " - replace the unsupported target or declare qa-defer. " + str(error))
        if hook or "until" in spec:
            risky.append(label)
        controls.append(label)
    hooks = [k for k, row in rows.items() if row.get("contract", {}).get("hook")]
    if hooks:
        try:
            runner.hook_settings(root, runner.io.load(root / "package.json"))
        except ERRORS as error:
            result["warnings"].append("Check declarative Jest configs before using hooks " +
                                      ", ".join(hooks) + ". Resolve or defer before execution. " + str(error))
    result["source_groups"] = source_groups(root, design, policy, issues)
    covered = {row["contract"]["source"] for row in rows.values() if row.get("contract")}
    for entry in result["source_groups"]:
        group = set(entry.pop("files"))
        entry["untargeted"] = sorted(group - covered)
        if entry["untargeted"]:
            result["warnings"].append("Check group assertions for sources without individual edits: " +
                                      ", ".join(entry["untargeted"]))
    result["targets"] = dict(checked=len(controls), cases=len(expanded), first=risky,
                             deferred=denied, legacy_manual=manual)
    if denied:
        result["warnings"].append("Open technical limitations: " + ", ".join(sorted(denied)))
    if declaration:
        result["delivery"] = declaration
        ignored = handoff.local(root / ".gitignore")
        if ignored.is_file():
            rules = [s.strip().strip("/") for s in runner.io.file(ignored).read_text(encoding="utf-8").splitlines()
                     if s.strip() and not s.lstrip().startswith(("#", "!"))]
            names = {r["file"] for r in rows.values()} | set(declaration["include"])
            hits = sorted({rule for rule in rules if any(fnmatch.fnmatchcase(part, rule)
                          for n in names for part in (n, *Path(n).parts))})
            if hits:
                result["warnings"].append("Check actual package. Possible .gitignore rules " + ", ".join(hits))


def check(root, change, *, state=None, history=None, before=None, original=None, record=None):
    issues = []
    result = dict(legacy_review="Сверь вручную исходные тесты, решения и полноту замены", warnings=[])
    try:
        root = Path(root).resolve(strict=True)
        if root == root.parent or not root.is_dir():
            raise ValueError("Укажи каталог одного модуля")
        folder = handoff.local(root / handoff.pc.scope(change))
        keys, headers, count, auxiliary, refs = task_rows(root, folder / "tasks.md", issues)
        result.update(tasks=count, auxiliary=auxiliary)
        try:
            design = runner.io.file(folder / "design.md").read_text(encoding="utf-8")
            legacy(design, refs, issues)
            layout = handoff.helper("qa-explore/scripts/layout.py")
            try:
                placement = layout.check(root, folder, design, runner, issues, result["warnings"])
                if placement is not None:
                    result["layout"] = placement
            except ERRORS as error:
                issues.append(f"design.md - test-layout - {error}")
            policy = None
            try:
                current = gate.read_policy(design, root)
                for row in current.values():
                    if any(part in handoff.pc.SKIP_DIRS or handoff.pc.hidden_file(part)
                           for name in row["files"] for part in Path(name).parts):
                        raise ValueError("Coverage source excluded from the module snapshot")
                policy = current
                empty = [name for name, row in policy.items() if not row["goals"] and not row["baseline"]]
                result["coverage"] = "discussion" if empty else "defined"
                if empty:
                    result["warnings"].append("Только discussion. Нужны цели покрытия для " + ", ".join(empty))
            except ERRORS as error:
                issues.append(f"design.md - coverage-policy - {error}")
            try:
                target_checks(root, folder, design, policy or {}, result, issues)
            except ERRORS as error:
                issues.append("Check task targets and delivery. " + str(error))
            if state:
                try:
                    ref = policy_reference(state, history, before, original)
                    compare_policy(design, ref, policy, result, issues,
                                   stage_note=record if before is not None else None)
                    if record is not None and policy:
                        if before is None:
                            record["coverage_policy"] = policy
                            if ref and result.get("coverage_changes") and (result.get("coverage_decision")
                                                                        or issues):
                                record["coverage_pending"] = ref
                        elif ref and (ref.get("recovered") or ref["source"] in ("begin", "snapshot", "legacy")
                                      and result.get("coverage_changes")):
                            record["coverage_reference"] = ref
                except (ValueError, KeyError, TypeError, OSError, AttributeError) as error:
                    issues.append(f"design.md - coverage-policy - {error}")
        except ERRORS as error:
            issues.append(f"design.md - {error}")
            design = ""
        scenarios, bases = catalog(root, folder, design, keys, headers, issues, result["warnings"])
        result.update(scenarios=scenarios, base_specs=bases)
    except ERRORS as error:
        issues.append(str(error))
    return dict(result, status="changes" if issues else "ok", issues=issues)


def skeleton(root, change, cap, level, target, section, rules=None):
    """Emit new unchecked task rows only. Never infer test level, output path or expected behaviour."""
    runner.io.require(CAP.fullmatch(cap) and section > 0 and level in ("unit", "integration")
                      and test_path(root, target) and chr(96) not in target, "Invalid section, level, capability or test path")
    folder = handoff.local(root / handoff.pc.scope(change))
    design = runner.io.file(folder / "design.md").read_text(encoding="utf-8")
    reader = handoff.helper("qa-explore/scripts/layout.py")
    layout = reader.declaration(design, runner.io)
    if layout is not None:
        base = reader.location(root, layout.get("root"), handoff.pc, runner.io, True)
        runner.io.require(base in (root / target).parents, "Outside test-layout")
    issues, rows = [], []
    catalog(root, folder, design, {}, {cap}, issues, [], skeleton=rows)
    runner.io.require(not issues, " | ".join(issues))
    selected = [(r, s) for c, r, s in rows if c == cap and (not rules or r in rules)]
    runner.io.require(selected and set(rules or []) <= {r for r, _ in selected}, "Unknown requirement or capability")
    lines = [f"## {section}. {level}: {cap}"]
    for i, (rule, case) in enumerate(selected, 1):
        runner.io.require(all(v.isprintable() and "»" not in v and "«" not in v for v in (rule, case)),
                          "Unsupported scenario heading")
        lines.append(f"- [ ] {section}.{i} «{rule}» / «{case}» - {chr(96)}{target}{chr(96)}, [QA-DRAFT]")
    return "\n".join(lines)


def scaffold(root, change, sections):
    """Plan all sections with one spec parse. The author supplies the destination and level."""
    folder = handoff.local(root / handoff.pc.scope(change))
    design = runner.io.file(folder / "design.md").read_text(encoding="utf-8")
    layout = handoff.helper("qa-explore/scripts/layout.py")
    config = layout.declaration(design, runner.io)
    base = layout.location(root, config.get("root"), handoff.pc, runner.io, True) if config else root
    groups, files, selected, numbers, links = {}, {}, {}, set(), {}
    for item in sections:
        runner.io.require(isinstance(item, dict) and {"capability","level","file","section"} <= set(item)
                          and set(item) <= {"capability","level","file","section","requirements","legacy"},
                          "Expected section, capability, level, file, optional requirements and legacy")
        cap, level, file, n = (item[k] for k in ("capability","level","file","section"))
        runner.io.require(isinstance(cap, str) and isinstance(file, str) and CAP.fullmatch(cap)
                          and level in ("unit","integration") and type(n) is int and n > 0
                          and test_path(root, file) and chr(96) not in file and base in (root/file).parents
                          and files.setdefault(file, level) == level, "Invalid destination")
        key = cap, level
        if key not in groups:
            runner.io.require(n not in numbers, "Duplicate section")
            numbers.add(n)
            groups[key] = n
        runner.io.require(groups[key] == n, "Use one section per capability and level")
        rules = item.get("requirements", [])
        runner.io.require(isinstance(rules,list) and all(isinstance(s,str) and s for s in rules), "Bad requirements")
        for rule in rules or [None]:
            token = cap, rule
            runner.io.require(token not in selected, "Ambiguous routing")
            selected[token] = key, file
        legacy_rows = item.get("legacy", [])
        runner.io.require(isinstance(legacy_rows, list), "Expected a list of legacy bindings")
        for record in legacy_rows:
            runner.io.require(isinstance(record, list) and len(record) == 3
                              and all(isinstance(v, str) and v for v in record), "Invalid legacy triple")
            rule, title, old = record
            token = cap, rule, title
            runner.io.require(re.fullmatch(r"OLD-\d+",old) and token not in links, "Invalid legacy link")
            links[token] = (old, key, file)
    issues, rows = [], []
    catalog(root, folder, design, {}, {c for c, _ in groups}, issues, [], skeleton=rows)
    runner.io.require(not issues, " | ".join(issues))
    result, consumed = {}, set()
    for c, r, title in rows:
        token = (c,r) if (c,r) in selected else (c,None)
        runner.io.require(token in selected, "Unassigned requirement " + r)
        consumed.add(token)
        key, file = selected[token]
        old, linked_key, linked_path = links.pop((c,r,title), ("",key,file))
        runner.io.require((linked_key,linked_path) == (key,file), "Legacy link in wrong section")
        group = result.setdefault(key, [])
        runner.io.require(all(v.isprintable() and "«" not in v and "»" not in v for v in (r,title)), "Check headings")
        group.append(f"- [ ] {groups[key]}.{len(group)+1} «{r}» / «{title}» - {chr(96)}{file}{chr(96)}, "
                     + (old+" " if old else "") + "[QA-DRAFT]")
    runner.io.require(consumed == set(selected) and result and not links, "Unused routing or legacy link")
    return "\n".join(f"## {groups[key]}. {key[1]}: {key[0]}\n" + "\n".join(result[key])
                     for key in sorted(result,key=groups.get))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", type=Path, default=Path.cwd())
    parser.add_argument("--change", required=True)
    parser.add_argument("--skeleton", action="store_true", help="Print one new task section, never write files")
    parser.add_argument("--sections", help="JSON array of new task sections, read-only")
    parser.add_argument("--capability")
    parser.add_argument("--level", choices=("unit", "integration"))
    parser.add_argument("--file")
    parser.add_argument("--section", type=int)
    parser.add_argument("--requirement", action="append")
    args = parser.parse_args()
    root = args.module.resolve()
    try:
        if args.sections:
            data = json.loads(args.sections, object_pairs_hook=runner.io.unique)
            runner.io.require(isinstance(data, list) and data and not args.skeleton, "Use a nonempty section list")
            print(scaffold(root, args.change, data))
            sys.exit(0)
        if args.skeleton:
            if not all((args.capability, args.level, args.file, args.section)):
                parser.error("--skeleton requires --capability, --level, --file and --section")
            print(skeleton(root, args.change, args.capability, args.level, args.file, args.section, args.requirement))
            sys.exit(0)
        timeline = {}
        state = handoff.inspect(root, args.change, history=timeline)
        result = check(root, args.change, state=state if "plan_id" in state else None, history=timeline.get("plan", []))
    except ERRORS as error:
        result = dict(status="changes", issues=[str(error)])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(int(result["status"] != "ok"))
