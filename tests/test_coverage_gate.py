"""Coverage, discovery and assertions on disposable, local files."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from test_mutation_proof import coverage_map


def helper(name):
    path = Path(__file__).resolve().parents[1] / "skills/unit-tests/scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


gate = helper("coverage_gate")
scenarios = helper("spec_coverage")
mutations = helper("mutation_check")


class ManualListReuse(unittest.TestCase):
    """Two genuine handoff levels. Only the Jest data and executable files are synthetic."""

    def setUp(self):
        import test_workflow
        self.flow = test_workflow
        self.example = test_workflow.Delivery()
        self.example.setUp(with_integration=False)
        self.addCleanup(self.example.doCleanups)
        self.root, self.task = self.example.root, self.example.task
        self.source = self.root / "price.js"
        self.config = self.root / "int.cjs"
        self.config.write_text("throw Error('must never be loaded')")
        (self.root / "package.json").write_text(json.dumps(dict(scripts={
            "test:unit": "jest", "test:int": "jest --config int.cjs"})))
        self.dependency = self.root / "node_modules/jest/bin/jest.js"
        self.dependency.parent.mkdir(parents=True, exist_ok=True)
        self.dependency.write_text("throw Error('fixture')")
        (self.root.parent / "node").symlink_to(sys.executable)
        env = mock.patch.dict(os.environ, PATH=str(self.root.parent), NODE_OPTIONS="")
        env.start()
        self.addCleanup(env.stop)
        self.tasks = self.example.tasks
        self.tasks.write_text(self.tasks.read_text() +
            "## 2. integration: cost\n- [ ] 2.1 «Price» / «Apply» - `apply.test.js`, verify result\n")
        spec = self.example.folder / "specs/cost/spec.md"
        self.raw = "- **WHEN** input 2\n- **THEN** output 4"
        spec.write_text(spec.read_text() + "#### Scenario: Apply\n" + self.raw + "\n")
        (self.root / "apply.test.js").write_text("expect(apply(2)).toBe(4)")
        self.example.begin()
        self.pair = [self.task / name for name in ("int-list.json", "unit-list.json")]
        self.suites = [self.root / "apply.test.js", self.root / "price.test.js"]
        for path, suite in zip(self.pair, self.suites):
            path.write_text(json.dumps([str(suite)]))

    def collect(self, *args, error=False):
        result = subprocess.run([sys.executable, "-IB", gate.__file__, "--lists", *self.pair, *args],
                                cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2 if error else 0, (result.stderr, result.stdout))
        if error:
            return result.stderr
        return json.loads(result.stdout)

    def preview_plan(self, mixed=False):
        target = dict(task="1.1", matcher="toBe", line=1, then="returns double the input")
        group = dict(source="price.js", before="x*2", after="x*3", reuse="exact", targets=[target])
        doc = dict(plan_id=self.example.state()["plan_id"], groups=[group])
        if mixed:
            doc["individual"] = ["2.1"]
        (self.task / "mutation-plan.json").write_text(json.dumps(doc))

    def test_preview_includes_both_lists_without_launching_or_marking(self):
        self.preview_plan()
        result = self.collect("--preview")
        self.assertEqual((result["suites"], result["planned_launches"]), (2, 3))
        self.assertEqual(result["files_id"], self.example.state()["files_id"])
        self.assertTrue(result["preview"])
        self.assertNotEqual(result["preview"], self.collect("--preview", "--fresh")["preview"])
        self.assertNotIn("[x]", self.tasks.read_text())
        self.assertFalse((self.task / "mutation-runs").exists())
        self.assertFalse((self.task / "list-proofs").exists())
        self.pair.reverse()
        self.assertIn("Wrong Jest level", self.collect("--preview", error=True))
        self.assertIn("--fresh requires", self.collect("--fresh", error=True))
        self.assertIn("before coverage", self.collect("--preview", "--coverage-dir", "unused", error=True))

    def test_mixed_preview_needs_binding_and_preserves_receipt(self):
        self.preview_plan(mixed=True)
        self.assertIn("requires --individual", self.collect("--preview", error=True))
        result = self.collect("--preview", "--individual")
        self.assertEqual(result["reuse"], "bound")
        self.assertEqual(result["individual"], ["2.1"])
        proof, = (self.task / "list-proofs").iterdir()
        stamp = proof.stat().st_mtime_ns
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        self.assertEqual(proof.stat().st_mtime_ns, stamp)

    def test_limited_lists_never_emit_a_preview(self):
        self.preview_plan()
        (self.root / "forgotten.test.ts").write_text("test('must be listed', () => {})")
        for path, suite in zip(self.pair, self.suites):
            path.write_text(json.dumps([str(suite)]))
        result = subprocess.run([sys.executable, "-IB", gate.__file__, "--lists", *self.pair, "--preview"],
                                cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["omitted"], ["forgotten.test.ts"])
        self.assertNotIn("preview", value)

    def mutate(self):
        from test_mutation_proof import manual_evidence, runner
        put = runner.io.put

        def save(path, data):
            # Exercise actual writes and restores around the three reports, without touching timestamps.
            time.sleep(.005)
            data["startTime"] = time.time_ns() // 1000000
            data["testResults"][0]["endTime"] = data["startTime"] + 1
            time.sleep(.005)
            put(path, data)
            if path.stem in ("before", "during"):
                name = "source.mutant" if path.stem == "before" else "source.orig"
                self.source.write_bytes((path.parent / name).read_bytes())

        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        with mock.patch.object(runner.io, "put", side_effect=save):
            self.example.proof = manual_evidence(self.example.state())
        self.assertGreater(self.source.stat().st_mtime_ns, self.pair[-1].stat().st_mtime_ns)

    def deliver(self, *, capture=False):
        flow = self.flow
        folder = self.task / "coverage-proof/combined"
        folder.mkdir(parents=True)
        config = dict(rootDir=str(self.root), collectCoverage=True, coverageDirectory=str(folder),
                      coverageReporters=["json-summary"])
        (folder / "config.json").write_text(json.dumps(dict(globalConfig=config, configs=[config])))
        totals = {key: dict(total=1, covered=1, pct=100) for key in gate.KEYS}
        (folder / "coverage-summary.json").write_text(json.dumps({"total":totals, str(self.source):totals}))
        started = (folder / "config.json").stat().st_mtime_ns // 1000000

        def report(rows):
            return json.dumps(dict(success=True, wasInterrupted=False, startTime=started,
                numTotalTests=len(rows), numPassedTests=len(rows), numTotalTestSuites=len(rows),
                numPassedTestSuites=len(rows), testResults=rows))

        all_rows = []
        contract = dict(name="Price", text="Price SHALL double.", scenarios=[])
        for name, title, suite in zip(("integration", "unit"), ("Apply", "Double"), self.suites):
            contract["scenarios"].append(dict(name=title, rawText=self.raw))
            case = dict(fullName="cost Price " + title, ancestorTitles=["cost", "Price"], title=title,
                        status="passed", numPassingAsserts=1, invocations=1, failing=False)
            row = dict(name=str(suite), status="passed", assertionResults=[case])
            (self.task / (name + ".json")).write_text(report([row]))
            all_rows.append(row)
        run = json.loads(report(all_rows))
        run["coverageMap"] = coverage_map(self.source)
        (folder / "run.json").write_text(json.dumps(run))
        paths = dict(integration="integration.json", unit="unit.json", coverage_dir="coverage-proof",
                     lists=[p.name for p in self.pair])
        state, key = self.example.draft("done\nqa-runs: " + json.dumps(paths))
        (self.task / "show.json").write_text(json.dumps(dict(id="price", deltas=[
            dict(spec="cost", operation="ADDED", requirement=contract)])))
        if capture:
            return state, key
        flow.flow.deliver(state, key, flow.CLOCK)
        info, _ = flow.review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1,2.1 | fixture evidence\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        flow.review.submit(self.root, None, False, info["key"], None, "tests")
        (self.task / "strict.json").write_text(json.dumps(dict(items=[dict(id="price", type="change", valid=True)])))
        name, _ = self.example.stage("verify", "final\nFixture results")
        flow.flow.publish(self.root, None, "verify", name, flow.CLOCK,
                          dict(openspec="show.json", validation="strict.json", base_spec=[]))

    def combined(self, *args, status=0):
        command = [sys.executable, "-IB", gate.__file__, "--coverage-dir", "coverage-proof",
                   "--openspec", "show.json", *args]
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, status, (result.stderr, result.stdout))
        if status:
            self.assertNotIn('"delivery"', result.stdout)
            return result.stderr + result.stdout
        return json.loads(result.stdout)

    def test_combined_scenarios_bind_full_suites_and_current_change(self):
        self.collect("--individual")
        self.mutate()
        state, _ = self.deliver(capture=True)
        pair = ["--jest", "integration.json", "--jest", str(self.task / "unit.json")]
        result = self.combined(*pair)
        self.assertEqual(result["delivery"], state["delivery"])
        self.assertEqual(result["scenarios"], {"status":"ok", "count":2})
        self.combined(*pair[2:], *pair[:2], status=1)
        self.combined(*pair[:2], status=2)
        self.combined(*pair, "--base-spec", "../outside.json", status=2)
        show = self.task / "show.json"
        content = json.loads(show.read_text())
        show.write_text(json.dumps(dict(content, id="another")))
        self.assertIn("different change", self.combined(*pair, status=2))
        content["deltas"][0]["requirement"]["scenarios"][0]["name"] = "untested"
        show.write_text(json.dumps(content))
        self.assertIn("untested", self.combined(*pair, status=1))
        self.assertNotIn("apply", self.example.state()["current"])

    def test_combined_coverage_rejects_omitted_cases_and_missing_or_bad_evidence(self):
        self.collect("--individual")
        self.mutate()
        self.deliver(capture=True)
        pair = ["--jest", "integration.json", "--jest", "unit.json"]
        folder = self.task / "coverage-proof/combined"
        run = folder / "run.json"
        run.rename(self.task / "saved.json")
        self.assertIn("run.json", self.combined(*pair, status=2))
        run.write_bytes((self.task / "unit.json").read_bytes())
        self.assertIn("differs from the full", self.combined(*pair, status=2))
        (self.task / "unit.json").write_text('{"success": false, "success": true}')
        self.assertIn("Duplicate key", self.combined(*pair, status=2))

    def test_combined_main_spec_and_zero_delta_require_matching_scenarios(self):
        self.collect("--individual")
        self.mutate()
        self.deliver(capture=True)
        pair = ["--jest", "integration.json", "--jest", "unit.json"]
        show = self.task / "show.json"
        contract = json.loads(show.read_text())["deltas"][0]["requirement"]
        base = self.task / "cost.json"
        base.write_text(json.dumps(dict(id="cost", requirements=[contract])))
        self.assertEqual(self.combined(*pair, "--base-spec", base.name)["scenarios"]["count"], 2)
        show.write_text(json.dumps(dict(id="price", deltas=[])))
        self.combined(*pair, status=1)
        self.assertEqual(self.combined(*pair, "--base-spec", base.name)["scenarios"]["count"], 2)
        contract["scenarios"][0]["name"] = "Untested rule"
        base.write_text(json.dumps(dict(id="cost", requirements=[contract])))
        self.assertIn("Untested rule", self.combined(*pair, "--base-spec", base.name, status=1))

    def test_separate_coverage_rejects_replaced_case_before_delivery_and_review(self):
        self.collect("--individual")
        self.mutate()
        state, key = self.deliver(capture=True)
        flow, review, clock = self.flow.flow, self.flow.review, self.flow.CLOCK
        path = self.task / "coverage-proof/combined/run.json"
        original = path.read_bytes()
        data = json.loads(original)
        case = data["testResults"][1]["assertionResults"][0]
        case.update(title="Other", fullName="cost Price Other")
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "fullName"):
            flow.deliver(state, key, clock)
        self.assertNotIn("apply", self.example.state()["reports"])
        path.write_bytes(original)
        flow.deliver(state, key, clock)
        path.write_text(json.dumps(data))
        self.assertFalse(review.prepare(self.root, None)[0]["evidence_ok"])
        path.write_bytes(original)
        self.assertTrue(review.prepare(self.root, None)[0]["evidence_ok"])

    def test_partial_with_declared_suites_rechecks_them_and_allows_completion(self):
        self.collect("--individual")
        self.mutate()
        state, key = self.deliver(capture=True)
        flow, review, clock = self.flow.flow, self.flow.review, self.flow.CLOCK
        draft = Path(state["delivery"]["draft"])
        done = draft.read_text()
        partial = done.replace("done\n", "partial\nWaiting for clean installation\n", 1)
        draft.write_text(partial)
        flow.deliver(state, key, clock)
        info, _ = review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1,2.1 | fixture evidence\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        review.submit(self.root, None, False, info["key"], None, "tests")
        name, _ = self.example.stage("verify", "discussion\nPending clean installation")
        flow.publish(self.root, None, "verify", name, clock)
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        state = self.example.state()
        draft = Path(state["delivery"]["draft"])
        key = state["delivery"]["key"]
        draft.write_text(partial)
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, clock)
        unit = self.task / "unit.json"
        original = unit.read_bytes()
        unit.write_text(json.dumps(dict(json.loads(original), success=False)))
        self.assertFalse(review.prepare(self.root, None)[0]["evidence_ok"])
        unit.rename(self.task / "failed.json")
        self.assertFalse(review.prepare(self.root, None)[0]["evidence_ok"])
        unit.write_bytes(original)
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        draft.write_text(done + "\nClean installation confirmed in fixture")
        flow.deliver(state, key, clock)
        updated, _ = review.prepare(self.root, None)
        self.assertEqual((updated["mode"], updated["added"]), ("focus", ["apply"]))

    def test_apply_show_is_optional_bound_and_rechecked_during_verify(self):
        self.collect("--individual")
        self.mutate()
        state, key = self.deliver(capture=True)
        flow, review, clock = self.flow.flow, self.flow.review, self.flow.CLOCK
        pair = ["--jest", "integration.json", "--jest", "unit.json"]
        show = self.task / "show.json"
        doc = json.loads(show.read_text())
        self.assertNotIn("show_ref", self.combined(*pair))
        show.write_text(json.dumps(dict(doc, root=dict(path="wrong module"))))
        self.assertIn("different module", self.combined(*pair, status=2))
        original = json.dumps(dict(doc, root=dict(path=str(self.root))))
        show.write_text(original)
        reference = self.combined(*pair)["show_ref"]
        self.assertEqual(reference, flow.handoff.show_token(state, show.name, flow.handoff.pc.digest(show)))
        show.write_text(original + "\n")
        for ref in (reference, reference.split(":")[0] + ":../outside.json"):
            with self.assertRaisesRegex(ValueError, "OpenSpec"):
                flow.deliver(state, key, clock, show_ref=ref)
        show.write_text(original)
        flow.deliver(state, key, clock, show_ref=reference)

        def candidate():
            return flow.handoff.inspect(self.root, for_chat=True).get("show_candidate")

        self.assertIsNone(candidate())
        info, _ = review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1,2.1 | fixture evidence\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        review.submit(self.root, None, False, info["key"], None, "tests")
        self.assertEqual(candidate(), show.name)
        os.utime(show, (1, 1))
        self.assertIsNone(candidate())
        parked = self.task / "parked.json"
        show.rename(parked)
        self.assertIsNone(candidate())
        show.symlink_to(parked)
        self.assertIsNone(candidate())
        show.rename(self.task / "unsafe")
        show.write_text(original)
        self.assertEqual(candidate(), show.name)
        name, _ = self.example.stage("verify", "final\nFixture results")
        paths = dict(openspec=show.name, validation="strict.json", base_spec=[])
        strict = self.task / "strict.json"
        strict.write_text(json.dumps(dict(items=[dict(id="price", type="change", valid=False)])))
        with self.assertRaisesRegex(ValueError, "validation"):
            flow.publish(self.root, None, "verify", name, clock, paths)
        strict.write_text(json.dumps(dict(items=[dict(id="price", type="change", valid=True)])))
        show.write_text(original + "\n")
        self.assertIsNone(candidate())
        with self.assertRaisesRegex(ValueError, "changed after Apply"):
            flow.publish(self.root, None, "verify", name, clock, paths)
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        fresh = self.task / "fresh.json"
        fresh.write_text(original + "\n")
        result = flow.publish(self.root, None, "verify", name, clock, dict(paths, openspec=fresh.name))
        self.assertEqual(result["route"]["action"], "complete")
        self.assertIsNone(candidate())
        fresh.write_text(original)
        self.assertNotIn("verify", self.example.state()["current"])

    def test_coverage_returns_current_delivery_and_rejects_later_drift(self):
        self.collect("--individual")
        self.mutate()
        state, key = self.deliver(capture=True)
        command = [sys.executable, "-IB", gate.__file__, "--change", "price", "--coverage-dir", "coverage-proof"]
        run = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=15, check=True)
        result = json.loads(run.stdout)
        self.assertEqual(result["delivery"], state["delivery"])
        self.assertEqual(result["plan_id"], state["plan_id"])
        self.source.write_text(self.source.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "Apply changed"):
            self.flow.flow.deliver(state, result["delivery"]["key"], self.flow.CLOCK)
        self.assertNotIn("apply", self.example.state()["current"])

    def test_metadata_does_not_reopen_final_or_hide_real_inputs(self):
        self.collect("--individual")
        self.mutate()
        self.deliver()
        baseline = self.example.state()
        self.assertEqual(baseline["route"]["action"], "complete")
        for folder in ("tmp", "var", ".qa-module"):
            base = self.root / folder
            base.mkdir()
            record = base / "record.json"
            for number in (1, 2):
                record.write_text(json.dumps({"run":number}))
                self.assertEqual(self.example.state()["route"]["action"], "complete")
            for name in ("fixture.json", "helper.js", "price.test.ts", "jest.config.json"):
                path = base / name
                path.write_text('{"run":3}')
                self.assertNotIn("verify", self.example.state()["current"])
                path.rename(self.task / (folder + "-" + name))
            record.write_text('{"expected":3}')
            self.assertNotIn("verify", self.example.state()["current"])
            record.write_text('{"run":3}')
        self.assertEqual(self.example.state()["route"]["action"], "complete")
        self.source.write_text("import {expect} from '@jest/globals'; globalThis.run = 1")
        record = self.root / "tmp/record.json"
        before = self.example.state()["files_id"]
        record.write_text('{"run":4}')
        self.assertEqual(self.example.state()["files_id"], before)
        config = self.root / "tmp/run.json"
        config.write_text('{"other":"./record.json"}')
        before = self.example.state()["files_id"]
        record.write_text('{"run":5}')
        self.assertNotEqual(self.example.state()["files_id"], before)
        config.rename(self.task / "referenced-run.json")
        for code in ("require('./tmp/record.json')", "readFileSync(path.join(root, 'tmp', 'record.json'))",
                     "require(variable)", "require('fs').readFileSync(name)", "globSync(pattern)", "glob.sync(pattern)"):
            self.source.write_text(code)
            before = self.example.state()["files_id"]
            record.write_text(json.dumps({"run":6, "id":code}))
            self.assertNotEqual(self.example.state()["files_id"], before, code)

    def test_blocked_verify_cannot_repeat_an_unchanged_reviewed_manual_delivery(self):
        self.collect("--individual")
        self.mutate()
        flow = self.flow
        state, key = self.deliver(capture=True)
        body = Path(state["delivery"]["draft"]).read_text()
        flow.flow.deliver(state, key, flow.CLOCK)
        info, _ = flow.review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1,2.1 | verified the phases\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        flow.review.submit(self.root, None, False, info["key"], None, "tests")
        name, _ = self.example.stage("verify", "blocked\nExternal installation not confirmed")
        flow.flow.publish(self.root, None, "verify", name, flow.CLOCK)
        current = self.example.state()
        for i in range(2):
            if i:
                report = self.task / "unit.json"
                report.write_text(json.dumps(json.loads(report.read_bytes()), indent=2))
            Path(current["delivery"]["draft"]).write_text(body)
            with self.assertRaisesRegex(ValueError, "No new evidence"):
                flow.flow.deliver(current, current["delivery"]["key"], flow.CLOCK)
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)
        self.assertEqual(self.example.state()["reports"]["verify"]["result"], "blocked")

    def test_exact_restore_reaches_final_and_dependency_or_receipt_drift_revokes_it(self):
        self.assertEqual(self.collect()["status"], "ok")
        folder = self.task / "list-proofs"
        self.assertFalse(folder.exists())
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        proof, = folder.iterdir()
        original = proof.stat().st_mtime_ns
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        self.assertEqual([p.stat().st_mtime_ns for p in folder.iterdir()], [original])
        self.mutate()
        self.assertIn("Stale --listTests", self.collect("--individual", error=True))
        self.deliver()
        self.assertIn("verify", self.example.state()["current"])
        manual = next((self.task / "mutation-individual").iterdir())
        with mock.patch.dict(os.environ, QA_TEST_MODE="changed"):
            self.assertNotIn("verify", self.example.state()["current"])
        for path in (self.dependency, *self.pair, proof, manual / "source.orig", manual / "during.json"):
            with self.subTest(path=path):
                # Extra files inside node_modules also change its digest. Keep both versions outside M and T.
                saved = self.root.parent / path.name
                path.rename(saved)
                path.write_bytes(saved.read_bytes() + b" ")
                self.assertNotIn("verify", self.example.state()["current"])
                path.rename(saved.with_suffix(".damaged"))
                saved.rename(path)
                self.assertIn("verify", self.example.state()["current"])

    def test_pause_or_final_newline_never_revokes_final_but_defect_evidence_does(self):
        self.collect("--individual")
        self.mutate()
        progress = self.task / "progress.md"
        progress.write_text("P-11 expected 4, received 3")
        self.deliver()
        f = self.example
        initial = f.state()
        self.assertEqual(initial["route"]["action"], "complete")
        for suffix in ("\n", "\r\n\r\n", "\nqa-resume: return to task 1.1\n"):
            progress.write_text("P-11 expected 4, received 3" + suffix)
            self.assertEqual(f.state()["route"]["action"], "complete")
            self.assertEqual(self.flow.review.prepare(f.root, None)[0]["mode"], "existing")
        progress.write_text("P-11 expected 4, received 2\n")
        self.assertNotIn("verify", f.state()["current"])
        self.assertNotEqual(self.flow.review.prepare(f.root, None)[0]["mode"], "existing")

    def test_repeated_final_does_not_skip_stale_evidence_or_duplicate_audit(self):
        self.collect("--individual")
        self.mutate()
        self.deliver()
        f = self.example
        previous = f.state()["reports"]["verify"]
        name, _ = f.stage("verify", "final\nSame results")
        paths = dict(openspec="show.json", validation="strict.json", base_spec=[])
        result = self.flow.flow.publish(f.root, None, "verify", name, self.flow.CLOCK, paths)
        self.assertEqual(result["verify"], Path(previous["path"]).name)
        self.assertFalse(result["created"])
        self.assertEqual(len(list(f.task.glob("jest-audit-*.md"))), 1)
        with self.assertRaisesRegex(ValueError, "Different final evidence"):
            self.flow.flow.publish(f.root, None, "verify", name, self.flow.CLOCK,
                                   dict(paths, validation="other.json"))
        self.pair[0].write_text("[]")
        with self.assertRaises(ValueError):
            self.flow.flow.publish(f.root, None, "verify", name, self.flow.CLOCK, paths)
        self.assertNotIn("verify", f.state()["current"])
        self.assertEqual(len(list(f.task.glob("????-verify-*.md"))), 1)

    def test_environment_change_stops_bound_delivery_before_review(self):
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        self.mutate()
        with mock.patch.dict(os.environ, QA_TEST_MODE="changed"):
            with self.assertRaisesRegex(ValueError, "binding"):
                self.deliver()
        self.assertNotIn("apply", self.example.state()["current"])

    def test_review_pins_the_bound_pair_even_when_lists_postdate_the_restore(self):
        self.mutate()
        for path in self.pair:
            path.write_bytes(path.read_bytes())
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        self.deliver()
        self.assertIn("verify", self.example.state()["current"])
        with mock.patch.dict(os.environ, QA_TEST_MODE="changed"):
            self.assertNotIn("verify", self.example.state()["current"])
            for path in self.pair:
                path.write_bytes(path.read_bytes())
            self.assertNotIn("verify", self.example.state()["current"])
            info, _ = self.flow.review.prepare(self.root, None, expect="tests")
            self.assertEqual(info["evidence_mode"], "unverified")

    def test_original_freshness_rule_for_unbound_or_rewritten_inputs(self):
        self.assertEqual(self.collect("--individual")["reuse"], "bound")
        self.mutate()
        self.example.record("apply", "done\n" + self.example.proof)
        from test_mutation_proof import runner
        inventory, bindings = {}, {}
        state = runner.handoff.inspect(self.root, capture_files=inventory)
        runner.verified_targets(state, strict=True, files=inventory, bindings=bindings)
        bindings.update(io=runner.io, inputs={}, runtime=runner.io.runtime(self.root))

        def select(**options):
            return gate.lists(self.root, inventory, self.pair, state, **options)

        with mock.patch.object(runner.io, "runtime", side_effect=AssertionError("runtime already measured")):
            self.assertEqual(select(bindings=bindings)["status"], "ok")
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            select()
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            select(bindings=dict(bindings, manual={}))
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            select(bindings=bindings, partial=True)
        with self.assertRaisesRegex(ValueError, "binding"):
            select(bindings=dict(bindings, inputs={"inputs.md":"changed"}))
        for key in ("files_id", "plan_id"):
            with mock.patch.dict(state, {key:"different"}), self.assertRaisesRegex(ValueError, "binding"):
                select(bindings=bindings)
        with mock.patch.dict(state["reports"]["begin"], verified_start=False), \
                self.assertRaisesRegex(ValueError, "current begin"):
            select(bindings=bindings)
        self.pair.reverse()
        with self.assertRaisesRegex(ValueError, "Wrong Jest level"):
            select(bindings=bindings)
        self.pair.reverse()
        self.source.write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError, "restoration window"):
            select(bindings=bindings)
        self.config.write_bytes(self.config.read_bytes())
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            select(bindings=bindings)

    def test_unknown_runtime_or_old_evidence_never_upgrades_stale_lists(self):
        self.dependency.rename(self.dependency.with_suffix(".missing"))
        self.assertEqual(self.collect("--individual")["reuse"], "unavailable")
        self.assertFalse((self.task / "list-proofs").exists())
        self.dependency.with_suffix(".missing").rename(self.dependency)
        self.mutate()
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            self.deliver()
        self.assertNotIn("apply", self.example.state()["current"])
        self.assertNotIn("verify", self.example.state()["current"])


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root, self.task = home / "module", home / "out"
        self.root.mkdir()
        self.source = self.root / "source.js"
        self.source.write_text("module.exports = 1")
        self.design = self.root / "design.md"
        self.policy = {"files":["source.js"], "goals":{"branches":80}, "baseline":{"lines":90, "functions":-2}}
        self.state = dict(module=str(self.root), directory=str(self.root), task=str(self.task), change="change")
        self.out = self.task / "coverage-proof/combined"
        self.out.mkdir(parents=True)
        self.current = {"global":dict(self.policy["baseline"])}
        self.config = dict(globalConfig=dict(rootDir=str(self.root), coverageThreshold=self.current,
                           collectCoverage=True, coverageDirectory=str(self.out), coverageReporters=["json-summary"]),
                           configs=[dict(rootDir=str(self.root))])
        self.fields = {key:dict(total=10, covered=9, skipped=0, pct=90) for key in gate.KEYS}
        self.inv = {"source.js":"source"}
        self.save()

    def save(self):
        self.design.write_text("coverage-policy: " + json.dumps({"combined":self.policy}))
        (self.out / "config.json").write_text(json.dumps(self.config))
        (self.out / "coverage-summary.json").write_text(json.dumps(
            {"total":self.fields, str(self.source):self.fields}))

    def result(self):
        return gate.check(self.state, self.inv)["status"]

    def test_baselines_and_boundary(self):
        self.assertEqual(self.result(), "ok")
        self.fields["branches"].update(covered=8, pct=80)
        self.save()
        self.assertEqual(self.result(), "ok")
        self.fields["branches"].update(covered=7, pct=70)
        self.save()
        self.assertEqual(self.result(), "limited")
        self.fields["branches"].update(covered=8, pct=80)
        for active in ({"lines":89,"functions":-2}, {"lines":90}, {"functions":-3,"lines":90},
                       {"lines":90,"functions":100}, {"lines":91,"functions":-2}):
            self.current["global"] = active
            self.save()
            self.assertEqual(self.result(), "limited", active)

    def test_wrong_input_never_approved(self):
        self.assertEqual(self.result(), "ok")
        self.fields["lines"]["pct"] = 100
        self.save()
        self.assertEqual(self.result(), "unverified")
        self.fields["lines"]["pct"] = 90
        self.current["other"] = {}
        self.save()
        self.assertEqual(self.result(), "unverified")
        self.current.pop("other")
        self.config["configs"][0]["rootDir"] += "2"
        self.save()
        self.assertEqual(self.result(), "unverified")
        self.config["configs"][0]["rootDir"] = str(self.root)
        self.save()
        self.design.write_text("coverage-policy: {}\ncoverage-policy: {}")
        self.assertEqual(self.result(), "unverified")
        self.save()
        path = self.out / "config.json"
        path.rename(self.task / "another.json")
        path.symlink_to(self.task / "another.json")
        self.assertEqual(self.result(), "unverified")

    def test_missing_or_unplanned_sources(self):
        self.assertEqual(self.result(), "ok")
        self.policy["files"].append("fee.js")
        self.save()
        self.assertEqual(self.result(), "unverified")
        self.policy["files"].pop()
        self.config["globalConfig"]["collectCoverageFrom"] = ["source.js", "fee.js"]
        self.save()
        self.assertEqual(self.result(), "unverified")
        self.config["globalConfig"].pop("collectCoverageFrom")
        self.save()
        path = self.out / "coverage-summary.json"
        data = json.loads(path.read_text())
        data[str(self.source)]["lines"]["pct"] = 0
        path.write_text(json.dumps(data))
        self.assertEqual(self.result(), "unverified")

    def test_no_disabled_or_partial_runs(self):
        self.assertEqual(self.result(), "ok")
        for field, value in (("collectCoverage",False), ("coverageReporters",["text"]),
                             ("testPathPattern","one"), ("testPathPatterns",["one"]),
                             ("testNamePattern","^nothing$"), ("runTestsByPath",True),
                             ("onlyChanged",True), ("filter","fixture"), ("shard",{"shardCount":2})):
            with self.subTest(field=field):
                original = self.config["globalConfig"].copy()
                self.config["globalConfig"][field] = value
                self.save()
                self.assertEqual(self.result(), "unverified")
                self.config["globalConfig"] = original
        self.policy.update(goals={},baseline={})
        self.save()
        self.assertEqual(self.result(), "unverified")

    def test_coverage_run_is_bound_to_suites_names_and_actual_output(self):
        suites = {level:{str(self.root/(level+".test.js")):[level+" result"]} for level in ("unit","integration")}
        data = dict(success=True, wasInterrupted=False, startTime=self.source.stat().st_mtime_ns//1000000,
                    coverageMap=coverage_map(self.source, 10, 9),
                    numPassedTests=2, numTotalTests=2,
                    numPassedTestSuites=2, numTotalTestSuites=2,
                    testResults=[dict(name=file, status="passed",
                        assertionResults=[dict(fullName=names[0], status="passed", ancestorTitles=[],
                                               title=names[0], invocations=1, failing=False, numPassingAsserts=1)])
                        for level in suites.values() for file,names in level.items()])
        def verify():
            return gate.check(self.state,self.inv,suites=suites)
        self.assertEqual(verify()["status"],"unverified")
        run = self.out / "run.json"
        run.write_text(json.dumps(data))
        valid = verify()
        self.assertEqual(valid["status"],"ok")
        self.assertIn("coverage-proof/combined/run.json",valid["artifacts"])
        for invalid in [dict(data,success=False), dict(data,numPendingTests=1), dict(data,wasInterrupted=True),
                        dict(data,testResults=data["testResults"][:1]), dict(data,startTime=1),
                        dict(data,startTime=99999999999999), dict(data,snapshot={"failure":True}),
                        {k:v for k,v in data.items() if k != "startTime"},
                        dict(data,testResults=[data["testResults"][1]]*2)]:
            run.write_text(json.dumps(invalid))
            self.assertEqual(verify()["status"], "unverified")
        data["testResults"][0]["assertionResults"][0].update(fullName="another test", title="another test")
        run.write_text(json.dumps(data))
        self.assertEqual(verify()["status"],"unverified")
        data["testResults"][0]["assertionResults"][0].update(fullName="unit result", title="unit result")
        run.write_text(json.dumps(data))
        dest=self.task/"coverage-runs/second"
        dest.parent.mkdir()
        self.out.parent.rename(dest)
        self.out=dest/"combined"
        self.state["coverage_dir"]="coverage-runs/second"
        self.assertEqual(verify()["status"],"unverified")
        self.config["globalConfig"]["coverageDirectory"]=str(self.out)
        self.save()
        self.assertEqual(verify()["status"],"ok")
        for path in (str(dest), "coverage-runs/../coverage-runs/second", "."):
            self.state["coverage_dir"]=path
            self.assertEqual(verify()["status"],"unverified")

    def test_coverage_rejects_bad_assertions_and_only_accepts_reduced_json_for_jest27(self):
        run = self.out / "run.json"
        row = dict(fullName="math add", title="add", ancestorTitles=["math"], status="passed",
                   failureMessages=[])
        native = dict(row, invocations=1, failing=False, numPassingAsserts=1, retryReasons=[])

        def result(case):
            run.write_text(json.dumps(dict(success=True, wasInterrupted=False,
                coverageMap=coverage_map(self.source, 10, 9),
                startTime=self.source.stat().st_mtime_ns//1000000, numPassedTests=1, numTotalTests=1,
                numPassedTestSuites=1, numTotalTestSuites=1, testResults=[dict(name="math.test.js",
                status="passed", assertionResults=[case])])))
            return self.result()

        self.config["version"] = "30.2.0"
        self.save()
        self.assertEqual(result(native), "ok")
        self.assertEqual(result(row), "unverified")
        for field in ("numPassingAsserts", "invocations", "failing", "title", "ancestorTitles"):
            self.assertEqual(result({k:v for k,v in native.items() if k != field}), "unverified", field)
        for delta in (dict(invocations=2), dict(invocations=True), dict(numPassingAsserts=0),
                      dict(numPassingAsserts=True), dict(failing=True), dict(retryReasons=["timeout"]),
                      dict(title="different"), dict(ancestorTitles=[]), dict(failureMessages=["error"]),
                      dict(failureDetails=[{}])):
            self.assertEqual(result(dict(native, **delta)), "unverified", delta)
        self.config["version"] = "27.5.1"
        self.save()
        self.assertEqual(result(row), "ok")
        for delta in (dict(failing=True), dict(invocations=2), dict(numPassingAsserts=0),
                      dict(retryReasons=["retry"]), dict(title="different")):
            self.assertEqual(result(dict(row, **delta)), "unverified", delta)

    def test_lists_require_planned_paths_even_if_not_yet_created(self):
        paths=[]
        for name in ("api.test.js", "other.test.js"):
            (self.root/name).write_text("suite")
            self.inv[name]="suite"
            paths.append(self.task/(name+".json"))
        for path,name in zip(paths,("api.test.js","other.test.js")):
            path.write_text(json.dumps([str(self.root/name)]))
        tasks=self.root/"tasks.md"
        body=("## 1. unit: price\n- [ ] 1.1 «Price» / «one» - `price.test.js`\n"
              "## 2. integration: api\n- [x] 2.1 «API» / «get» - `api.test.js`\n")
        tasks.write_text(body)
        report=gate.lists(self.root,self.inv,paths,self.state)
        self.assertEqual(report["status"], "limited")
        self.assertEqual(report["omitted"],["price.test.js"])
        self.assertEqual(report["files"]["unit"],[str(self.root/"other.test.js")])
        self.assertEqual(gate.lists(self.root,self.inv,paths,self.state,partial=True)["status"],"ok")
        tasks.write_text(body.replace("[ ]","[x]"))
        self.assertEqual(gate.lists(self.root,self.inv,paths,self.state,partial=True)["status"],"limited")
        tasks.write_text(body.replace("`price.test.js`","тот же файл"))
        with self.assertRaisesRegex(ValueError,"planned test path"):
            gate.lists(self.root,self.inv,paths,self.state)

    def test_missing_legacy_suite_and_overlap(self):
        paths = []
        for name in ("unit.test.js", "integration.test.ts"):
            file = self.root / name
            file.write_text("suite")
            self.inv[name] = "suite"
            path = self.task / (name+".json")
            path.write_text(json.dumps([str(file)]))
            paths.append(path)
        for path in paths:
            path.touch()
        self.assertEqual(gate.lists(self.root,self.inv,paths)["status"], "ok")
        self.inv["legacy.spec.tsx"] = "legacy"
        self.assertEqual(gate.lists(self.root,self.inv,paths)["omitted"], ["legacy.spec.tsx"])
        with self.assertRaises(ValueError):
            gate.lists(self.root,self.inv,[paths[0],paths[0]])

    def test_lists_distinguish_empty_level_from_bad_configuration(self):
        first = self.task / "int.json"
        second = self.task / "unit.json"
        first.write_text("[]")
        second.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Empty integration"):
            gate.lists(self.root, self.inv, [first, second])
        first.write_text(json.dumps([str(self.source)]))
        with self.assertRaisesRegex(ValueError, "Invalid --listTests JSON for unit"):
            gate.lists(self.root, self.inv, [first, second])
        second.write_text("[]")
        with self.assertRaisesRegex(ValueError, "Empty unit"):
            gate.lists(self.root, self.inv, [first, second])

    def test_one_planned_level_is_limited_in_both_directions(self):
        test = self.root / "price.test.js"
        test.write_text("suite")
        self.inv[test.name] = "suite"
        empty, full = self.task / "empty.json", self.task / "full.json"
        empty.write_text("[]")
        full.write_text(json.dumps([str(test)]))
        for level, missing, paths in (("unit", "integration", [empty, full]),
                                      ("integration", "unit", [full, empty])):
            (self.root / "tasks.md").write_text(
                f"## {level}: cost\n- [ ] 1.1 «Price» / «one» - `price.test.js`\n")
            for partial in (False, True):
                result = gate.lists(self.root, self.inv, paths, self.state, partial=partial)
                self.assertEqual(result, dict(status="limited", empty_level=missing, omitted=[], suites=1,
                                              files={level: [str(test)], missing: []}))
        self.inv["legacy.spec.ts"] = "legacy"
        result = gate.lists(self.root, self.inv, [full, empty], self.state)
        self.assertEqual(result["omitted"], ["legacy.spec.ts"])
        self.assertEqual(result["empty_level"], "unit")

    def test_empty_list_cannot_hide_missing_planned_or_invalid_suites(self):
        tasks = self.root / "tasks.md"
        unit = "## unit: cost\n- [ ] 1.1 «Price» / «one» - `price.test.js`\n"
        integration = "## integration: api\n- [ ] 2.1 «API» / «get» - `api.test.js`\n"
        empty, full = self.task / "empty.json", self.task / "full.json"
        empty.write_text("[]")
        full.write_text(json.dumps([str(self.source)]))
        for plan in ("## Setup\n", unit + integration, unit + integration.replace("[ ]", "[x]")):
            tasks.write_text(plan)
            for partial in (False, True):
                with self.assertRaisesRegex(ValueError, "Empty integration"):
                    gate.lists(self.root, self.inv, [empty, full], self.state, partial=partial)
        tasks.write_text(unit)
        for rows, reason in (([str(self.source)], "Missing planned tests: price.test.js"),
                             ([], "Empty unit"), ({}, "Invalid --listTests JSON"),
                             ([str(self.source)] * 2, "overlapping test")):
            full.write_text(json.dumps(rows))
            with self.assertRaisesRegex(ValueError, reason):
                gate.lists(self.root, self.inv, [empty, full], self.state)

    def test_lists_cli_reports_limited_not_success_for_unit_only(self):
        folder = self.root / "openspec/changes/price"
        delta = folder / "specs/cost"
        delta.mkdir(parents=True)
        (delta / "spec.md").write_text("## ADDED Requirements\n### Requirement: Price\n"
                                      "Price SHALL return one.\n#### Scenario: one\n"
                                      "- **WHEN** input 1\n- **THEN** output 1\n")
        (folder / "proposal.md").write_text("## Impact\ncost")
        (folder / "design.md").write_text(self.design.read_text() + "\n## Existing Tests\nNo old tests.\n")
        (folder / "tasks.md").write_text("## unit: cost\n- [ ] 1.1 «Price» / «one» - `price.test.js`\n")
        test = self.root / "price.test.js"
        test.write_text("suite")
        first, second = self.task / "int.json", self.task / "unit.json"
        first.write_text("[]")
        second.write_text(json.dumps([str(test)]))
        run = subprocess.run([sys.executable, "-IB", gate.__file__, "--change", "price", "--lists", first, second],
                             cwd=self.root, env=dict(os.environ, QA_WORK_ROOT=str(self.task)),
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(json.loads(run.stdout), dict(status="limited", empty_level="integration",
                                                      suites=1, omitted=[]))

    def test_no_retry_or_empty_test_even_in_single_mode(self):
        case = dict(fullName="test", status="passed", ancestorTitles=[], title="test", invocations=1,
                    numPassingAsserts=1, failing=False)
        fixture = dict(success=True, wasInterrupted=False, numPassedTests=1, numFailedTests=0,
                       numFailedTestSuites=0, numRuntimeErrorTestSuites=0,
                       numTotalTests=1, numTotalTestSuites=1, numPassedTestSuites=1,
                       testResults=[dict(name=str(self.source), status="passed", assertionResults=[case])])
        def check():
            mutations.check_stage(fixture, self.source, [dict(name="test")], False, strict=False)
        check()
        self.assertFalse(scenarios.tests_from_jest(fixture, "test", 0)[1])
        for key in ("numTotalTests","numTotalTestSuites","numPassedTests","numPassedTestSuites","wasInterrupted"):
            self.assertTrue(scenarios.tests_from_jest({k:v for k,v in fixture.items() if k != key}, "test", 0)[1])
        for delta in (dict(numPassingAsserts=0),dict(invocations=True),dict(invocations=2),
                      dict(retryReasons=["failure"]),dict(numPassingAsserts=True)):
            fixture["testResults"][0]["assertionResults"] = [dict(case, **delta)]
            self.assertTrue(scenarios.tests_from_jest(fixture, "test", 0)[1])
            with self.assertRaises(ValueError):
                check()
        for missing in ("numPassingAsserts","invocations","failing"):
            fixture["testResults"][0]["assertionResults"] = [{k:v for k,v in case.items() if k != missing}]
            with self.assertRaises(ValueError):
                check()
