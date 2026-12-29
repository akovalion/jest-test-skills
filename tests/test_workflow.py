"""Synthetic stage records in temporary modules. Never alter installed skills or user reports."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from test_mutation_proof import manual_evidence, run_evidence


SCRIPT = Path(__file__).resolve().parents[1] / "skills/qa-explore/scripts/workflow.py"
spec = importlib.util.spec_from_file_location('workflow', SCRIPT)
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)
review = flow.handoff.helper("test-review/scripts/review_scope.py")
CLOCK = dict(started=1, ended=30, seconds=29, wait=12, work=17)


class Delivery(unittest.TestCase):
    def setUp(self, *, with_integration=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        work = home / "work"
        env = patch.dict(os.environ, {"QA_WORK_ROOT": str(work)})
        env.start()
        self.addCleanup(env.stop)
        self.root = home / "example"
        # Manual-only delivery now measures the launcher and installed files. No project code runs.
        bin_dir = home / "mock-bin"
        bin_dir.mkdir()
        (bin_dir / "node").symlink_to(sys.executable)
        os.environ.update(PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""), NODE_OPTIONS="")
        fixture = self.root / "node_modules/jest/bin/jest.js"
        fixture.parent.mkdir(parents=True)
        fixture.write_text("throw Error('must never be run')")
        self.folder = self.root / "openspec/changes/price"
        delta = self.folder / "specs/cost"
        delta.mkdir(parents=True)
        (delta / "spec.md").write_text("## ADDED Requirements\n### Requirement: Price\n"
            "Price SHALL double.\n#### Scenario: Double\n- **WHEN** input 2\n- **THEN** output 4\n")
        (self.folder / "proposal.md").write_text("## Impact\ncost")
        (self.root / "price.js").write_text("module.exports = x => x*2")
        (self.root / "price.test.js").write_text("test('Double', () => expect(double(2)).toBe(4))")
        if with_integration:
            (self.root / "flow.test.js").write_text("test('int', () => expect(double(2)).toBe(4))")
        (self.folder / "design.md").write_text('coverage-policy: {"combined":{"files":["price.js"],"goals":{"lines":95},"baseline":{}}}\n'
                                              "## Existing Tests\nReview the original price test.\n")
        self.tasks = self.folder / "tasks.md"
        self.tasks.write_text("## 1. unit: cost\n- [ ] 1.1 «Price» / «Double» - `price.test.js`, verify result\n")
        self.task = Path(self.state()["task"])
        self.task.mkdir(parents=True)

    def state(self):
        return flow.handoff.inspect(self.root)

    def record(self, role, content):
        state = self.state()
        path = Path(state["next"][role])
        body = content + "\nSynthetic fixture only\n"
        if role == "verify" and content == "discussion":
            proof = flow.handoff.discussion_proof(path, body, state["reports"], CLOCK)
            body += flow.CLOCK + json.dumps(dict(CLOCK, discussion_proof=proof)) + "\n"
        path.write_text(body)
        return path

    def begin(self):
        name, _ = self.approve()
        return flow.publish(self.root, None, "begin", name, CLOCK)

    def draft(self, body="partial\nFixture results and remaining work"):
        state = self.state()
        draft = state["delivery"]
        if "[x]" in self.tasks.read_text():
            if not hasattr(self, "proof"):
                self.proof = manual_evidence(state)
            body += "\n" + self.proof
        Path(draft["draft"]).write_text(body)
        return state, draft["key"]

    def test_delivery_is_version_bound_and_not_repeated(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        state, key = self.draft()
        result = flow.deliver(state, key, CLOCK)
        self.assertEqual((result["current"], result["review_mode"]), (["plan", "begin", "apply"], "tests"))
        self.assertIn("qa-time: ", Path(result["report"]).read_text())
        with self.assertRaises(ValueError):
            flow.deliver(state, key, CLOCK)
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)

    def stage(self, role, content):
        name = Path(self.state()["next"][role]).name
        path = self.task / ("draft-" + name)
        path.write_text(content)
        return name, path

    def approve(self):
        info, _ = review.prepare(self.root, None, force=True, expect="plan")
        Path(info["draft"]).write_text("ok\nindependent: yes\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]) + "\n")
        review.submit(self.root, None, True, info["key"], None, "plan")
        self.assertFalse(Path(info["draft"]).exists())
        return self.stage("begin", "started\nApproval for this fixture only")

    def test_begin_probe_checks_approval_and_never_repeats_a_published_start(self):
        name, _ = self.approve()
        with self.assertRaises(ValueError):
            flow.publish(self.root, None, "begin", "stale", CLOCK, probe=True)
        probes = self.task / "mutation-probes"
        self.assertFalse(probes.exists())
        probes.write_text("Occupied")
        result = flow.publish(self.root, None, "begin", name, CLOCK, probe=True)
        self.assertIn("probe_error", result)
        self.assertNotIn("probe", result)
        self.assertEqual(self.state()["current"], ["plan", "begin"])
        self.assertEqual(probes.read_text(), "Occupied")
        self.assertTrue(Path(result["snapshot"]).is_file())
        with self.assertRaises(ValueError):
            flow.publish(self.root, None, "begin", name, CLOCK, probe=True)
        self.assertEqual(len(list(self.task.glob("????-begin-*.md"))), 1)

    def test_one_file_per_submission_and_no_extra_verify_timer(self):
        name, draft = self.approve()
        start = flow.publish(self.root, None, "begin", name, CLOCK)
        self.assertEqual(start["current"], ["plan", "begin"])
        self.assertEqual(start["started"], CLOCK["ended"])
        self.assertFalse(draft.exists())
        self.assertIn(Path(start["snapshot"]).name, Path(start["report"]).read_text())
        self.assertEqual(flow.io.load(Path(start["snapshot"])), flow.handoff.pc.inventory(self.root))
        with self.assertRaises(ValueError):
            flow.publish(self.root, None, "begin", name, CLOCK)
        state, key = self.draft()
        flow.deliver(state, key, dict(CLOCK, started=30, ended=59))
        self.assertFalse(Path(state["delivery"]["draft"]).exists())
        info, _ = review.prepare(self.root, None)
        Path(info["draft"]).write_text("limited\nindependent: yes\nopen E1 initial evidence | Synthetic missing evidence\n" +
                                     "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        review.submit(self.root, None, False, info["key"], None, "tests")
        name, draft = self.stage("verify", "discussion\nSynthetic missing evidence")
        with flow.io.locked(self.root), self.assertRaisesRegex(ValueError, "active"):
            flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertTrue(draft.exists())
        # Keep the three measured intervals consecutive. Overlaps have separate coverage.
        output = flow.publish(self.root, None, "verify", name, dict(CLOCK, started=59, ended=88))
        self.assertTrue(output["created"])
        self.assertFalse(draft.exists())
        self.assertFalse((self.task / "stage-times").exists())
        audit = flow.audit(self.state())
        self.assertIn("begin | started | - | 29 | 12 | 17 |", audit)
        self.assertIn("apply | partial | - | 29 | 12 | 17 |", audit)
        self.assertIn("verify | discussion | - | 29 | 12 | 17 |", audit)
        self.assertIn("Ожидание ответа измерено на 3 из 5 этапов", audit)
        self.assertIn("ожидание в секундах 36, работа 51", audit)
        self.assertFalse(flow.audit(self.state(), name, CLOCK)["created"])
        self.assertEqual(sum(bool(flow.handoff.PATTERN.fullmatch(p.name)) for p in self.task.iterdir()), 5)

    def test_begin_time_belongs_to_verified_start_and_cannot_be_counted_in_apply(self):
        begin = self.begin()
        path = Path(begin["report"])
        body = path.read_text()
        self.assertIn(flow.CLOCK, body)
        path.write_text(body.replace('"wait": 12', '"wait": 10'))
        self.assertEqual(self.state()["route"]["action"], "check-apply")
        path.write_text(body)
        state, key = self.draft()
        legacy = dict(started=1, ended=70, seconds=69, wait=18, work=51)
        flow.deliver(state, key, legacy)
        report = flow.audit(self.state())
        self.assertIn("begin | started | - | 29 | 12 | 17 |", report)
        self.assertIn("apply | partial | - | 40 | нет данных | нет данных |", report)
        self.assertIn("исключено пересечение", report)
        self.assertIn("ожидание в секундах 12, работа 17", report)

    def test_plan_recall_survives_edits_until_an_independent_replacement(self):
        self.begin()
        state, key = self.draft()
        flow.deliver(state, key, CLOCK)
        self.record("tests", "limited")
        name, _ = self.stage("verify", "review-plan\nRecheck an untrusted plan review")
        flow.publish(self.root, None, "verify", name, CLOCK)
        for path, replacement in ((self.root / "price.test.js", "// edited test"),
                                  (self.tasks, self.tasks.read_text().replace("[ ]", "[x]")),
                                  (self.root / "jest.config.js", "module.exports={}")):
            path.write_text(replacement)
            now = self.state()
            self.assertEqual((now["route"]["action"], now["current"]), ("review-plan", []))
            self.assertNotIn("delivery", now)
            with self.assertRaises(ValueError):
                flow.deliver(state, key, CLOCK)
        self.tasks.write_text(self.tasks.read_text().replace("[x]", "[ ]"))
        self.begin()
        self.assertEqual(self.state()["current"], ["plan", "begin"])

    def test_start_requires_the_original_snapshot_after_resume(self):
        before = Path(self.begin()["snapshot"])
        state, key = self.draft()
        data = before.read_bytes()
        before.write_bytes(data + b" ")
        self.assertEqual(self.state()["route"]["action"], "check-apply")
        with self.assertRaises(ValueError):
            flow.deliver(state, key, CLOCK)
        before.rename(self.task / "lost.json")
        self.assertNotIn("delivery", self.state())
        before.write_bytes(data)
        self.assertEqual(flow.deliver(state, key, CLOCK)["review_mode"], "tests")

    def test_unplanned_semantic_edit_before_update_snapshot_still_requires_reopen(self):
        self.begin()
        original = self.tasks.read_text()
        self.tasks.write_text(original.replace("[ ]", "[x]"))
        spec = self.folder / "specs/cost/spec.md"
        spec.write_text(spec.read_text().replace("output 4", "output 5"))
        self.assertEqual(self.state()["route"]["action"], "qa-update")
        with self.assertRaisesRegex(ValueError, "qa-update"):
            review.prepare(self.root, None, force=True, expect="plan")
        snapshot = flow.handoff.pc.inventory(self.root)
        before = self.task / "before-update.json"
        before.write_text(json.dumps(snapshot))
        with self.assertRaisesRegex(ValueError, "snapshot"):
            flow.plan(self.state(), "update", CLOCK, snapshot)
        result = flow.plan(self.state(), "update", CLOCK, snapshot, before)
        self.assertIn("1.1", " ".join(result["issues"]))
        self.assertTrue(self.state()["needs_update"])
        self.tasks.write_text(original)
        result = flow.plan(self.state(), "update", CLOCK, flow.handoff.pc.inventory(self.root), before)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["route"], self.state()["route"])
        self.assertEqual(self.state()["route"]["action"], "review-plan")
        self.begin()
        self.assertEqual(self.state()["current"], ["plan", "begin"])

    def test_unchanged_approved_update_returns_route_without_timing_or_review(self):
        self.approve()
        original = self.state()
        answer = self.task / "answers.md"
        answer.write_text("Owner repeats the approved rule")
        self.assertEqual(self.state()["route"]["action"], "qa-update")
        answer.rename(self.task / "processed-answer.md")
        snapshot = flow.handoff.pc.inventory(self.root)
        before = self.task / "before-repeat.json"
        flow.io.put(before, snapshot)
        result = flow.plan(self.state(), "update", CLOCK, snapshot, before)
        self.assertTrue(result["unchanged"])
        self.assertEqual(result["route"], original["route"])
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        self.assertFalse((self.task / "stage-times").exists())
        answer.write_text("A different decision")
        result = flow.plan(self.state(), "update", CLOCK, snapshot, before)
        self.assertEqual(result["status"], "changes")
        self.assertNotIn("unchanged", result)

    def test_history_checks_receipts_without_inventory_or_final_validation(self):
        self.approve()
        def history():
            with patch.object(sys, "argv", ["review_scope.py", "--history"]), \
                    patch.object(Path, "cwd", return_value=self.root), \
                    patch.object(review.handoff.pc, "inventory", side_effect=AssertionError):
                return review.main()
        row, = history()
        self.assertEqual((row["number"], row["role"], row["result"]), (1, "plan", "ok"))
        other = self.folder.with_name("another")
        other.mkdir()
        self.assertEqual(history(), [])
        other.rename(self.task / "inactive")
        report = Path(self.state()["reports"]["plan"]["path"])
        report.write_text(report.read_text().replace("fixture evidence", "edited", 1))
        with self.assertRaisesRegex(ValueError, "receipt"):
            history()
        self.folder.rename(self.task / "no-change")
        self.assertEqual(history(), [])

    def test_shared_helpers_keep_live_inputs_and_reject_swapped_installation(self):
        helper = flow.handoff.helper
        evidence = helper("unit-tests/scripts/verify_evidence.py")
        self.assertIs(evidence.handoff, flow.handoff)
        self.assertIs(evidence.gate, helper("unit-tests/scripts/coverage_gate.py"))
        self.assertIs(review.handoff, flow.handoff)
        self.assertIs(helper("qa-apply/scripts/mutation_runner.py").io, flow.io)
        script = self.task / "kit/qa-explore/scripts/probe.py"
        script.parent.mkdir(parents=True)
        script.write_text("x = 1")
        with patch.object(flow.handoff, "source", script):
            name = "qa-explore/scripts/probe.py"
            self.assertIs(helper(name), helper(name))
            script.write_text("x = 200")
            with self.assertRaisesRegex(ValueError, "changed"):
                helper(name)
            script.rename(self.task / "external.py")
            script.symlink_to(self.task / "external.py")
            with self.assertRaisesRegex(ValueError, "symlink"):
                helper(name)

    def test_pre_start_checkbox_change_needs_review_before_another_consent(self):
        self.approve()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        self.assertEqual(self.state()["route"]["action"], "review-plan")
        self.assertNotIn("plan", self.state()["current"])

    def test_lost_snapshot_and_changed_plan_require_fresh_work_without_old_credit(self):
        before = Path(self.begin()["snapshot"])
        before.rename(self.task / "lost.json")
        original = self.tasks.read_text()
        self.tasks.write_text(original.replace("[ ]", "[x]"))
        snapshot = flow.handoff.pc.inventory(self.root)
        path = self.task / "before-update.json"
        path.write_text(json.dumps(snapshot))
        (self.folder / "proposal.md").write_text("## Impact\ncost\nClarified")
        def update():
            return flow.plan(self.state(), "update", CLOCK, flow.handoff.pc.inventory(self.root), path)
        self.assertIn("reopen all tasks", " ".join(update()["issues"]))
        self.tasks.write_text(original)
        self.assertEqual(update()["status"], "ok")
        self.assertEqual(self.state()["route"]["action"], "review-plan")
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "full")
        self.assertTrue(Path(self.begin()["snapshot"]).exists())
        self.assertEqual(self.state()["current"], ["plan", "begin"])

    def test_begin_rejects_stale_approval_and_untrusted_paths(self):
        name, draft = self.approve()
        with self.assertRaises(ValueError):
            flow.publish(self.root, None, "begin", "../" + name, CLOCK)
        (self.task / "answers.md").write_text("new decision")
        self.assertEqual(self.state()["route"]["action"], "qa-update")
        with self.assertRaisesRegex(ValueError, "qa-update"):
            flow.publish(self.root, None, "begin", name, CLOCK)
        self.assertTrue(draft.exists())
        self.assertFalse(list(self.task.glob("before-*")))
        self.assertFalse((self.task / name).exists())

    def test_publication_never_replaces_a_concurrent_destination(self):
        name, draft = self.approve()
        destination = self.task / name
        rename = flow.io.rename_atomic
        def intervene(source, target, **kwargs):
            target.write_text("external writer")
            return rename(source, target, **kwargs)
        with patch.object(flow.io, "rename_atomic", side_effect=intervene), self.assertRaises(OSError):
            flow.publish(self.root, None, "begin", name, CLOCK)
        self.assertEqual(destination.read_text(), "external writer")
        self.assertTrue(draft.read_text().startswith("started\nApproval"))

    def test_no_verify_on_broken_chain_or_unsubstantiated_final(self):
        self.begin()
        self.record("apply", "partial")
        name, draft = self.stage("verify", "blocked\nNo review yet")
        with self.assertRaisesRegex(ValueError, "Review"):
            flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertFalse((self.task / name).exists())
        self.record("tests", "limited")
        name, draft = self.stage("verify", "final\nNo proof")
        with self.assertRaises(ValueError):
            flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertFalse((self.task / name).exists())

    def test_done_needs_checked_tasks_on_first_delivery(self):
        self.begin()
        state, key = self.draft("done\nUnchecked")
        with self.assertRaisesRegex(ValueError, "Open or missing"):
            flow.deliver(state, key, CLOCK)
        self.assertFalse(list(self.task.glob("????-apply-*.md")))

    def test_pending_stops_before_mutations_or_review_but_open_question_allows_work(self):
        design = self.folder / "design.md"
        design.write_text(design.read_text() + "\n## Open Questions\n### OQ-001\n"
            "- Статус - открыт\n- Вопрос - Extra scenario?\n- Факт - Unknown\n"
            "- Связь - Price\n- До ответа - Defer\n")
        self.begin()
        runner = flow.handoff.helper("qa-apply/scripts/mutation_runner.py")
        self.assertTrue(runner.check_route(self.root, "price")["questions"]["block_archive"])
        (self.task / "oq-pending.md").write_text("new question")
        state, key = self.draft()
        self.assertEqual(state["route"]["action"], "qa-update")
        for action in (lambda: flow.handoff.expect(state, "begin"), lambda: review.prepare(self.root, None),
                       lambda: runner.check_route(self.root, "price"), lambda: flow.deliver(state, key, CLOCK)):
            with self.assertRaisesRegex(ValueError, "qa-update"):
                action()
        self.assertFalse(list(self.task.glob("????-apply-*.md")))

    def test_owner_reply_after_begin_stops_before_another_test_review(self):
        name, _ = self.approve()
        flow.publish(self.root, None, "begin", name, CLOCK)
        state, key = self.draft()
        flow.deliver(state, key, CLOCK)
        answer = self.task / "answers.md"
        answer.write_text("Owner clarified a threshold")
        self.assertEqual(self.state()["route"]["action"], "qa-update")
        with self.assertRaisesRegex(ValueError, "answers.md"):
            review.prepare(self.root, None)
        answer.rename(self.task / "processed-answer.md")
        self.assertEqual(self.state()["route"]["action"], "review-tests")
        self.assertEqual(len(list(self.task.glob("????-plan-*.md"))), 1)

    def test_same_submission_after_test_findings_keeps_the_review(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        body = "done\nInitial delivery\n" + run_evidence(self.task)
        state, key = self.draft(body)
        flow.deliver(state, key, CLOCK)
        info, _ = review.prepare(self.root, None, expect="tests")
        Path(info["draft"]).write_text("changes\nindependent: yes\nopen T1 initial test_fixes | check amount\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]) + "\n")
        review.submit(self.root, None, False, info["key"], None, "tests")
        for candidate in (body, body.replace("delivery", "delivery.")):
            state, key = self.draft(candidate)
            with self.assertRaisesRegex(ValueError, "No new evidence"):
                flow.deliver(state, key, CLOCK)
        existing, _ = review.prepare(self.root, None)
        self.assertEqual((existing["mode"], existing["pending"]), ("existing", ["T1"]))
        report = Path(existing["report"])
        data = review.receipt(report)
        raw = report.read_text().partition(review.MARK)[0].replace("initial test_fixes", "initial")
        data["categories"].update(test_fixes=[], unclassified=["T1"])
        data["hash"] = review.digest([report.name, raw, data])
        report.write_text(raw + review.MARK + json.dumps(data) + "\n")
        state, key = self.draft(body.replace("delivery", "delivery."))
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)

    def test_mixed_findings_need_a_real_change_before_another_test_review(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        body = "done\nInitial note\n" + run_evidence(self.task)
        state, key = self.draft(body)
        flow.deliver(state, key, CLOCK)
        info, _ = review.prepare(self.root, None, expect="tests")
        Path(info["draft"]).write_text("changes\nindependent: yes\nopen T7 initial test_fixes | price mismatch\n"
            "open E9 initial evidence | missing coverage result\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]) + "\n")
        review.submit(self.root, None, False, info["key"], None, "tests")
        state, key = self.draft(body.replace("Initial", "Updated"))
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        test = self.root / "price.test.js"
        test.write_text(test.read_text() + "\n")
        self.proof = manual_evidence(self.state())
        run_evidence(self.task, refresh=True)
        state, key = self.draft(body)
        self.assertEqual(flow.deliver(state, key, CLOCK)["route"]["action"], "review-tests")
        second, _ = review.prepare(self.root, None)
        self.assertEqual((second["mode"], second["pending"]), ("focus", ["E9", "T7"]))

    def test_swapped_levels_fail_before_review_and_original_reports_are_reusable(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        raw = run_evidence(self.task)
        paths = review.run_paths(raw)
        swapped = dict(paths, unit=paths["integration"], integration=paths["unit"])
        for bad in (swapped, dict(paths, lists=paths["lists"][::-1]),
                    dict(swapped, lists=paths["lists"][::-1])):
            state, key = self.draft("done\nqa-runs: " + json.dumps(bad))
            with self.assertRaisesRegex(ValueError, "listTests|planned unit"):
                flow.deliver(state, key, CLOCK)
            self.assertNotIn("apply", self.state()["current"])
        state, key = self.draft("done\n" + raw)
        self.assertEqual(flow.deliver(state, key, CLOCK)["route"]["action"], "review-tests")
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)

    def test_legacy_reversed_binding_is_repairable_without_a_new_jest_run(self):
        self.begin()
        raw = run_evidence(self.task)
        paths, facts = review.run_paths(raw), []
        hashes = review.checked_runs(self.task, paths, facts=facts)
        saved = dict(runs=hashes, run_facts=review.digest(sorted(facts)))
        previous = self.task / "old-delivery.md"
        previous.write_text("done\n" + raw)
        self.assertFalse(flow.changed_reports(review, saved, paths, hashes, facts, previous))
        old = dict(paths, unit=paths["integration"], integration=paths["unit"])
        previous.write_text("done\nqa-runs: " + json.dumps(old))
        self.assertTrue(flow.changed_reports(review, saved, paths, hashes, facts, previous))
        saved["run_facts"] = "levels:" + review.digest(facts)
        self.assertFalse(flow.changed_reports(review, saved, paths, hashes, facts, previous))

    def test_bad_report_stops_done_before_review(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        state, key = self.draft("done\n" + run_evidence(self.task))
        for path, invalid in (("unit.json", "{}"), ("integration.json", '{"success":false}'),
                              ("coverage-proof/combined/run.json", '{"success":true,"wasInterrupted":true}')):
            with self.subTest(path=path):
                source = self.task / path
                original = source.read_bytes()
                source.write_text(invalid)
                with self.assertRaisesRegex(ValueError, "qa-runs|Jest run"):
                    flow.deliver(state, key, CLOCK)
                source.write_bytes(original)
                self.assertNotIn("apply", self.state()["current"])

    def test_empty_level_only_allows_partial(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        state, key = self.draft("done\n" + run_evidence(self.task))
        (self.task / "int-list.json").write_text("[]")
        with self.assertRaisesRegex(ValueError, "partial"):
            flow.deliver(state, key, CLOCK)
        self.assertNotIn("apply", self.state()["current"])
        state, key = self.draft("partial\nOnly unit has an agreed scenario")
        self.assertEqual(flow.deliver(state, key, CLOCK)["result"], "partial")

    def discussion(self, partial=False, verdict="discussion"):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        body = "partial\nInitial note" if partial else "done\nInitial note\n" + run_evidence(self.task)
        state, key = self.draft(body)
        flow.deliver(state, key, CLOCK)
        info, _ = review.prepare(self.root, None, expect="tests")
        status, fact = ("ok", "manual checked | 1.1 | verified fixture phases") if partial else (
            "changes", "open E1 initial evidence | missing installation check")
        Path(info["draft"]).write_text(status + "\nindependent: yes\n" + fact + "\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        review.submit(self.root, None, False, info["key"], None, "tests")
        name, _ = self.stage("verify", verdict + "\nWaiting for data")
        return body, flow.publish(self.root, None, "verify", name, CLOCK)

    def test_evidence_ready_before_verify_goes_directly_to_review(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        state, key = self.draft()
        flow.deliver(state, key, CLOCK)
        info, _ = review.prepare(self.root, None)
        rows = ["changes", "independent: yes", "open E1 initial evidence | need both suites"]
        rows.extend("axis " + a + " | checked inputs" for a in info["axes"])
        Path(info["draft"]).write_text("\n".join(rows))
        saved = review.submit(self.root, None, False, info["key"], None, "tests")
        self.assertEqual(saved["route"]["action"], "collect-evidence")
        state, key = self.draft("partial\nDifferent description only")
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        state, key = self.draft("done\nNew results\n" + run_evidence(self.task))
        self.assertEqual(flow.deliver(state, key, CLOCK)["route"]["action"], "review-tests")
        updated, _ = review.prepare(self.root, None, expect="tests")
        self.assertEqual((updated["pending"], updated["mode"]), (["E1"], "focus"))
        self.assertFalse(list(self.task.glob("????-verify-*.md")))

    def test_evidence_note_cannot_reopen_review_after_discussion(self):
        body, saved = self.discussion()
        self.assertEqual(saved["route"]["action"], "collect-evidence")
        for candidate in (body.replace("Initial note", "Initial note."), body.replace("Initial note", "New description only")):
            state, key = self.draft(candidate)
            with self.assertRaisesRegex(ValueError, "No new evidence"):
                flow.deliver(state, key, CLOCK)
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)

    def test_evidence_copy_at_different_path_is_not_a_new_result(self):
        body, _ = self.discussion()
        report = self.task / "unit.json"
        copied = self.task / "unit-2.json"
        copied.write_bytes(report.read_bytes())
        state, key = self.draft(body.replace('"unit.json"', '"unit-2.json"'))
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        data = json.loads(copied.read_text())
        copied.write_text(json.dumps(data, sort_keys=True, indent=4) + "\n")
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        data["startTime"] = 1234567
        copied.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "startTime"):
            flow.deliver(state, key, CLOCK)
        data["startTime"] = time.time_ns() // 1_000_000
        copied.write_text(json.dumps(data))
        self.assertEqual(flow.deliver(state, key, CLOCK)["route"]["action"], "review-tests")
        self.assertEqual(review.prepare(self.root, None)[0]["pending"], ["E1"])

    def test_factual_addition_after_discussion_reaches_focus_without_a_new_apply(self):
        self.discussion()
        progress = self.task / "progress.md"
        progress.write_text("qa-resume: check CI later\n")
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")
        progress.write_text("E1 clean install confirmed in attached run 234\n")
        info, _ = review.prepare(self.root, None)
        self.assertEqual((info["mode"], info.get("added"), info["pending"]), ("focus", ["progress.md"], ["E1"]))
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 1)

    def test_partial_note_cannot_request_another_review(self):
        body, _ = self.discussion(partial=True)
        state, key = self.draft(body + ".")
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        self.assertEqual(review.prepare(self.root, None)[0]["mode"], "existing")

    def test_same_verify_uses_current_report_and_cannot_double_count_time(self):
        _, saved = self.discussion()
        name, draft = self.stage("verify", "discussion\nWaiting for data.")
        replay = flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertEqual(replay["verify"], saved["verify"])
        self.assertEqual(replay["report"], saved["report"])
        self.assertFalse(replay["created"])
        self.assertEqual(len(list(self.task.glob("????-verify-*.md"))), 1)
        self.assertEqual(len(list(self.task.glob("jest-audit-*.md"))), 1)
        # A new blocking fact must still allow a change of verdict.
        name, _ = self.stage("verify", "blocked\nNew external blocker")
        changed = flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertNotEqual(changed["verify"], saved["verify"])
        self.assertEqual(self.state()["reports"]["verify"]["result"], "blocked")

    def test_changed_limitations_are_preserved_even_if_verdict_stays_the_same(self):
        _, saved = self.discussion()
        text = "discussion\nWaiting for data.\nNew restriction from ticket EXT-2"
        name, _ = self.stage("verify", text)
        changed = flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertNotEqual(changed["verify"], saved["verify"])
        self.assertIn("EXT-2", (self.task / changed["verify"]).read_text())
        name, _ = self.stage("verify", text + ".\n")
        repeated = flow.publish(self.root, None, "verify", name, CLOCK)
        self.assertTrue(repeated["existing"])
        self.assertEqual(len(list(self.task.glob("????-verify-*.md"))), 2)

    def test_partial_discussion_can_collect_new_proof_without_replaying_review(self):
        self.begin()
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        state, key = self.draft()
        flow.deliver(state, key, CLOCK)
        info, _ = review.prepare(self.root, None, expect="tests")
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1 | verified fixture phases\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]) + "\n")
        review.submit(self.root, None, False, info["key"], None, "tests")
        self.assertEqual(self.state()["route"]["action"], "collect-evidence")
        self.record("verify", "discussion")
        state, key = self.draft()
        self.assertEqual(state["route"]["action"], "collect-evidence")
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            flow.deliver(state, key, CLOCK)
        state, key = self.draft("done\nNew proof for missing check in install.log\n" + run_evidence(self.task))
        self.assertEqual(flow.deliver(state, key, CLOCK)["route"]["action"], "review-tests")
        updated, _ = review.prepare(self.root, None, expect="tests")
        self.assertEqual((updated["mode"], updated["added"]), ("focus", ["apply", "qa-runs"]))

    def test_snapshot_matches_legacy_plan_id_and_catches_unrelated_edits(self):
        before = self.task / "before.json"
        flow.io.put(before, flow.handoff.pc.inventory(self.root))
        (self.root / "other.js").write_text("unrelated")
        snapshot = {}
        state = flow.handoff.inspect(self.root, capture_snapshot=snapshot)
        self.assertEqual(state["plan_id"], flow.handoff.pc.plan_id(self.root, "price"))
        result = flow.plan(state, "update", CLOCK, snapshot, before)
        self.assertEqual(result["status"], "changes")
        self.assertEqual(result["diff"]["outside"], ["other.js"])
        self.assertFalse((self.task / "stage-times").exists())

    def test_individual_and_batch_journal_counts_stay_distinct(self):
        marker = "QM-ACCEPT | " + "1" * 32 + " | " + "2" * 64 + "\n"
        (self.task / "mutations.md").write_text(marker * 2)
        self.assertIn("Принято пакетов по QM-ACCEPT 1, индивидуальных отметок ЗАЧЁТ 0", flow.audit(self.state()))

    def test_wrong_role_and_missing_begin_stop_before_review(self):
        self.record("plan", "ok")
        self.record("apply", "done")
        state = self.state()
        self.assertEqual(state["route"]["action"], "check-apply")
        self.assertNotIn("delivery", state)
        for expected in ("begin", "tests"):
            with self.assertRaises(ValueError):
                flow.handoff.expect(state, expected)
        with self.assertRaises(ValueError):
            flow.deliver(state, "unknown", CLOCK)

    def test_missing_delivery_and_changed_plan_require_different_recovery(self):
        self.begin()
        state, key = self.draft()
        self.assertEqual(state["review_mode"], "resume-apply")
        self.tasks.write_text(self.tasks.read_text().replace("verify result", "new threshold"))
        now = self.state()
        self.assertEqual(now["review_mode"], "plan")
        with self.assertRaisesRegex(ValueError, "Версия плана"):
            flow.handoff.expect(now, "begin", state["plan_id"])
        with self.assertRaises(ValueError):
            flow.deliver(now, key, CLOCK)
        self.assertFalse(Path(state["next"]["apply"]).exists())

    def test_draft_rejected_on_changed_start_or_new_files(self):
        self.begin()
        state, key = self.draft()
        Path(state["reports"]["begin"]["path"]).write_text("started\nDifferent fixture approval")
        with self.assertRaises(ValueError):
            flow.deliver(state, key, CLOCK)
        self.assertEqual(self.state()["route"]["action"], "check-apply")
        self.begin()
        state, key = self.draft()
        (self.root / "other.js").write_text("module.exports=1")
        with self.assertRaises(ValueError):
            flow.deliver(state, key, CLOCK)
        self.assertFalse(list(self.task.glob("????-apply-*.md")))

    def test_unfinished_mutation_and_false_batch_block_delivery(self):
        self.begin()
        state, key = self.draft("done\nqa-batch: fake")
        with self.assertRaises(ValueError):
            flow.deliver(state, key, CLOCK)
        (self.task / "mutations.md").write_text("АКТИВНА | module | file | original")
        state, key = self.draft()
        with self.assertRaisesRegex(ValueError, "Unresolved mutation"):
            flow.deliver(state, key, CLOCK)
        self.assertFalse(list(self.task.glob("????-apply-*.md")))

    def test_lint_blocks_ok_even_if_draft_claims_complete_review(self):
        self.tasks.write_text(self.tasks.read_text().replace("`price.test.js`", "тот же файл"))
        info, _ = review.prepare(self.root, None)
        self.assertEqual(info["plan_check"]["status"], "changes")
        Path(info["draft"]).write_text("ok\nindependent: yes\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        with self.assertRaisesRegex(ValueError, "Нельзя принять план"):
            review.submit(self.root, None, False, info["key"], None)
        self.assertFalse(Path(info["report"]).exists())

    def test_no_wait_time_guesses_or_duplicate_plan_timer(self):
        with patch.object(flow.handoff.time, "time", return_value=30):
            self.assertEqual(flow.timing(1, 12), CLOCK)
            self.assertEqual(flow.timing(1, 0)["work"], 29)
            self.assertEqual(flow.timing(1, 29)["work"], 0)
            for started, wait in ((1, 30), (1, -1), (31, 1), (None, 0), (1, True)):
                with self.subTest(started=started, wait=wait), self.assertRaises(ValueError):
                    flow.timing(started, wait)
        self.assertIsNone(flow.timing(None)["seconds"])
        self.assertIsNone(flow.timing(1)["wait"])
        self.assertIsNone(flow.timing(1)["work"])
        for invalid in (None, -1, True, 30):
            self.assertEqual(flow.durations(dict(seconds=29, wait=invalid)), (29, None, None))
        self.assertEqual(flow.durations(dict(seconds=29, wait=12)), (29, 12, 17))
        state = self.state()
        snapshot = flow.handoff.pc.inventory(self.root)
        before = self.task / "before.json"
        flow.io.put(before, snapshot)
        for clock in (CLOCK, flow.timing(None)):
            self.assertEqual(flow.plan(state, "propose", clock, snapshot, before)["status"], "ok")
        files = list(self.task.glob("stage-times/*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text()), dict(CLOCK, plan=state["plan_id"], stage="propose"))
        self.assertEqual(flow.plan(state, "update", flow.timing(None), snapshot, before)["status"], "ok")
        report = flow.audit(self.state())
        self.assertIn("propose | проверка плана | - | 29 | 12 | 17 |", report)
        self.assertIn("update | проверка плана | - | нет данных | нет данных | нет данных |", report)
        self.assertIn("Ожидание ответа измерено на 1 из 2 этапов", report)

    def test_legacy_start_without_time_and_partial_apply_measurement(self):
        self.record("begin", "started")
        Path(self.state()["next"]["apply"]).write_text("partial\nqa-time: " + json.dumps(dict(seconds=20)))
        report = flow.audit(self.state())
        self.assertIn("begin | started | - | нет данных | нет данных | нет данных |", report)
        self.assertIn("apply | partial | - | 20 | нет данных | нет данных |", report)
        self.assertIn("ожидание в секундах нет данных, работа нет данных", report)

    def test_audit_no_double_count_and_no_raw_contents(self):
        info, _ = review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\n" +
            "\n".join(f"axis {a} | private fixture evidence" for a in info["axes"]))
        review.submit(self.root, None, False, info["key"], int(time.time()) - 25)
        name, _ = self.stage("begin", "started\nLocal approval")
        flow.publish(self.root, None, "begin", name, CLOCK)
        state, key = self.draft()
        flow.deliver(state, key, CLOCK)
        self.record("tests", "changes")
        verify = self.record("verify", "discussion")
        self.record_run("xyz", {"id":"xyz", "launches":3, "elapsed":7, "saved_by_grouping":3,
            "metrics":[{"cached":False, "seconds":{"before":1, "during":2, "after":3}},
                       {"cached":True, "seconds":{}}]})
        self.record_run("abc", {"id":"abc", "launches":1, "elapsed":2}, "stopped")
        state = self.state()
        report = flow.audit(state)
        self.assertFalse(list(self.task.glob("jest-audit*")))
        for literal in ("Ревью с таймером 1 из 2", "из них прервано 1", "по 2 из 2 пакетов 4",
                        "before 1, during 2, after 3", "групп по журналу 1", "29 | 12 |"):
            self.assertIn(literal, report)
        self.assertNotIn("private fixture", report)
        self.assertNotIn(str(self.root), report)
        result = flow.audit(state, verify.name, CLOCK)
        self.assertTrue(result["created"])
        output = Path(result["report"])
        self.assertEqual(output.parent, self.task)
        self.assertIn("verify | discussion | - | 29 | 12 |", output.read_text())
        self.assertIn("verify | discussion | - | 29 | 12 |", flow.audit(state))
        self.assertIn(verify.name, output.read_text())
        self.assertFalse(flow.audit(state, verify.name, CLOCK)["created"])
        with self.assertRaises(ValueError):
            flow.audit(state, "other.md", CLOCK)
        self.assertEqual(state, self.state())

    def record_run(self, marker, row, name="result"):
        path = self.task / "mutation-runs" / marker
        path.mkdir(parents=True)
        (path / (name + ".json")).write_text(json.dumps(row))

    def test_manual_jest_measurements_are_separate_and_unique(self):
        path = self.task / "mutation-individual/one"
        path.mkdir(parents=True)
        for name, start in (("before", 100), ("during", 600), ("after", 600)):
            (path / (name + ".json")).write_text(json.dumps(
                dict(startTime=start, testResults=[dict(name="secret.js", endTime=start+300)])))
        report = flow.audit(self.state())
        self.assertIn("индивидуальных запусков по JSON 2", report)
        self.assertIn("0.6", report)
        self.assertIn("повтор JSON", report)
        self.assertNotIn("secret.js", report)

    def test_audit_cannot_follow_external_destination(self):
        self.begin()
        self.record("apply", "partial")
        self.record("tests", "limited")
        verify = self.record("verify", "discussion")
        destination = self.task / ("jest-audit-" + verify.name.split("-")[0] + ".md")
        victim = self.root.parent / "other.md"
        victim.write_text("preserve")
        destination.symlink_to(victim)
        with self.assertRaises(ValueError):
            flow.audit(self.state(), verify.name, CLOCK)
        self.assertEqual(victim.read_text(), "preserve")
