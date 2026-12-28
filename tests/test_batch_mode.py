"""Offline tests. Project scripts, Node and Jest never run in these fixtures."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def helper(path):
    source = importlib.util.spec_from_file_location(path.stem, ROOT / "skills" / path)
    instance = importlib.util.module_from_spec(source)
    source.loader.exec_module(instance)
    return instance


runner = helper(Path("qa-apply/scripts/mutation_runner.py"))
reader = helper(Path("unit-tests/scripts/spec_coverage.py"))


class BatchMode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "sample"
        self.task = self.home / "task"
        self.task.mkdir()
        begin = self.task / "begin.md"
        begin.write_text("started\nFixture only\n")
        self.state = dict(module=str(self.root), task=str(self.task), change="check", plan_id="v1",
                          state_id="s1", files_id="f1", reports={"begin": {"path": str(begin)}})
        # The full-suite guard inspects the active plan before loading any project config.
        plan = self.home / "plan"
        plan.mkdir()
        (plan / "tasks.md").write_text("## unit: add\n- [ ] 1 «to» / «one» - `add.test.js`\n")
        self.state["directory"] = str(plan)
        self.jest = self.root / "node_modules/jest"
        (self.jest / "bin").mkdir(parents=True)
        (self.jest / "bin/jest.js").touch()
        circus = self.jest.parent / "jest-circus"
        circus.mkdir()
        (circus / "runner.js").touch()
        self.version("27.5.1")
        for level in ("int", "unit"):
            (self.root / (level + ".cjs")).write_text("throw Error('must never be loaded')")
        self.scripts = {"test:int": "jest --config int.cjs", "test:unit": "jest --config=unit.cjs"}
        self.package()
        self.patch(mock.patch.dict(os.environ, NODE_OPTIONS=""))
        self.patch(mock.patch.object(runner.io.shutil, "which", return_value=sys.executable))
        self.patch(mock.patch.object(runner.subprocess, "Popen", side_effect=AssertionError("unexpected process")))

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def package(self):
        (self.root / "package.json").write_text(json.dumps(dict(scripts=self.scripts)))

    def version(self, version):
        (self.jest / "package.json").write_text(json.dumps(dict(name="jest", version=version)))

    def test_dependency_walk_preserves_fingerprint_and_does_not_cache_by_size_or_time(self):
        base = self.jest.parent
        internal = base / ".bin" / "jest"
        internal.parent.mkdir()
        internal.symlink_to("../jest/bin/jest.js")
        artifact = self.jest / "bin/jest.js"
        artifact.write_bytes(b"one")
        mapping = {str(p.relative_to(base)): "link:" + os.readlink(p) if p.is_symlink()
                   else runner.io.sha(p.read_bytes()) for p in base.rglob("*") if p.is_file()}
        signed = runner.io.dependency_hash(self.root)
        self.assertEqual(signed, runner.io.key(mapping))
        date = artifact.stat().st_mtime_ns
        artifact.write_bytes(b"two")
        os.utime(artifact, ns=(date, date))
        self.assertNotEqual(signed, runner.io.dependency_hash(self.root))
        (base / "outside").symlink_to(self.task, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "External dependency"):
            runner.io.dependency_hash(self.root)

    def test_two_groups_read_one_manifest_and_source_within_a_single_preview(self):
        spec, tasks = self.setup_jobs()
        reads = []
        original = Path.read_bytes
        with mock.patch.object(Path, "read_bytes", lambda p: reads.append(p) or original(p)), \
                mock.patch.object(runner.io, "load", wraps=runner.io.load) as load:
            jobs = runner.groups(self.root, spec, tasks)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(reads.count(self.root / "add.js"), 1)
        self.assertEqual(reads.count(self.root / "add.test.js"), 1)
        self.assertEqual(load.call_args_list.count(mock.call(self.root / "package.json")), 1)
        (self.root / "add.js").write_text("no longer the same source")
        with self.assertRaises(ValueError):
            runner.groups(self.root, spec, tasks)

    def test_probe_is_static_and_read_only(self):
        initial = set(self.home.rglob("*"))
        result = runner.probe(self.root)
        self.assertEqual(result["candidates"], {"int": "circus27", "unit": "circus27"})
        self.assertEqual(result["suite_evidence"], "both")
        self.assertFalse(result["executed"])
        self.assertEqual(initial, set(self.home.rglob("*")))
        self.version("30.2.0")
        self.assertEqual(runner.probe(self.root)["candidates"]["unit"], "native-check-required")
        self.assertEqual(runner.automatic_adapter(self.root, "30.2.0"), "native")

    def test_record_needs_current_begin_and_never_overwrites(self):
        with self.assertRaises(ValueError):
            runner.record_probe(self.root, "check")
        self.assertFalse((self.task / "mutation-probes").exists())
        with mock.patch.object(runner, "check_route", return_value=self.state):
            first = runner.record_probe(self.root, "check")
            second = runner.record_probe(self.root, "check")
        self.assertNotEqual(first["record"], second["record"])
        self.assertEqual(runner.io.load(self.task / first["record"]), first)
        self.assertEqual(first["begin"], "begin.md")

    def test_hooks_wrappers_and_missing_script_are_level_specific(self):
        for key, value in (("pretest:int", "sensitive"), ("test:int", "node sensitive"),
                           ("test:int", None), ("test:int", "jest --config missing.cjs")):
            with self.subTest(key=key, value=value):
                self.scripts = {**{"test:unit": "jest", "test:int": "jest"}, key: value}
                self.package()
                result = runner.probe(self.root)
                self.assertEqual(result["candidates"], {"int": "individual", "unit": "circus27"})
                self.assertEqual(result["suite_evidence"], "unit")
                self.assertTrue(result["reasons"]["int"])
                self.assertNotIn("sensitive", json.dumps(result))

    def test_unsupported_version_missing_circus_or_shared_jest(self):
        self.version("27.4.0")
        result = runner.probe(self.root)
        self.assertIn("Unsupported", result["reasons"]["int"][0])
        self.assertIsNone(result["suite_evidence"])
        with self.assertRaises(ValueError):
            runner.automatic_adapter(self.root, "27.4.0")
        self.version("27.5.1")
        (self.jest.parent / "jest-circus").rename(self.home / "other")
        self.assertIn("jest-circus", runner.probe(self.root)["reasons"]["unit"][0])
        shared = self.home / "node_modules"
        self.jest.parent.rename(shared)
        for linked in (False, True):
            if linked:
                self.jest.parent.symlink_to(shared, target_is_directory=True)
            result = runner.probe(self.root)
            self.assertEqual(set(result["candidates"].values()), {"individual"})
            self.assertIsNone(result["version"])
            self.assertIn("module-local", result["reasons"]["unit"][0])

    def setup_jobs(self):
        (self.root / "add.js").write_text("module.exports = x => x+1")
        (self.root / "add.test.js").write_text("expect(add(1)).toBe(2)\nexpect(add(2)).toBe(3)")
        tasks = {str(n): dict(level="unit", file="add.test.js", name="add to " + str(n),
                 title=str(n), ancestors=["add", "to"]) for n in (1, 2)}
        groups = [dict(source="add.js", before="x+1", after="x-1", reuse="exact",
                       targets=[dict(task=str(n), matcher="toBe", line=n, then="addition by one")])
                  for n in (1, 2)]
        return dict(plan_id="v1", adapter="auto", groups=groups), tasks

    def test_configure_is_a_verb_but_actual_runner_inputs_are_protected(self):
        spec, tasks = self.setup_jobs()
        group = spec["groups"][0]
        for name in ("configureDiscount.ts", "reconfigure.ts", "src/configuredPrice.ts",
                     "app.config.ts", "APIConfig.js", "config.js", "myconfig.js", "jest.config.cjs",
                     "setupTests.js", "__mocks__/foo.ts", "add.test.js", "int.cjs", "prologue.js"):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.name != "add.test.js":
                    path.write_text("const add = x => x+1")
                if name == "prologue.js":
                    manifest = self.root / "package.json"
                    package = json.loads(manifest.read_text())
                    package["jest"] = {"setupFilesAfterEnv": ["<rootDir>/prologue.js"]}
                    manifest.write_text(json.dumps(package))
                group["source"] = name
                if name in ("configureDiscount.ts", "reconfigure.ts", "src/configuredPrice.ts"):
                    self.assertEqual(runner.groups(self.root, spec, tasks)[0]["source"], name)
                else:
                    with self.assertRaisesRegex(ValueError, "implementation source"):
                        runner.groups(self.root, spec, tasks)

    def test_custom_json_runner_paths_and_transforms_are_protected(self):
        spec, tasks = self.setup_jobs()
        self.scripts["test:unit"] = "jest --config jest/unit.json"
        self.package()
        (self.root / "jest").mkdir()
        config = self.root / "jest/unit.json"
        (self.root / "configureDiscount.ts").write_text("const add = x => x+1")
        spec["groups"][0]["source"] = "configureDiscount.ts"
        for key, value in (("setupFilesAfterEnv", ["<rootDir>/configureDiscount.ts"]),
                           ("runner", "./configureDiscount.ts"),
                           ("transform", {"pattern": ["<rootDir>/configureDiscount.ts", {}]})):
            config.write_text(json.dumps({"rootDir": "..", key: value}))
            with self.assertRaisesRegex(ValueError, "implementation source"):
                runner.groups(self.root, spec, tasks)

    def test_preview_suggests_only_matching_groups_without_merging(self):
        spec, tasks = self.setup_jobs()
        jobs = runner.groups(self.root, spec, tasks)
        batch = dict(preview="token", jobs=jobs, reuse=[None, None], original_groups=2)
        preview = runner.overview(batch)
        self.assertEqual(preview["adapter"], "circus27")
        self.assertEqual(len(preview["extra_helpers"]), 2)
        self.assertEqual(preview["planned_launches"], 6)
        self.assertEqual(preview["review_before_combining"], [dict(tasks=["1", "2"], possible_savings=3)])
        for field in ("after", "before", "source", "level", "file", "reuse"):
            changed = [jobs[0], dict(jobs[1], **{field: "other"})]
            self.assertFalse(runner.overview(dict(batch, jobs=changed))["review_before_combining"])
        merged = runner.groups(self.root, dict(spec, combine=True), tasks)
        self.assertEqual(len(merged), 1)
        self.assertEqual([t["task"] for t in merged[0]["targets"]], ["1", "2"])
        self.version("29.7.0")
        self.assertEqual(runner.groups(self.root, dict(spec, adapter="native"), tasks)[0]["adapter"], "native")

    def test_rejected_first_config_keeps_manual_route(self):
        spec, tasks = self.setup_jobs()
        batch = dict(preview="token", jobs=runner.groups(self.root, spec, tasks), command=["node"],
                     reuse=[None, None])
        args = argparse.Namespace(execute="token", fresh=False, timeout=1)
        with mock.patch.object(runner.legacy, "configuration", side_effect=ValueError("sensitive")):
            with self.assertRaises(ValueError):
                runner.execute(self.state, spec, batch, args)
        self.assertIsNone(runner.io.latest_run(self.task, "begin.md"))
        stopped = runner.io.load(next(self.task.glob("mutation-runs/*/stopped.json")))
        self.assertEqual((stopped["planned_launches"], stopped["launches"]), (6, 0))
        self.assertNotIn("sensitive", json.dumps(stopped))

    def test_guard_cached_targets_shown_for_all_global_merges(self):
        spec, tasks = self.setup_jobs()
        jobs = runner.groups(self.root, spec, tasks)
        other = [dict(job, after="x-2", targets=[dict(t, task="other" + t["task"]) for t in job["targets"]])
                 for job in jobs]
        batch = dict(preview="token", jobs=jobs + other, reuse=[None, None, {"id": 3}, {"id": 4}],
                     original_groups=4)
        entries = runner.overview(batch)["review_before_combining"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["possible_savings"], 3)
        self.assertEqual(entries[1]["cached_tasks"], ["other1", "other2"])
        self.assertIsNone(entries[1]["possible_savings"])
        self.assertTrue(entries[1]["manual_grouping"])
        batch["reuse"][0] = {"id": 1}
        mixed = runner.overview(batch)["review_before_combining"][0]
        self.assertEqual(mixed["tasks"], ["1", "2"])
        self.assertEqual(mixed["cached_tasks"], ["1"])
        self.assertIsNone(mixed["possible_savings"])
        merged = runner.groups(self.root, dict(spec, combine=True), tasks)
        self.assertIsNone(runner.overview(dict(batch, jobs=merged, prior_cache=True,
                                               original_groups=2, reuse=[None]))["saved_by_grouping"])

    def test_guard_fresh_config_failure_allows_first_manual_route_but_revokes_prior(self):
        spec, tasks = self.setup_jobs()
        jobs = runner.groups(self.root, spec, tasks)
        for job in jobs:
            job["key"] = runner.io.key(job)
        batch = dict(preview="token", jobs=jobs, command=["node"], reuse=[None, None])
        args = argparse.Namespace(execute="token", fresh=True, timeout=1)
        with mock.patch.object(runner.legacy, "configuration", side_effect=ValueError("rejected")):
            with self.assertRaisesRegex(ValueError, "rejected"):
                runner.execute(self.state, spec, batch, args)
            self.assertIsNone(runner.io.latest_run(self.task, "begin.md"))
            self.assertFalse((self.task / "mutations.md").exists())
            rid = "1" * 32
            previous = runner.io.folder(self.task, "mutation-runs", rid, create=True)
            receipt = dict(id=rid, begin="begin.md", lines={"1": 1, "2": 2})
            runner.io.put(previous / "plan.json", spec)
            runner.io.put(previous / "result.json", receipt)
            runner.io.journal(self.task, "QM-START | begin.md | " + rid)
            runner.io.journal(self.task, "QM-RUN | " + rid + " | " + runner.io.key(receipt))
            self.assertEqual(runner.io.latest_run(self.task, "begin.md"), rid)
            with self.assertRaisesRegex(ValueError, "rejected"):
                runner.execute(self.state, spec, batch, args)
            with self.assertRaisesRegex(ValueError, "did not complete"):
                runner.io.latest_run(self.task, "begin.md")
            self.assertIn("QM-TRY | ", (self.task / "mutations.md").read_text())

    def test_partial_review_allows_only_requested_evidence(self):
        for action, apply, verify, allowed in (
                ("collect-evidence", "partial", "discussion", True),
                ("team-decision", "partial", "discussion", False),
                ("inspect-verify", "partial", "discussion", False),
                ("collect-evidence", "done", "discussion", False),
                ("collect-evidence", "partial", None, True),
                ("collect-evidence", "partial", "final", False)):
            reports = dict(plan=dict(result="ok"), begin=dict(result="started"),
                           apply=dict(result=apply), tests=dict(result="ok"))
            if verify:
                reports["verify"] = dict(result=verify)
            state = dict(self.state, current=list(reports), reports=reports, route=dict(action=action))
            with self.subTest(action=action, apply=apply, verify=verify), \
                    mock.patch.object(runner.handoff, "inspect", return_value=state):
                if allowed:
                    self.assertEqual(runner.check_route(self.root, "check"), state)
                else:
                    with self.assertRaises(ValueError):
                        runner.check_route(self.root, "check")

    def test_guard_only_pending_test_work_or_facts_after_verify(self):
        for action, category, verify in (
                ("qa-update", "plan_fixes", False), ("team-decision", "decisions", True),
                ("collect-evidence", "evidence", False), ("qa-apply", "test_fixes", False),
                ("collect-evidence", "evidence", True), ("inspect-findings", "unclassified", False)):
            reports = dict(plan=dict(result="ok"), begin=dict(result="started"), apply=dict(result="done"),
                           tests=dict(result="limited", categories={category: ["T1"]}))
            if verify:
                reports["verify"] = dict(result="discussion")
            current = list(reports)
            route = runner.handoff.route(reports, current, dict(issues=[], pending=[], open=[]), "v1")
            state = dict(self.state, current=current, reports=reports, route=route)
            self.assertEqual(route["action"], action)
            with self.subTest(action=action), mock.patch.object(runner.handoff, "inspect", return_value=state):
                if action in ("qa-update", "team-decision", "qa-verify"):
                    with self.assertRaisesRegex(ValueError, "No pending test changes"):
                        runner.check_route(self.root, "check")
                else:
                    self.assertEqual(runner.check_route(self.root, "check"), state)

    def test_failed_phase_is_counted_without_credit(self):
        spec, tasks = self.setup_jobs()
        jobs = runner.groups(self.root, dict(spec, adapter="native"), tasks)
        for job in jobs:
            job["key"] = runner.io.key(job)
        batch = dict(preview="token", jobs=jobs, command=["node"], reuse=[None, None])
        args = argparse.Namespace(execute="token", fresh=False, timeout=1)
        with mock.patch.object(runner, "check_route", return_value=self.state), \
                mock.patch.object(runner.io, "timed_process", return_value=(2, 0.3)):
            with self.assertRaisesRegex(ValueError, "Unexpected Jest exit"):
                runner.execute(self.state, spec, batch, args)
        record = runner.io.load(next(self.task.glob("mutation-runs/*/stopped.json")))
        self.assertEqual(record["launches"], 1)
        self.assertEqual(record["attempts"][0]["phase"], "before")
        self.assertEqual(record["attempts"][0]["seconds"], 0.3)
        self.assertFalse(list(self.task.glob("mutation-runs/*/result.json")))
        self.assertEqual((self.root / "add.js").read_text(), "module.exports = x => x+1")

    def phase_process(self, job, phases, *, start_ms=None):
        test = self.root / job["file"]

        def fake_phase(argv, root, log, timeout):
            report = Path(argv[-1].split("=", 1)[1])
            phases.append(report.stem)
            red = report.stem == "during"
            self.assertIn("x-1" if red else "x+1", (root / "add.js").read_text())
            self.assertIn("^(" + "|".join(t["name"] for t in job["targets"]) + ")$", argv)
            rows = []
            status = "failed" if red else "passed"
            for t in job["targets"]:
                failure = dict(matcherResult=dict(name="toBe", **{"pass": False}))
                message = f"at expect ({test}:{t['line']}:3)"
                rows.append(dict(fullName=t["name"], status=status, ancestorTitles=t["ancestors"],
                            title=t["title"], location=dict(line=t["line"], column=1), failing=False,
                            invocations=1, numPassingAsserts=int(not red), failureDetails=[failure] if red else [],
                            failureMessages=[message] if red else []))
            started = time.time_ns() // 1_000_000 if start_ms is None else start_ms
            runner.io.put(report, dict(success=not red, numFailedTests=len(rows) if red else 0,
                          numFailedTestSuites=int(red), numPassedTests=0 if red else len(rows),
                          startTime=started + len(phases) - 1,
                          numRuntimeErrorTestSuites=0, numTotalTestSuites=1, numTotalTests=len(rows),
                          testResults=[dict(name=str(test), status=status, assertionResults=rows)]))
            return int(red), 0.1

        return fake_phase

    def test_exact_three_phases_for_each_merged_target(self):
        spec, tasks = self.setup_jobs()
        job, = runner.groups(self.root, dict(spec, combine=True, adapter="native"), tasks)
        job["key"] = runner.io.key(job)
        phases = []
        fake_phase = self.phase_process(job, phases)
        attempts = []
        with mock.patch.object(runner.io, "timed_process", side_effect=fake_phase):
            result = runner.measure(self.state, job, ["node"], 1, attempts)
        self.assertEqual(phases, ["before", "during", "after"])
        self.assertEqual([a["code"] for a in attempts], [0, 1, 0])
        receipt = runner.recheck(self.state, job, result)
        self.assertEqual(receipt["proof"]["tests"], {"add to 1": "toBe", "add to 2": "toBe"})
        self.assertFalse(runner.unfinished(self.task))
        self.assertEqual((self.root / "add.js").read_text(), "module.exports = x => x+1")

    def test_batch_never_credits_three_ordered_but_stale_reports(self):
        spec, tasks = self.setup_jobs()
        job, = runner.groups(self.root, dict(spec, combine=True, adapter="native"), tasks)
        job["key"] = runner.io.key(job)
        phases = []
        with mock.patch.object(runner.io, "timed_process", side_effect=self.phase_process(job, phases, start_ms=1)):
            with self.assertRaisesRegex(ValueError, "устарел"):
                runner.measure(self.state, job, ["node"], 1, [])
        self.assertEqual(phases, list(runner.PHASES))
        self.assertFalse(list(self.task.glob("mutation-backup/*/proof.json")))
        self.assertFalse(runner.unfinished(self.task))
        self.assertEqual((self.root / "add.js").read_text(), "module.exports = x => x+1")

    def test_resume_keeps_scope_revalidates_checkpoint_and_requires_new_assessment(self):
        spec, _ = self.setup_jobs()
        spec["adapter"] = "native"
        folder = self.root / "openspec/changes/check"
        (folder / "specs/add").mkdir(parents=True)
        (folder / "specs/add/spec.md").write_text(
            "## ADDED Requirements\n### Requirement: to\nAddition SHALL increment.\n" +
            "".join(f"#### Scenario: {n}\n- **WHEN** input {n}\n- **THEN** output {n+1}\n" for n in (1, 2)))
        (folder / "proposal.md").write_text("add")
        (folder / "design.md").write_text(
            'coverage-policy: {"combined":{"files":["add.js"],"goals":{"lines":95},"baseline":{}}}\n'
            '## Existing Tests\nVerify both add cases.\n')
        tasks = folder / "tasks.md"
        tasks.write_text("## unit: add\n" + "".join(
            f"- [ ] {n} «to» / «{n}» - `add.test.js`\n" for n in (1, 2)))
        self.patch(mock.patch.dict(os.environ, QA_WORK_ROOT=str(self.home / "work")))
        initial = runner.handoff.inspect(self.root, "check")
        self.task = Path(initial["task"])
        self.task.mkdir(parents=True)
        review = runner.handoff.helper("test-review/scripts/review_scope.py")
        flow = runner.handoff.helper("qa-explore/scripts/workflow.py")
        info, _ = review.prepare(self.root, "check")
        Path(info["draft"]).write_text("ok\nindependent: yes\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]) + "\n")
        review.submit(self.root, "check", False, info["key"], None, "plan")
        name = Path(runner.handoff.inspect(self.root, "check")["next"]["begin"]).name
        (self.task / ("draft-" + name)).write_text("started\nApproved fixture\n")
        flow.publish(self.root, "check", "begin", name, flow.timing(None))
        files = {}
        state = runner.check_route(self.root, "check", capture_files=files)
        begin = Path(state["reports"]["begin"]["path"]).name
        spec["plan_id"] = state["plan_id"]
        runner.io.put(self.task / "mutation-plan.json", spec)
        with mock.patch.object(runner.pc, "inventory", side_effect=AssertionError("repeated scan")):
            batch = runner.prepare(state, spec, False, files)
        self.assertIn("openspec/changes/check/tasks.md", files)
        args = argparse.Namespace(execute=batch["preview"], fresh=False, timeout=1, progress=False, accept=True)
        phases = []
        first = self.phase_process(batch["jobs"][0], phases)

        def stop(*values):
            if len(phases) == 3:
                raise InterruptedError("fixture")
            return first(*values)

        with mock.patch.object(runner.io, "timed_process", side_effect=stop):
            with self.assertRaisesRegex(InterruptedError, "fixture"):
                runner.execute(state, spec, batch, args)
        self.assertFalse(runner.unfinished(self.task))
        with self.assertRaisesRegex(ValueError, "preview all targets"):
            runner.io.latest_run(self.task, begin)
        with self.assertRaisesRegex(ValueError, "preview all targets"):
            runner.assess(state, next(self.task.glob("mutation-runs/*/stopped.json")).parent, args)
        with self.assertRaisesRegex(ValueError, "missing batch targets"):
            runner.prepare(state, dict(spec, groups=spec["groups"][1:]), False)
        retry = runner.prepare(state, spec, False)
        info = runner.overview(retry)
        self.assertEqual(info["retry_of"], next(self.task.glob("mutation-runs/*/stopped.json")).parent.name)
        self.assertEqual((info["cached_groups"], info["planned_launches"]), (1, 3))
        with self.assertRaisesRegex(ValueError, "Stale preview"):
            runner.execute(state, spec, retry, args)
        args.execute = info["preview"]
        with mock.patch.object(runner.io, "timed_process", side_effect=self.phase_process(retry["jobs"][1], phases)):
            result = runner.execute(state, spec, retry, args)
        self.assertEqual(phases, list(runner.PHASES) * 2)
        run = Path(result["assessment"]).parent
        self.assertEqual(runner.io.latest_run(self.task, begin), run.name)
        with self.assertRaisesRegex(ValueError, "Missing semantic"):
            runner.assess(state, run, args)
        runner.io.put(run / "assessment.json", {n: dict(verified=True, reason="Fixture changes the sum by two")
                                                for n in ("1", "2")})
        reports = dict(state["reports"], apply=dict(result="partial"), tests=dict(result="ok"),
                       verify=dict(result="discussion"))
        restricted = dict(state, current=list(reports), reports=reports, route=dict(action="collect-evidence"))
        with self.assertRaisesRegex(ValueError, "Evidence only"):
            runner.assess(restricted, run, args)
        self.assertNotIn("[x]", tasks.read_text())
        self.assertEqual(runner.assess(state, run, args)["tasks"], ["1", "2"])
        self.assertEqual(tasks.read_text().count("[x]"), 2)
        runner.io.journal(self.task, "QM-START | " + begin + " | " + "8"*32 + " | 1,2")
        with self.assertRaisesRegex(ValueError, "did not complete"):
            runner.assess(state, run, args)
        with self.assertRaisesRegex(ValueError, "did not complete"):
            runner.io.delivery(state)

    def test_first_route_failure_before_attempt_does_not_start_a_batch(self):
        spec, tasks = self.setup_jobs()
        batch = dict(preview="token", jobs=runner.groups(self.root, dict(spec, adapter="native"), tasks),
                     command=["node"], reuse=[None, None])
        args = argparse.Namespace(execute="token", fresh=False, timeout=1)
        with mock.patch.object(runner, "check_route", return_value=dict(self.state, state_id="changed")):
            with self.assertRaisesRegex(ValueError, "changed between groups"):
                runner.execute(self.state, spec, batch, args)
        self.assertIsNone(runner.io.latest_run(self.task, "begin.md"))
        self.assertFalse((self.task / "mutations.md").exists())

    def test_pending_source_requires_exact_recovery_without_credit(self):
        spec, tasks = self.setup_jobs()
        job = runner.groups(self.root, spec, tasks)[0]
        source = self.root / job["source"]
        original = source.read_bytes()
        folder, meta = runner.io.backups(self.state, job)
        runner.io.journal(self.task, "QM-START | begin.md | " + "7"*32 + " | 1,2")
        runner.io.journal(self.task, "АКТИВНА | " + runner.io.marker(meta))
        self.assertFalse((folder / "exchange").exists())
        runner.io.exchange(source, folder / "source.mutant")
        self.assertEqual((folder / "source.mutant").read_bytes(), original)
        self.assertEqual((folder / "source.orig").read_bytes(), original)
        self.assertTrue(runner.unfinished(self.task))
        mutant = source.read_bytes()
        source.write_bytes(b"other writer")
        with self.assertRaisesRegex(ValueError, "Unexpected edit"):
            runner.io.recover(self.state, folder.name)
        self.assertEqual(source.read_bytes(), b"other writer")
        source.write_bytes(mutant)
        result = runner.io.recover(self.state, folder.name)
        self.assertEqual(result["status"], "restored_without_credit")
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual((folder / "source.mutant").read_bytes(), mutant)
        self.assertFalse(runner.unfinished(self.task))
        self.assertEqual(runner.io.required_tasks(self.task, "begin.md"), {"1", "2"})
        with self.assertRaisesRegex(ValueError, "did not complete"):
            runner.io.latest_run(self.task, "begin.md")

    def test_interruption_before_swap_and_recovery_of_older_separate_slot(self):
        spec, tasks = self.setup_jobs()
        job = runner.groups(self.root, spec, tasks)[0]
        source = self.root / job["source"]
        original = source.read_bytes()
        for legacy in (False, True):
            folder, meta = runner.io.backups(self.state, job)
            if legacy:
                meta.pop("shared_slot")
                (folder / "meta.json").write_text(json.dumps(meta))
                runner.io.prepare_slot(source, folder / "exchange", (folder / "source.mutant").read_bytes())
                runner.io.exchange(source, folder / "exchange")
            runner.io.journal(self.task, "АКТИВНА | " + runner.io.marker(meta))
            self.assertEqual(runner.io.recover(self.state, folder.name)["status"], "restored_without_credit")
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(runner.unfinished(self.task))

    def fake_suite(self, args, root, log, timeout, shared=False, incomplete=False):
        path = Path(args[-1].split("=", 1)[1])
        test = str(root / (("shared" if shared else path.stem) + ".test.js"))
        row = dict(fullName="math add", status="passed", location=dict(line=1, column=1),
                   ancestorTitles=["math"], title="add")
        if incomplete:
            row.pop("title")
        runner.io.put(path, dict(success=True, wasInterrupted=False, numPassedTests=1, numPassedTestSuites=1,
                      numTotalTestSuites=1, numTotalTests=1,
                      testResults=[dict(name=test, status="passed", assertionResults=[row])]))
        prefix = path.name + "." + runner.io.sha(test.encode())
        runner.io.put(path.parent / (prefix + ".circus.json"),
                      dict(path=test, rows=[dict(row, invocations=1, failureDetails=[])]))
        runner.io.put(path.parent / (prefix + ".assertions.json"), [dict(fullName=row["fullName"], count=1)])
        return 0, 0.15

    def test_guard_identical_normalized_flags_block_both_before_execution(self):
        args = argparse.Namespace(change="check", suite_evidence="both", timeout=1)
        for left, right in (("jest", "jest --ci"), ("jest -c int.cjs", "jest --config=./int.cjs -i")):
            self.scripts = {"test:int": left, "test:unit": right}
            self.package()
            result = runner.probe(self.root)
            self.assertIsNone(result["suite_evidence"])
            for level in ("int", "unit"):
                self.assertIn(runner.SAME_SUITE, result["reasons"][level])
                self.assertEqual(result["candidates"][level], "individual")
            with mock.patch.object(runner, "check_route", return_value=self.state):
                with self.assertRaisesRegex(ValueError, "Identical normalized"):
                    runner.suite_evidence(self.root, args)
        self.assertFalse((self.task / "suite-runs").exists())

    def test_guard_different_configs_cannot_credit_overlapping_files(self):
        args = argparse.Namespace(change="check", suite_evidence="both", timeout=1)
        with mock.patch.object(runner, "check_route", return_value=self.state), \
                mock.patch.object(runner.legacy, "configuration", return_value=[]), \
                mock.patch.object(runner.io, "timed_process", side_effect=lambda *a: self.fake_suite(*a, shared=True)):
            with self.assertRaisesRegex(ValueError, "overlapping"):
                runner.suite_evidence(self.root, args)
        self.assertEqual(len(list(self.task.glob("suite-runs/*/timing.json"))), 2)
        self.assertEqual(len(list(self.task.glob("suite-runs/*/measurements.json"))), 1)

    def test_guard_missing_test_title_never_creates_receipt(self):
        args = argparse.Namespace(change="check", suite_evidence="unit", timeout=1)
        with mock.patch.object(runner, "check_route", return_value=self.state), \
                mock.patch.object(runner.legacy, "configuration", return_value=[]), \
                mock.patch.object(runner.io, "timed_process", side_effect=lambda *a: self.fake_suite(*a, incomplete=True)):
            with self.assertRaisesRegex(ValueError, "Неполный результат теста"):
                runner.suite_evidence(self.root, args)
        self.assertFalse(list(self.task.glob("suite-runs/*/measurements.json")))

    def test_guard_full_suites_keep_raw_and_bound_reports_and_separate_timing(self):
        args = argparse.Namespace(change="check", suite_evidence="both", timeout=1)
        with mock.patch.object(runner, "check_route", return_value=self.state) as route, \
                mock.patch.object(runner.legacy, "configuration", return_value=[]), \
                mock.patch.object(runner.io, "timed_process", side_effect=self.fake_suite):
            result = runner.suite_evidence(self.root, args)
        self.assertEqual(list(result["paths"]), ["integration", "unit"])
        self.assertEqual(route.call_count, 3)
        for level, relative in result["paths"].items():
            path = self.task / relative
            data = reader.read_run(path)
            self.assertFalse(reader.tests_from_jest(data, str(path), int(level == "unit"))[1])
            self.assertEqual(data["testResults"][0]["assertionResults"][0]["numPassingAsserts"], 1)
            timing = runner.io.load(path.parent / "timing.json")
            self.assertEqual((timing["level"], timing["seconds"], timing["code"]), (level, 0.15, 0))
            next(path.parent.glob("*.assertions.json")).write_text("[]")
            with self.assertRaises(ValueError):
                reader.read_run(path)

    def test_changed_module_blocks_each_suite_receipt_and_further_launches(self):
        args = argparse.Namespace(change="check", suite_evidence="both", timeout=1)
        for boundary in (1, 2):
            states = [self.state] * boundary + [dict(self.state, state_id="changed")]
            with self.subTest(boundary=boundary), mock.patch.object(runner, "check_route", side_effect=states), \
                    mock.patch.object(runner.legacy, "configuration", return_value=[]), \
                    mock.patch.object(runner.io, "timed_process", side_effect=self.fake_suite) as launch:
                with self.assertRaisesRegex(ValueError, "Module changed during suite"):
                    runner.suite_evidence(self.root, args)
                self.assertEqual(launch.call_count, boundary)
                self.assertEqual(len(list(self.task.glob("suite-runs/*/measurements.json"))), boundary - 1)
