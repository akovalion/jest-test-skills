"""Close an approved stage or summarise its local records. Never runs the module."""
import argparse
import importlib.util
import json
import math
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
io = handoff.helper("qa-apply/scripts/mutation_io.py")
require = io.require
CLOCK = "qa-time: "


timing = handoff.timing


def begin_clock(lines):
    # Keep snapshot and begin-proof as the two last lines for older readers.
    if len(lines) >= 3 and lines[-3].startswith(CLOCK):
        data = json.loads(lines[-3][len(CLOCK):])
        require(isinstance(data, dict), "Invalid begin timing")
        return data
    return {}


def delivery_clock(clock, begin, prior=None, review=None, *, pausing=False):
    """Derive continuation from records. Missing --resumed must not legitimize an old timer."""
    if clock.get("started") is None:
        return dict(clock, resumed=True) if prior else clock
    if not pausing or prior:
        boundaries = []
        if prior:
            last = io.file(Path(prior["path"])).read_text(encoding="utf-8").splitlines()[-1]
            if last.startswith(CLOCK):
                boundaries.append(json.loads(last[len(CLOCK):]).get("ended"))
        if review:
            proof = handoff.helper("test-review/scripts/review_scope.py").receipt(io.file(Path(review["path"])))
            if proof:
                boundaries.append(proof.get("ended"))
        if begin and not pausing:
            folder = io.local(Path(begin["path"]).parent / "stage-times")
            for path in folder.glob("segment-*.json"):
                segment = io.load(path)
                if (segment.get("begin") == begin["digest"] and segment.get("stage") == "apply-segment"
                        and path.name == "segment-" + handoff.helper("test-review/scripts/review_scope.py").digest(segment) + ".json"):
                    boundaries.append(segment.get("ended"))
        if boundaries or prior:
            clock = dict(clock, resumed=True)
        if any(type(end) is int and clock["started"] < end for end in boundaries):
            # A copied timer cannot tell when work resumed after a review or a pause.
            return dict({k:clock[k] for k in ("kit","schema","resumed","ended") if k in clock},
                        started=None, seconds=None, wait=None, work=None, reused_start=True)
    lines = io.file(Path(begin["path"])).read_text(encoding="utf-8").splitlines()
    boundary = begin_clock(lines).get("ended")
    if type(boundary) is not int or clock["started"] >= boundary:
        return clock
    # A wait spanning both parts cannot be allocated to just one of them.
    seconds = clock["ended"] - boundary
    return dict({k: clock[k] for k in ("kit", "schema", "resumed") if k in clock},
                started=boundary if seconds >= 0 else None, ended=clock["ended"],
                seconds=seconds if seconds >= 0 else None, wait=None, work=None, overlap=True)


def plan(state, stage, clock, snapshot=None, before=None, init=False, *, history=None):
    root, task = Path(state["module"]), Path(state["task"])
    require(before is not None and snapshot is not None, "Use --snapshot with the pre-edit snapshot in T")
    require(not state.get("needs_update") or stage == "update", "Use qa-update for a changed Apply plan")
    source = before.absolute()
    require(task in source.parents and ".." not in source.parts, "Use a snapshot inside the task directory")
    prefix = handoff.pc.scope(state["change"])
    base = io.load(source)
    reference = handoff.pc.confirmed_snapshot(base, prefix, state["questions"]) if stage == "update" else base
    resume = (stage == "propose" and state.get("spec_source") == "main" and not state["reports"])
    diff = handoff.pc.changes(reference, snapshot, prefix, init, resume_proposal=resume)
    start = state.get("reports", {}).get("begin")
    original = None
    if start and start.get("verified_start") and start["plan"] != state.get("plan_id"):
        original = io.load(task / ("before-" + Path(start["path"]).stem + ".json"))
    note = {}
    lint = handoff.helper("qa-explore/scripts/plan_lint.py").check(
        root, state["change"], state=state, history=history, before=base, original=original, record=note)
    origin = note.pop("coverage_origin", None)
    if origin and not state["reports"].get("plan"):
        # No approval or review exists yet to retain the original limit on a failed Update.
        path = io.local(task / "coverage-origin.json")
        if not path.exists():
            io.put(path, dict(module=state["module"], change=state["change"], reference=origin))
        note.pop("coverage_reference", None)
    if state.get("needs_update"):
        if original is not None:
            approved = handoff.pc.confirmed_snapshot(original, prefix, state["questions"])
            affected = handoff.pc.changed_contracts(approved, snapshot, prefix)
            if affected:
                lint["issues"].append("Reopen changed scenarios since Apply began: " + ", ".join(affected))
        else:
            marked = snapshot["marked"][prefix + "tasks.md"]
            if marked:
                lint["issues"].append("Restore the original snapshot or reopen all tasks for a fresh review: " +
                                     ", ".join(label for label, _ in marked))
            else:
                lint["warnings"].append("Missing approved snapshot. Require a full review and a new confirmed start.")
    lint.update(diff=diff, plan_id=state.get("plan_id"), questions=state.get("questions"))
    for field in ("outside", "removed", "new_checked"):
        if diff[field]:
            lint["issues"].append("Check snapshot diff: " + field)
    lint["issues"].extend(state.get("questions", {}).get("issues", []))
    if state.get("questions", {}).get("pending"):
        lint["issues"].append("Resolve pending questions or answers in qa-update before review")
    if lint["issues"]:
        lint["status"] = "changes"
    if lint["status"] == "ok":
        require(state.get("plan_id"), "Complete the plan first")
        latest = handoff.inspect(root, state["change"])
        require(all(latest.get(k) == state.get(k) for k in ("state_id", "questions", "reports", "needs_update")),
                "Plan, evidence or sources changed during check")
        lint["route"] = latest["route"]
        if (stage == "update" and not any(diff.values()) and not latest.get("needs_update")
                and "plan" in latest["current"] and latest["reports"]["plan"]["result"] == "ok"):
            return dict(lint, unchanged=True)
        # A retry for the same approved stage/version must not double-count time.
        path = io.local(task / "stage-times")
        path.mkdir(mode=0o700, exist_ok=True)
        note.update(clock, stage=stage, plan=state["plan_id"])
        if stage == "update" and start and start["plan"] != state["plan_id"]:
            record = handoff.update_path(task, state["state_id"], start)
            note.update(begin=start["digest"], state=state["state_id"])
        else:
            record = io.local(path / (stage + "-" + state["plan_id"] + ".json"))
        if not record.exists():
            io.put(record, note)
        if latest.get("needs_update"):
            require(handoff.checked_update(task, latest["plan_id"], start, latest["state_id"]),
                    "Update receipt missing or stale")
            lint["route"] = handoff.route(latest["reports"], latest["current"], latest["questions"], latest["plan_id"])
    return lint


def verify_notes(body):
    """Compare the actual limitations without the service clock, blank lines or final period."""
    notes = body.partition("\n" + CLOCK)[0].strip()
    return "\n".join(line.strip() for line in notes.splitlines() if line.strip()).removesuffix(".")


def publish(root, change, role, name, clock, paths=None, *, probe=False):
    """Reserve the same number space as review and delivery. A draft never grants approval."""
    require(not probe or role == "begin", "--probe requires --begin")
    with io.locked(root):
        snapshot = {}
        if role == "begin":
            state = handoff.inspect(root, change, capture_snapshot=snapshot)
        else:
            snapshot["files"] = {}
            state = handoff.inspect(root, change, capture_files=snapshot["files"], refresh=False)
        require(role in ("begin", "verify") and "next" in state, "Select a complete change")
        path = Path(state["next"][role])
        require(path.name == name, "Stale stage or wrong filename. Check the current handoff.")
        task = path.parent
        draft = io.file(task / ("draft-" + name))
        body = draft.read_text(encoding="utf-8")
        verdict, _, details = body.partition("\n")
        require(verdict in handoff.VERDICTS[role] and details.strip()
                and "qa-proof: " not in body and CLOCK not in body, "Incomplete stage draft")
        require(not paths or verdict == "final", "Only a final Verify draft accepts evidence options")
        handoff.expect(state, "plan" if role == "begin" else "tests")
        if role == "begin":
            require(not any(l.startswith(("snapshot:", "begin-proof:")) for l in body.splitlines()),
                    "Use a draft without an earlier snapshot or receipt")
            require(state["current"] == ["plan"] and state["route"]["action"] == "qa-apply",
                    "A reviewed plan without an active start is required")
            review = handoff.helper("test-review/scripts/review_scope.py")
            plan = state["reports"]["plan"]
            proof = review.receipt(io.file(Path(plan["path"])))
            tasks = handoff.pc.scope(state["change"]) + "tasks.md"
            require(proof and proof.get("plan_valid") and proof.get("result") == "ok" and not proof["open"]
                    and proof["files"].get(tasks) == snapshot["files"][tasks]
                    and proof.get("coverage") in ("defined", "discussion")
                    and review.inputs_for(task) == review.reviewed_inputs(proof),
                    "Recheck plan approval and inputs before Apply")
            runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
            require(not runner.unfinished(task), "Unresolved mutation. Inspect mutations.md")
            before = io.local(task / ("before-" + path.stem + ".json"))
            if before.exists():
                require(io.load(before) == snapshot, "An interrupted start has a different snapshot")
            else:
                io.put(before, snapshot)
            environment = handoff.helper("qa-explore/scripts/evidence.py").environment_groups(io)
            suffix = CLOCK + json.dumps(dict(clock, environment=environment), sort_keys=True) + "\nsnapshot: " + before.name + "\n"
            proof = handoff.start_proof(path, body + ("" if body.endswith("\n") else "\n") + suffix,
                                        plan["digest"], before)
            suffix += "begin-proof: " + proof + "\n"
        else:
            require("tests" in state["current"], "Review the current Apply before Verify")
            if verdict == "discussion":
                require(not handoff.blocking_fixes(state["reports"]["tests"]),
                        "Resolve open test or plan fixes before discussion")
                require(not handoff.helper("qa-apply/scripts/mutation_runner.py").unfinished(task),
                        "Unresolved mutation. Inspect mutations.md")
                diagnostic = {}
                unchanged = handoff.recheck(state, diagnostic)
                require(unchanged is True, "Recheck stale review evidence before discussion")
                require(not diagnostic.get("package_mismatch") and not state["reports"]["tests"].get("package_mismatch"),
                        "Package mismatch. Compare a fresh copy and obtain a new review before discussion")
                require(handoff.reviewed_limit(state, diagnostic),
                        "Restore missing or changed Apply evidence before discussion")
            previous = state["reports"].get("verify")
            if "verify" in state["current"] and previous["result"] == verdict:
                # inspect() has already rechecked the current final, including the raw evidence.
                # Changed limitations may need another discussion/blocked note with the same verdict.
                old = io.file(Path(previous["path"]))
                prior = old.read_text(encoding="utf-8")
                if verdict == "final":
                    require(not any(l.startswith(("coverage-receipt:", "verify-evidence:"))
                                    for l in body.splitlines()), "Do not copy receipts into a final draft")
                    line = next(l for l in prior.splitlines() if l.startswith("verify-evidence: "))
                    known = json.loads(line.partition(": ")[2])["paths"]
                    require(not paths or all(known.get(k) == v for k, v in paths.items()),
                            "Different final evidence. Check the reviewed inputs before replacing Verify.")
                if verdict == "final" or verify_notes(prior) == verify_notes(body):
                    return dict(audit(state, old.name, published=True), existing=True, draft=str(draft))
            suffix = ""
            if verdict == "final":
                evidence = handoff.helper("unit-tests/scripts/verify_evidence.py")
                if paths:
                    scope = handoff.helper("test-review/scripts/review_scope.py")
                    declared = scope.run_paths(scope.read(Path(state["reports"]["apply"]["path"])))
                    paths = dict(paths, **declared)
                    require(not any(l.startswith(("coverage-receipt:", "verify-evidence:"))
                                    for l in body.splitlines()), "Do not copy receipts into a final draft")
                    token, receipt = evidence._claim(state, paths, inventory=snapshot["files"])
                    suffix = ("coverage-receipt: " + receipt + "\nverify-evidence: " +
                              json.dumps(token, ensure_ascii=False) + "\n")
                else:
                    require(not evidence.final_issue(state, body, inventory=snapshot["files"]),
                            "Stale final evidence")
            if verdict == "discussion":
                clock = dict(clock, discussion_proof=handoff.discussion_proof(path, body, state["reports"], clock))
            suffix += CLOCK + json.dumps(clock, sort_keys=True) + "\n"
        io.promote(draft, path, body, suffix)
        after = handoff.inspect(root, state["change"])
        require(after["reports"][role]["path"] == str(path) and after["reports"][role]["result"] == verdict
                and after["state_id"] == state["state_id"], "Stage changed. Inspect the handoff.")
        if role == "verify":
            checkpoint = handoff.checkpoint(after, role, clock)
            return dict(audit(after, name, clock, published=True), checkpoint=checkpoint)
        handoff.expect(after, "begin", state["plan_id"])
        result = dict(report=str(path), snapshot=str(before), current=after["current"], started=clock["ended"],
                      plan_id=after["plan_id"], files_id=after["files_id"], route=after["route"])
        if probe:
            # The start has already been published. A failed optional probe must
            # never invite another approval or a second begin.
            try:
                require(after["route"]["action"] == "qa-apply" and not runner.unfinished(task),
                        "Check the Apply route and unfinished mutations before probing")
                result["probe"] = runner.save_probe(root, after)
            except (OSError, ValueError, RuntimeError) as error:
                result["probe_error"] = str(error)
        result["checkpoint"] = handoff.checkpoint(after, role, clock)
        return result


def changed_reports(scope, saved, paths, runs, facts, previous):
    """Bind observations to roles, independently of filenames and JSON formatting."""
    prior = saved.get("runs") or {}
    if not prior:
        return True
    stamp = saved.get("run_facts", "")
    if stamp.startswith("levels:"):
        return stamp != "levels:" + scope.digest(facts)
    # Older receipts sorted away the roles. Accept a demonstrable correction
    # of a transposed pair, but not a relocated copy of the same observations.
    if sorted(runs.values()) != sorted(prior.values()) and (not stamp or stamp != scope.digest(sorted(facts))):
        return True
    before = scope.run_paths(io.file(previous).read_text(encoding="utf-8"))
    for old, new in (([before["integration"], before["unit"]], [paths["integration"], paths["unit"]]),
                     (before["lists"], paths["lists"])):
        if prior[old[0]] != prior[old[1]] and [prior[p] for p in old] == [runs[p] for p in reversed(new)]:
            return True
    return False


def deliver(state, key, clock, *, show_ref=None, run_inputs=None, bind_copy=None, bind_package=None,
            diagnose_package=False):
    """Check a draft against the approved start and current tree before giving it a number."""
    root = Path(state["module"])
    runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
    # Same lock and route checks as the mutation runner. No automatic begin or approval.
    with io.locked(root), io.delivery_dependencies():
        files = {}
        current = runner.check_route(root, state["change"], capture_files=files)
        handoff.expect(current, "begin", state.get("plan_id"))
        require(current["reports"]["begin"].get("verified_start"), "Review the plan and record a verified start first")
        require(current["delivery"]["key"] == key, "Apply changed before submission. Keep the old draft, "
                "read the current handoff and prepare only its delivery.draft")
        task = Path(current["task"])
        draft = io.local(Path(current["delivery"]["draft"]))
        require(draft.exists(), "Нет черновика Apply. Сверьте delivery и последнюю сдачу.")
        io.file(draft)
        body = draft.read_text(encoding="utf-8")
        verdict, _, details = body.partition("\n")
        require(verdict in handoff.VERDICTS["apply"] and details.strip()
                and CLOCK not in body and "qa-proof: " not in body and "qa-list-proof:" not in body
                and "qa-show:" not in body and "qa-submission:" not in body and "qa-layout-warning:" not in body,
                "Incomplete or malformed Apply draft")
        require(show_ref is None or verdict == "done", "--show-ref requires a complete delivery")
        if verdict == "done":
            tasks = io.file(Path(current["directory"]) / "tasks.md")
            ticks = list(handoff.pc.TICK.finditer(tasks.read_bytes()))
            require(ticks and all(t[2] != b" " for t in ticks), "Open or missing tasks in the new delivery")
            placement_issues = []
            placement_warnings = []
            folder = Path(current["directory"])
            handoff.helper("qa-explore/scripts/layout.py").check(
                root, folder, io.file(folder / "design.md").read_text(encoding="utf-8"),
                runner, placement_issues, placement_warnings, applied=True)
            require(not placement_issues, " | ".join(placement_issues))
        candidate = dict(current, reports=dict(current["reports"], apply=dict(path=str(draft))))
        bindings, runs, suffix = {}, None, ""
        facts = []
        delivery = handoff.helper("qa-explore/scripts/delivery.py")
        require(bind_copy is None or bind_package is None, "Select a single package source")
        generated = delivery.fields(body, run_inputs, bind_copy if bind_copy is not None else bind_package,
                                    bind_copy is not None, io)
        checked = runner.verified_targets(candidate, files=files, bindings=bindings, draft_fields=generated)
        require(bindings.pop("apply_body") == body, "Draft changed during the Apply check")
        suffix = "".join(line + "\n" for line in generated)
        submitted = body + "\n" + suffix
        scope = handoff.helper("test-review/scripts/review_scope.py")
        view = dict(package=delivery.check(current, submitted, files, runner, complete=verdict == "done"))
        mismatch = view["package"]["status"] == "mismatch"
        require(not delivery.snapshot_conflict(current, submitted, view["package"], handoff, io),
                "Previous Apply snapshot. Keep the original and use a fresh T/tmp folder: " +
                str(delivery.new_copy(task, key)))
        require(not diagnose_package or (verdict == "partial" and mismatch),
                "Package diagnostics require a partial mismatch")
        require(not mismatch or diagnose_package, "Package mismatch before submission. Keep previous copies. "
                "Check the final task marks, then compare a fresh copy in " + str(delivery.new_copy(task, key)) +
                ". " + str(view["package"]))
        if view["package"]["status"] != "unknown":
            bindings["package"] = view["package"]
        parts = {}
        if bindings["manual"] and not bindings["runtime"]:
            try:
                bindings["runtime"] = runner.io.verified_runtime(root, parts)
            except runner.io.RuntimeUnavailable:
                # A nonstandard manual setup may document a limitation but cannot reach final.
                parts = {}
        if scope.declares_runs(verdict, submitted):
            paths = scope.run_paths(submitted)
            runs = scope.checked_runs(task, paths, facts=facts, planned=bindings["planned"],
                                      report_data=(current, files, view),
                                      complete=(current, files, bindings["expected_cases"]) if verdict == "done" else None)
            proof = scope.checked_lists(current, files, paths, runs, bindings, io, complete=verdict == "done")
            if proof:
                name, checksum = proof
                runs[name] = checksum
                suffix += "qa-list-proof: " + name + " " + checksum + "\n"
            if show_ref is not None:
                name = show_ref.partition(":")[2]
                path = handoff.show_path(current, name)
                require(path and path.is_file() and 0 < path.stat().st_size <= 64 * 1024**2,
                        "Missing or invalid OpenSpec result")
                checksum = handoff.pc.digest(path)
                require(handoff.show_token(current, name, checksum) == show_ref,
                        "OpenSpec result or module changed since coverage check")
                suffix += "qa-show: " + checksum + ":" + name + "\n"
        evidence = handoff.helper("qa-explore/scripts/evidence.py")
        index = evidence.capture(task, bindings, runs, submitted, facts, checked, view, scope, io)
        if "apply" in current["current"]:
            review = current["reports"].get("tests", {})
            saved = scope.receipt(Path(review["path"])) if "tests" in current["current"] else None
            completing = current["reports"]["apply"]["result"] == "partial" and verdict == "done"
            # Paths, fresh run IDs and prose are not new observations. Other files
            # invalidate the current Apply earlier, so this guard is version-local.
            previous_path = io.file(Path(current["reports"]["apply"]["path"]))
            prior = previous_path.read_text(encoding="utf-8")
            original = evidence.read(prior, io)
            if original:
                require(original["state"] == current["state_id"] and
                        original["begin"] == current["reports"]["begin"]["digest"], "Stale Apply inventory")
                updated = evidence.changed(original["index"], index, completing=completing)
            elif saved:
                old = saved.get("mutations") or {}
                same = (old.get("proof") == checked["proof"] or
                        "evidence_id" in old and old["evidence_id"] == checked.get("evidence_id"))
                prior_package = (saved.get("observations") or {}).get("package") or {"status":"unknown"}
                updated = completing or prior_package["status"] != view["package"]["status"] or not same or (runs and changed_reports(
                    scope, saved, paths, runs, facts, Path(current["reports"]["apply"]["path"])))
            else:
                previous = prior.partition("\n")[2].split("\n" + CLOCK)[0]
                previous = re.split(r"\nqa-(?:submission|layout-warning|list-proof|show):", previous, 1)[0].strip()
                updated = completing or details.strip() != previous
            require(updated, "No new evidence in the Apply draft. Keep the existing review.")
        latest = handoff.inspect(root, current["change"], refresh=False)
        require(latest.get("delivery", {}).get("key") == key and not runner.unfinished(task),
                "Stale Apply or active mutation")
        if "package" in bindings:
            require(delivery.package(current, submitted, files, runner) == bindings["package"],
                    "Package changed during submission. Keep the draft and check a new copy")
        path = Path(latest["next"]["apply"])
        clock = delivery_clock(clock, current["reports"]["begin"], current["reports"].get("apply"),
                               current["reports"].get("tests"))
        start = begin_clock(io.file(Path(current["reports"]["begin"]["path"])).read_text(encoding="utf-8").splitlines())
        if start.get("environment"):
            clock = dict(clock, environment_changes=[k for k, v in index["environment"].items()
                                                     if start["environment"].get(k) != v])
        if verdict == "done":
            for warning in placement_warnings:
                suffix += "qa-layout-warning: " + json.dumps(warning, ensure_ascii=False) + "\n"
        seal = scope.submission(current, checked, runs, bindings, parts)
        seal["index"] = index
        seal["index_hash"] = io.key(seal)
        suffix += "qa-submission: " + json.dumps(seal, sort_keys=True) + "\n"
        io.promote(draft, path, body, suffix + CLOCK + json.dumps(clock, sort_keys=True) + "\n")
        after = handoff.inspect(root, current["change"])
        handoff.expect(after, "tests", current["plan_id"])
        require(after["reports"]["apply"]["path"] == str(path)
                and after["reports"]["apply"]["result"] == verdict, "Recheck the current delivery")
        return dict(report=str(path), result=verdict, review_mode=after["review_mode"],
                    environment_changes=clock.get("environment_changes"),
                    checkpoint=handoff.checkpoint(after, "apply", clock, view=view),
                    current=after["current"], route=after["route"], mutations=checked,
                    generated_fields=generated, timing_warning=clock.get("reused_start", False),
                    observations=view, layout_warnings=placement_warnings if verdict == "done" else [])


def number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def fmt(value):
    return f"{value:g}" if number(value) else "нет данных"


def records(task, directory, pattern, errors):
    folder = io.local(task / directory)
    if not folder.exists():
        return
    for path in sorted(folder.glob(pattern)):
        try:
            row = io.load(path)
            require(isinstance(row, dict), "Invalid timing")
            yield path, row
        except (ValueError, OSError, TypeError):
            errors.append(directory)


def individual(task, errors, summary=None):
    seen, timings = set(), []
    for phase in ("before", "during", "after"):
        for path, data in records(task, "mutation-individual", "*/" + phase + ".json", errors):
            start = data.get("startTime")
            suites = data.get("testResults")
            if not (number(start) and isinstance(suites, list) and len(suites) == 1
                    and isinstance(suites[0], dict) and isinstance(suites[0].get("name"), str)):
                errors.append("mutation-individual")
                continue
            # Reported suite end is not a measurement of setup or agent overhead.
            identity = start, suites[0]["name"]
            if identity in seen:
                errors.append("повтор JSON индивидуального запуска")
                continue
            seen.add(identity)
            end = suites[0].get("endTime")
            if number(end) and end >= start:
                timings.append((end - start) / 1000)
    if summary is not None:
        summary.update(individual_launches=len(seen), individual_measured=len(timings),
                       individual_seconds=sum(timings) if timings else None)
    if not seen:
        return []
    return [f"- Уникальных индивидуальных запусков по JSON {len(seen)}. "
            f"От старта Jest до конца набора измерено {len(timings)}, "
            f"сумма в секундах {fmt(sum(timings) if timings else None)}."]


def runs(task, errors, summary=None, *, plan_id=None):
    # Counts of launches, measurements, and cached groups are distinct from accepted targets.
    lines = ["## Мутации и Jest", ""]
    probes = list(records(task, "mutation-probes", "*.json", errors))
    modes = {"native-check-required", "individual", "circus27"}
    for index, (_, probe) in enumerate(probes, 1):
        chosen = probe.get("candidates")
        if not isinstance(chosen, dict):
            errors.append("mutation-probes")
            continue
        levels = [level + " " + (chosen[level] if chosen.get(level) in modes else "нет данных")
                  for level in ("unit", "int")]
        lines.append(f"- Выбор режима {index}. " + ", ".join(levels))
        for level in ("unit", "int"):
            reasons = probe.get("reasons", {})
            if isinstance(reasons, dict) and isinstance(reasons.get(level), list):
                for reason in reasons[level]:
                    if isinstance(reason, str) and reason.isprintable():
                        lines.append(f"  - {level}. " + reason[:180])
    seen = set()
    failures, stale, interrupted_launches = {}, 0, 0
    times, launches, saved, configs, stopped, cached = [], [], [], [], 0, 0
    phases = {name: [] for name in ("before", "during", "after", "input_checks")}
    overhead = {name: [] for name in ("runtime_files", "dependencies", "configuration")}
    edits, samples, reasons = set(), [], {}
    attempted = 0
    for name in ("result", "stopped"):
        for path, row in records(task, "mutation-runs", "*/" + name + ".json", errors):
            if row.get("id") != path.parent.name or row["id"] in seen:
                errors.append("mutation-runs")
                continue
            seen.add(row["id"])
            stopped += name == "stopped"
            if name == "stopped":
                kind = row.get("category")
                if kind not in ("restoration", "timeout", "interrupted", "input-change", "survived",
                                "configuration", "verification"):
                    kind = "unknown"
                failures[kind] = failures.get(kind, 0) + 1
                position = row.get("position")
                if type(row.get("launches")) is int and row["launches"] >= 0:
                    interrupted_launches += row["launches"]
                if isinstance(position, dict):
                    lines.append(f"- Остановка {kind}. {str(position)[:180]}. "
                                 f"Возврат {row.get('restoration')}. Далее {row.get('next')}.")
            if number(row.get("elapsed")):
                times.append(row["elapsed"])
            if type(row.get("launches")) is int and row["launches"] >= 0:
                launches.append(row["launches"])
            if number(row.get("saved_by_grouping")):
                saved.append(row["saved_by_grouping"])
            if type(row.get("config_launches")) is int and row["config_launches"] >= 0:
                configs.append(row["config_launches"])
            if number(row.get("runtime_seconds")):
                samples.append(row["runtime_seconds"])
            if isinstance(row.get("timings"), dict):
                for key in overhead:
                    if number(row["timings"].get(key)):
                        overhead[key].append(row["timings"][key])
            metrics = row.get("metrics", [])
            if not isinstance(metrics, list):
                errors.append("metrics")
                continue
            for group in metrics:
                if not isinstance(group, dict) or not isinstance(group.get("seconds"), dict):
                    errors.append("metrics")
                    continue
                if isinstance(group.get("edit"), str):
                    edits.add(group["edit"])
                reason = group.get("reuse_reason")
                if reason in ("reused", "forced", "no-reuse", "no-matching-proof", "no-prior-complete-batch",
                              "recheck-failed"):
                    reasons[reason] = reasons.get(reason, 0) + 1
                if group.get("cached"):
                    cached += 1
                    continue
                attempted += 1
                for phase, values in phases.items():
                    duration = group["seconds"].get(phase)
                    if number(duration):
                        values.append(duration)
    total = len(seen)
    lines += [f"- Пакетов с записью {total}, из них прервано {stopped}.",
              f"- Адресных запусков по {len(launches)} из {total} пакетов {fmt(sum(launches) if launches else None)}. "
              f"Время по {len(times)} из {total} пакетов в секундах {fmt(sum(times) if times else None)}.",
              f"- Повторно использовано групп по журналу {cached}. Расчётное сокращение запусков "
              f"от группировки по доступным данным {fmt(sum(saved) if saved else None)}.",
              "- Секунды по измеренным фазам завершённых пакетов. " +
              ", ".join(f"{key} {fmt(sum(values) if values else None)}" for key, values in phases.items()) + "."]
    suites, measured_suites = [], set()
    for path, data in records(task, "suite-runs", "*/timing.json", errors):
        level = data.get("level")
        try:
            if level in ("unit", "integration"):
                source = io.local(path.parent / (level + ".json"))
                if source.is_file():
                    identity = (level, io.digest_file(io.file(source)))
                    if identity in measured_suites:
                        errors.append("повтор JSON полного запуска")
                        continue
                    measured_suites.add(identity)
        except (OSError, ValueError):
            errors.append("suite-runs")
        if plan_id and data.get("plan_id") and data["plan_id"] != plan_id:
            stale += 1
            lines.append("- Метка времени от другого плана. Сверить основной JSON и measurements отдельно.")
        suites.append((path, data))
    configs.extend(row["config_launches"] for _, row in suites if type(row.get("config_launches")) is int)
    lines.append(f"- Вызовов конфигурации с измерениями {sum(configs) if configs else 'нет данных'}. "
                 "Общий npm test, --listTests и покрытие вне числа адресных запусков.")
    if suites:
        measured = [row["seconds"] for _, row in suites if number(row.get("seconds"))]
        lines.append(f"- Полных запусков с журналом Jest 27 всего {len(suites)}. "
                     f"Измерено {len(measured)}, сумма в секундах {fmt(sum(measured) if measured else None)}.")
    totals = {k: round(sum(v), 6) for k, v in {**overhead, **phases}.items() if v}
    if any(v for v in overhead.values()):
        lines.append("- Измеренные операции внутри пакетов, с. " +
                     ", ".join(f"{k} {totals[k]}" for k in overhead if k in totals) + ".")
    if reasons:
        lines.append("- Причины запуска или повторного использования. " +
                     ", ".join(f"{key} {count}" for key, count in sorted(reasons.items())) + ".")
    if edits:
        lines.append(f"- Уникальных пакетных поломок с идентификатором {len(edits)}.")
    if samples:
        lines.append(f"- Замеры окружения при подготовке пакетов {len(samples)}, секунд {fmt(sum(samples))}.")
    if summary is not None:
        summary.update(batches=total, stopped=stopped, cached_groups=cached, stopped_by_reason=failures,
                       stopped_launches=interrupted_launches, old_timing_records=stale,
                       measured_groups=attempted, reuse_reasons=reasons, timing_seconds=totals,
                       batch_launches=sum(launches) if launches else None,
                       batch_seconds=sum(times) if times else None, distinct_batch_edits=len(edits) or None,
                       suite_launches=len(suites), configuration_calls=sum(configs) if configs else None)
    lines += individual(task, errors, summary)
    log = io.local(task / "mutations.md")
    if log.exists():
        text = io.file(log).read_text(encoding="utf-8")
        counts = [len(re.findall(r"(?m)^[ \t]*(?:[-*][ \t]*)?\|?[ \t]*" + token + r"\b", text))
                  for token in ("АКТИВНА", "СНЯТА", "ЗАЧЁТ")]
        accepted = set(re.findall(r"(?m)^QM-ACCEPT \| ([a-f0-9]{32}) \| [a-f0-9]{64}$", text))
        lines.append(f"- В журнале начато мутаций {counts[0]}, возвратов {counts[1]}. "
                     f"Принято пакетов по QM-ACCEPT {len(accepted)}, индивидуальных отметок ЗАЧЁТ {counts[2]}.")
        if counts[0] != counts[1]:
            lines.append("- Число начал и возвратов различается. Сверить пары в журнале.")
    lines.append("- Индивидуальные команды без замеров в сумму не входят. Счётчики не доказывают зачёт.")
    return lines


def durations(row):
    """Derive work for earlier qa-time records only from a valid measured pair."""
    seconds, wait = row.get("seconds"), row.get("wait")
    if not number(seconds):
        return None, None, None
    if not number(wait) or wait > seconds:
        return seconds, None, None
    return seconds, wait, seconds - wait


def audit(state, save=None, clock=None, *, published=False, portable=False):
    task = Path(state["task"])
    require("current" in state, "Select a complete change")
    if save:
        verify = state["reports"].get("verify", {})
        returned = verify.get("result") in ("review-plan", "review-tests") and verify.get("state") == state["state_id"]
        require(("verify" in state["current"] or returned) and Path(verify["path"]).name == save,
                "Only the current Verify report may trigger a saved audit")
        output = io.local(task / ("jest-audit-" + save.split("-")[0] + ".md"))
        status = dict(report=str(output), verify=save, current=state["current"],
                      review_mode=state["review_mode"], route=state["route"])
    active_mutation = handoff.helper("qa-apply/scripts/mutation_runner.py").unfinished(task)
    now_diagnostic = {}
    rechecked = False if active_mutation else handoff.recheck(state, now_diagnostic)
    current_route = handoff.resolved(state, rechecked, now_diagnostic, active_mutation)
    cr = handoff.cr_decision(state, rechecked, now_diagnostic, active_mutation)
    notice = handoff.cr_message(cr, state["questions"]["open"])
    if save:
        status.update(route=current_route, cr=cr, cr_message=notice)
        if cr == "unconfirmed" and "verify" in status["current"]:
            status["current"] = [s for s in status["current"] if s != "verify"]
        if output.exists():
            io.file(output)
            return dict(status, created=False)
    review = handoff.helper("test-review/scripts/review_scope.py")
    errors, history, reviews = [], [], []
    for path in task.iterdir() if task.exists() else ():
        match = handoff.PATTERN.fullmatch(path.name)
        if match:
            history.append((int(match[1]), match[2], path))
    route = state["route"]
    questions = state["questions"]["open"]
    lines = ["# Аудит Jest Skills", "", f"Следующий шаг - {route['action']}. {route['reason']}",
             f"Открытых вопросов {len(questions)}. " + ", ".join(questions),
             "", "## Этапы", "", "| Шаг | Роль | Итог | Режим | Всего, с | Ожидание ответа, с | Работа, с |",
             "|---|---|---|---|---:|---:|---:|"]
    intervals, overlaps, current_groups = [], [], {}
    report = handoff.helper("qa-explore/scripts/summary.py")
    events, active_proofs = [], {}
    row_index = len(lines)

    def stage_row(prefix, facts):
        interval = durations(facts)
        intervals.append(interval)
        lines.append(prefix + " | ".join(map(fmt, interval)) + " |")
        return interval

    stage_keys = set()
    for path, row in records(task, "stage-times", "*.json", errors):
        if row.get("stage") in ("propose", "update"):
            identity = review.digest(row)
            if identity in stage_keys:
                errors.append("повтор записи времени")
                continue
            stage_keys.add(identity)
            start = row.get("explore_started")
            end = row.get("explore_ended")
            if row["stage"] == "propose" and report.seconds(start):
                complete = report.seconds(end) and start <= end
                explore = dict(started=start, ended=end, seconds=end-start if complete else None)
                stage_row("| - | explore | чтение | - | ", explore)
                events.append(report.event("explore", None, explore))
            stage_row(f"| - | {row['stage']} | проверка плана | - | ", row)
            events.append(report.event(row["stage"], None, row))
        elif row.get("stage") == "apply-segment" and path.name == "segment-" + review.digest(row) + ".json":
            stage_row("| - | apply | до паузы | - | ", row)
            events.append(report.event("apply-segment", None, row))
    reasons, decisions, repeated, missed = [], [], 0, 0
    run_sets, coverage_runs = set(), set()
    plan_after_start = 0
    started = False
    last_tests = {}
    deliveries = {}
    for seq, role, path in sorted(history):
        if role == "begin":
            started = True
        elif role == "plan" and started:
            plan_after_start += 1
        facts = {}
        try:
            body = io.file(path).read_text(encoding="utf-8").splitlines()
            result = body[0].strip()
            require(result in handoff.VERDICTS[role] and len(body) >= 2, "Invalid report")
            if role in review.AXES:
                facts = review.receipt(path) or {}
                if facts and role in state["current"] and str(path) == state["reports"][role]["path"]:
                    current_groups[role] = review.groups(facts)
                    active_proofs[role] = facts
                if role == "tests":
                    last_tests = facts
                if role == "tests" and facts.get("runs"):
                    evidence = facts["runs"]
                    run_sets.add(facts.get("run_facts") or review.digest(sorted(evidence.values())))
                    folder = deliveries.get(facts.get("delivery"))
                    if folder:
                        coverage_runs.update(evidence[p] for scope in ("unit", "integration", "combined")
                                             if (p := f"{folder}/{scope}/run.json") in evidence)
                origins = list(facts.get("open", {}).values())
                if origins or facts.get("closed"):
                    opened = ", ".join(f"{key} ({value})" for key, value in facts.get("open", {}).items())
                    closed = ", ".join(facts.get("closed", []))
                    decisions.append(f"| {seq:04d} | {role} | {opened or '-'} | {closed or '-'} |")
                repeated += origins.count("repeat")
                missed += origins.count("missed")
                reason = facts.get("reason")
                if reason:
                    reasons.append(f"- {seq:04d} " + " / ".join(facts.get("reasons") or [reason]))
            elif role == "begin":
                facts = begin_clock(body)
                last_tests = {}
            elif role in ("apply", "verify") and body[-1].startswith(CLOCK):
                facts = json.loads(body[-1][len(CLOCK):])
            elif role == "verify":
                saved = io.local(task / "stage-times" / (path.stem + ".json"))
                if saved.exists():
                    facts = io.load(saved)
                    require(facts.get("report") == handoff.pc.digest(path), "Verify report changed")
                elif path.name == save:
                    facts = clock or {}
            if role == "apply":
                last_tests = {}
                if any(line.startswith("qa-runs:") for line in body):
                    deliveries[handoff.pc.digest(path)] = review.run_paths("\n".join(body))["coverage_dir"]
            require(isinstance(facts, dict), "Invalid timing")
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            errors.append(f"{seq:04d}")
            result, facts = "нет данных", {}
        mode = facts.get("mode") if facts.get("mode") in ("full", "focus") else "-"
        interval = stage_row(f"| [{seq:04d}]({path.name}) | {role} | {result} | {mode} | ", facts)
        eligible = not (role == "verify" and result == "discussion" and handoff.blocking_fixes(last_tests))
        events.append(report.event(role, seq, facts, result if eligible else None))
        if role in review.AXES:
            reviews.append(interval[0])
        if role == "apply" and facts.get("overlap"):
            overlaps.append(f"{seq:04d}")
    lines[2] = f"Следующий шаг - {current_route['action']}. {current_route['reason']}"
    if active_mutation:
        now_diagnostic["failed"] = "mutations"
    if rechecked is False and "tests" in active_proofs:
        active_proofs["tests"] = dict(active_proofs["tests"], diagnostic=now_diagnostic)
    summary = dict(kit=handoff.KIT_VERSION, schema=handoff.RECEIPT_VERSION,
                   time=report.timeline(events),
                   current=report.current(dict(state, route=current_route), active_proofs, io, rechecked, active_mutation),
                   repeat=repeated, missed=missed, reviewed_sets=len(run_sets),
                   coverage_reports=len(coverage_runs), unreadable=len(errors))
    delivery = handoff.helper("qa-explore/scripts/delivery.py")
    summary["current"]["cr"] = cr
    summary["current"]["previous_drafts"] = len(
        handoff.drafts(task, state.get("delivery", {}).get("key"))["previous"])
    view = (active_proofs.get("tests") or {}).get("observations", {}) if rechecked is True else {}
    summary["observations"] = delivery.compact(view)
    if portable:
        runs(task, errors, summary, plan_id=state.get("plan_id"))
        summary["storage"] = report.storage(task)
        summary["unreadable"] = len(errors)
        return summary
    def order(pair):
        event = pair[0]
        stamp = event["start"] if event["start"] is not None else event["finish"]
        return stamp is None, stamp
    lines[row_index:] = [line for e, line in sorted(zip(events, lines[row_index:]), key=order)]
    lines[2:2] = [notice, ""] + report.readable(summary, state) + delivery.render(view) + [""]
    for gap in summary["time"]["gaps"]:
        def boundary(e):
            return e["stage"] + (" #" + str(e["number"]) if e["number"] else "") if e else "?"
        lines.append(f"- Вне интервалов. {boundary(gap['left'])} → {boundary(gap['right'])}, {gap['seconds']} с.")
    known = [n for n in reviews if number(n)]
    measured = [(wait, work) for _, wait, work in intervals if work is not None]
    separate = bool(measured) and not summary["time"]["overlaps"] and not summary["time"]["invalid_resume"]
    if summary["time"]["invalid_resume"]:
        lines += ["Ненадёжное начало продолжения Apply. Суммы работы и ожидания неизвестны."]
    if summary["time"]["overlaps"]:
        lines += ["Интервалы пересекаются. Суммы работы и ожидания неизвестны, "
                  "общая длительность учитывает пересечение один раз."]
    lines += ["", f"Ревью с таймером {len(known)} из {len(reviews)}. "
              f"Сумма в секундах {fmt(sum(known) if known and not summary['time']['overlaps'] else None)}.",
              f"Ожидание ответа измерено на {len(measured)} из {len(intervals)} этапов. "
              f"За эти этапы ожидание в секундах {fmt(sum(w for w, _ in measured) if separate else None)}, "
              f"работа {fmt(sum(t for _, t in measured) if separate else None)}.",
              f"Проверок плана после первого начала Apply {plan_after_start}. "
              f"По доступным квитанциям повторных замечаний {repeated}, пропущенных ранее {missed}.",
              "Работа равна общему времени за вычетом ожидания ответа пользователя. "
              "Прочие паузы и время команд входят в работу. Без замера ожидания работа неизвестна.", ""]
    if overlaps:
        lines += ["В Apply " + ", ".join(overlaps) + " исключено пересечение с begin. "
                  "Ожидание по частям неизвестно.", ""]
    if reasons:
        lines += ["## Почему выбран объём ревью", "", *reasons, ""]
    if decisions:
        lines += ["## История замечаний", "", "| Шаг | Роль | Открыты | Закрыты |",
                  "|---|---|---|---|", *decisions, ""]
    for role, subject in (("plan", "плану"), ("tests", "реализации")):
        groups = current_groups.get(role)
        if groups:
            recipients = review.owners(role, groups)
            if role == "plan" and not recipients:
                continue
            lines += [f"## Открытые замечания к {subject}", ""]
            for key, label in (("test_fixes", "Правки тестов"), ("plan_fixes", "Уточнения плана"),
                               ("team_decision", "Решения команды"), ("evidence", "Доказательства"),
                               ("unclassified", "Требуют разбора")):
                ids = groups.get(key, [])
                lines.append(f"- {label} {len(ids)}" + (". " + ", ".join(ids) + ". " + recipients[key] if ids else ""))
            lines.append("")
    lines += runs(task, errors, plan_id=state.get("plan_id"))
    space = report.storage(task)
    lines += ["", "## Локальные файлы", "",
              f"Файлов {space['files']}, содержимое {space['bytes']} байт, "
              f"на диске {fmt(space['allocated_bytes'])} байт. Пропущено {space['skipped']}.",
              f"В tmp {space['section_bytes']['tmp']} байт, в mutation-backup "
              f"{space['section_bytes']['backups']} байт, во временных установках "
              f"{space['section_bytes']['installs']} байт.",
              "Оставь журнал, отчёты, использованные пакеты и резервные копии для ревью и восстановления. "
              "После завершения отдельно рассмотри временные копии с зависимостями, "
              "если на них нет ссылок и они больше не нужны. Ничего не удалено."]
    if run_sets:
        lines += [f"- Различных комплектов отчётов на ревью {len(run_sets)}. В каждом два списка и два отчёта Jest.",
                  f"- Различных отчётов замера покрытия {len(coverage_runs)}. Число запусков npm по ним не определить."]
    if errors:
        lines += ["", "Не удалось прочитать часть записей. Сверить " + ", ".join(sorted(set(errors))) + "."]
    lines += ["", "Сводка основана на локальных записях одного изменения. "
              "Она не подтверждает качество тестов, согласие на изменения или готовность архива.", ""]
    body = "\n".join(lines)
    if not save:
        return body
    # publish() already revalidated all evidence after writing, under the module lock.
    if not published:
        require(handoff.inspect(Path(state["module"]), state["change"]) == state, "Change modified during audit")
    if not published and clock and clock["seconds"] is not None:
        folder = io.local(task / "stage-times")
        folder.mkdir(mode=0o700, exist_ok=True)
        stamp = io.local(folder / (Path(save).stem + ".json"))
        if not stamp.exists():
            io.put(stamp, dict(clock, report=handoff.pc.digest(io.file(task / save))))
    io.put(output, body.encode("utf-8"))
    return dict(status, created=True)


def pause(root, change, clock):
    """Record a measured interval only. No approval or work is implied by a checkpoint."""
    with io.locked(root):
        state = handoff.inspect(root, change)
        require("begin" in state["current"] and "apply" not in state["current"],
                "Pause requires an active, undelivered Apply")
        start = state["reports"]["begin"]
        require(start.get("verified_start") and clock["started"] is not None,
                "Use the measured start of this Apply segment")
        data = delivery_clock(clock, start, state["reports"].get("apply"),
                              state["reports"].get("tests"), pausing=True)
        require(data.get("seconds") is not None and not data.get("overlap"), "Invalid segment boundaries")
        folder = io.local(Path(state["task"]) / "stage-times")
        folder.mkdir(exist_ok=True, mode=0o700)
        review = handoff.helper("test-review/scripts/review_scope.py")
        for path in folder.glob("segment-*.json"):
            old = io.load(path)
            if old.get("begin") == start["digest"] and old.get("ended", 0) > data["started"]:
                require(old.get("started") == data["started"], "Apply intervals overlap")
                return dict(existing=True, seconds=old["seconds"])
        data.update(begin=start["digest"], stage="apply-segment")
        io.put(folder / ("segment-" + review.digest(data) + ".json"), data)
        return dict(seconds=data["seconds"], route=state["route"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--probe", action="store_true", help="Inspect configured Jest on successful --begin")
    parser.add_argument("--snapshot", type=Path, help="Pre-edit plan_check snapshot in T")
    parser.add_argument("--init", action="store_true", help="Include an approved OpenSpec initialization")
    for kind in ("openspec", "validation"):
        parser.add_argument("--" + kind, help="Final Verify evidence relative to T")
    parser.add_argument("--base-spec", action="append", default=[])
    parser.add_argument("--show-ref", help="Optional show_ref from the combined coverage check for --deliver")
    parser.add_argument("--started", type=int, help="started from the first handoff of this stage")
    parser.add_argument("--wait", type=int, help="only measured seconds waiting for an answer")
    parser.add_argument("--explore-started", type=int)
    parser.add_argument("--explore-ended", type=int)
    parser.add_argument("--resumed", action="store_true")
    parser.add_argument("--run-inputs", nargs=5, metavar=("INT","UNIT","INT_LIST","UNIT_LIST","RUN"),
                        help="Bind selected reports, lists and coverage folder relative to T on --deliver")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--bind-copy", metavar="tmp/NAME")
    source.add_argument("--bind-package", metavar="tmp/NAME")
    parser.add_argument("--diagnose-package", action="store_true", help="Explicit partial mismatch only")
    parser.add_argument("--phases", help="JSON of measured disjoint Apply intervals in seconds")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", choices=("propose", "update"))
    mode.add_argument("--begin", metavar="BEGIN_FILENAME", help="Record a confirmed start and its snapshot")
    mode.add_argument("--verify", metavar="VERIFY_FILENAME", help="Publish Verify and save its audit")
    mode.add_argument("--deliver", metavar="KEY")
    mode.add_argument("--pause", action="store_true", help="Save current measured Apply interval before a pause")
    mode.add_argument("--package-check", metavar="tmp/NAME", help="Compare the unpacked local delivery inside T")
    parser.add_argument("--copy", action="store_true", help="Label the checked source as a filesystem copy")
    mode.add_argument("--audit", action="store_true", help="print Markdown without writing")
    mode.add_argument("--save-audit", metavar="VERIFY_FILENAME")
    mode.add_argument("--summary", action="store_true", help="Only local counters, no raw evidence or paths")
    args = parser.parse_args()
    require(not args.copy or args.package_check, "--copy requires --package-check")
    require(args.deliver or not (args.run_inputs or args.bind_copy is not None or
                                 args.bind_package is not None or args.diagnose_package),
            "Delivery inputs require --deliver")
    require(not args.probe or args.begin, "--probe requires --begin")
    require(args.show_ref is None or args.deliver, "--show-ref requires --deliver")
    clock = dict(timing(args.started, args.wait), kit=handoff.KIT_VERSION, schema=handoff.RECEIPT_VERSION)
    if args.explore_started is not None or args.explore_ended is not None:
        require(args.plan == "propose" and args.started and args.explore_started
                and 0 < args.explore_started <= args.started and (args.explore_ended is None
                or args.explore_started <= args.explore_ended <= args.started), "Invalid Explore interval")
        clock.update(explore_started=args.explore_started, explore_ended=args.explore_ended)
    if args.deliver or args.pause:
        clock["resumed"] = args.resumed
    elif args.resumed or args.phases is not None:
        raise ValueError("Apply timing requires --deliver")
    if args.phases is not None:
        clock["phases"] = handoff.helper("qa-explore/scripts/summary.py").phases(
            json.loads(args.phases, object_pairs_hook=io.unique), clock["seconds"], args.wait)
    require(not args.snapshot or args.plan, "--snapshot is for --plan")
    require(not args.plan or args.snapshot, "Use --snapshot with --plan")
    paths = dict(openspec=args.openspec, validation=args.validation, base_spec=args.base_spec)
    if args.openspec is not None or args.validation is not None or args.base_spec:
        require(args.verify and paths["openspec"] and paths["validation"],
                "For --verify final supply --openspec and --validation")
    else:
        paths = None
    require(not args.init or (args.snapshot and args.plan == "propose"), "Use --init only with an initial proposal")
    root = Path.cwd().resolve()
    if args.begin or args.verify:
        result = publish(root, args.change, "begin" if args.begin else "verify", args.begin or args.verify, clock, paths,
                         probe=args.probe)
    elif args.package_check:
        files = {}
        state = handoff.inspect(root, args.change, capture_files=files)
        require("begin" in state.get("current", ()), "Check a confirmed active Apply first")
        delivery = handoff.helper("qa-explore/scripts/delivery.py")
        body = delivery.reference(args.package_check, args.copy)
        result = delivery.package(state, body, files, handoff.helper("qa-apply/scripts/mutation_runner.py"))
        conflict = delivery.snapshot_conflict(state, body, result, handoff, io)
        result["previous_snapshot_conflict"] = conflict
        result["reference"] = body
        if result["status"] != "mismatch" and not conflict:
            result["bind_args"] = ["--bind-copy" if args.copy else "--bind-package", args.package_check]
        else:
            result["copy_destination"] = delivery.new_copy(Path(state["task"]), state["delivery"]["key"])
            result["next_action"] = "Compare a fresh separate copy after all changes including tasks.md"
        result["requires_package"] = result["required"] and result["status"] != "verified"
        result["delivery_limit"] = ("fix" if conflict or result["status"] == "mismatch" else
                                    "partial" if result["requires_package"] else "check-other-conditions")
        result["lockfiles"] = [f for f in ("package-lock.json", "npm-shrinkwrap.json") if f in files]
        print(json.dumps(result, ensure_ascii=False))
        return int(result["delivery_limit"] == "fix")
    elif args.pause:
        result = pause(root, args.change, clock)
    elif args.deliver:
        result = deliver(dict(module=str(root), change=args.change), args.deliver, clock, show_ref=args.show_ref,
                         run_inputs=args.run_inputs, bind_copy=args.bind_copy, bind_package=args.bind_package,
                         diagnose_package=args.diagnose_package)
    elif args.plan:
        snapshot, timeline = {}, {}
        state = handoff.inspect(root, args.change, capture_snapshot=snapshot, history=timeline)
        result = plan(state, args.plan, clock, snapshot, args.snapshot, args.init, history=timeline.get("plan", []))
    else:
        state = handoff.inspect(root, args.change, refresh=bool(args.save_audit))
        if args.summary:
            print(json.dumps(audit(state, portable=True), allow_nan=False))
            return 0
        if args.audit:
            print(audit(state), end="")
            return 0
        result = audit(state, args.save_audit, clock)
    print(json.dumps(result, ensure_ascii=False))
    return int(result.get("status") == "changes")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RuntimeError, OverflowError) as err:
        if "--summary" in sys.argv:
            sys.exit("Summary unavailable. Check local records.")
        sys.exit("Check unavailable: " + str(err))
