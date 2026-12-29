"""Offline review routing, scope and receipt compatibility."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from test_mutation_proof import manual_evidence, run_evidence


SCRIPT = Path(__file__).resolve().parents[1] / "skills/test-review/scripts/review_scope.py"
spec = importlib.util.spec_from_file_location("review_scope", SCRIPT)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)
LOCAL = "scope local | По diff изменено только пояснение, исходный контракт тот же"


class ReviewRoutes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        env = patch.dict(os.environ, QA_WORK_ROOT=str(home / "reports"))
        env.start()
        self.addCleanup(env.stop)
        self.root = home / "module"
        fixture = self.root / "node_modules/jest/bin/jest.js"
        fixture.parent.mkdir(parents=True)
        fixture.write_text("throw Error('must never be run')")
        (home / "node").symlink_to(sys.executable)
        os.environ.update(PATH=str(home) + os.pathsep + os.environ.get("PATH", ""), NODE_OPTIONS="")
        self.change = self.root / "openspec/changes/price"
        delta = self.change / "specs/cost"
        delta.mkdir(parents=True)
        (delta / "spec.md").write_text(
            "## ADDED Requirements\n### Requirement: Amount\nPrice SHALL add one.\n"
            "#### Scenario: adds 1\n- **WHEN** input is 1\n- **THEN** output is 2\n")
        (self.change / "proposal.md").write_text("## Impact\ncost\n")
        (self.root / "price.js").write_text("module.exports = x => x+1")
        (self.root / "flow.test.js").write_text("test('int', () => expect(add(1)).toBe(2))")
        (self.change / "design.md").write_text('coverage-policy: {"combined":{"files":["price.js"],"goals":{"lines":90},"baseline":{}}}\n'
                                               "## Existing Tests\nNo previous tests in src or test.\n")
        self.tasks = self.change / "tasks.md"
        self.tasks.write_text("## 1. unit: cost\n- [ ] 1.1 «Amount» / «adds 1» - `price.test.js`, verify result\n"
                              "## 2. Окружение\n- [ ] 2.1 Настроить Jest\n")
        self.task = Path(self.state()["task"])
        self.task.mkdir(parents=True)

    def state(self):
        return review.handoff.inspect(self.root)

    def preview(self, **kwargs):
        return review.prepare(self.root, None, **kwargs)[0]

    def submit(self, info, verdict, *lines, axes=None):
        draft = [verdict, "independent: yes"]
        draft += ["axis " + name + " | checked against source" for name in axes or info["axes"]]
        Path(info["draft"]).write_text("\n".join(draft + list(lines)))
        return review.submit(self.root, None, False, info["key"], None, info["role"])

    def record(self, role, text):
        if role == "begin":
            name = Path(self.state()["next"]["begin"]).name
            (self.task / ("draft-" + name)).write_text(text)
            flow = review.handoff.helper("qa-explore/scripts/workflow.py")
            return flow.publish(self.root, None, role, name, flow.timing(None))
        if role == "apply" and "begin" in self.state()["current"] and "qa-batch:" not in text:
            text += "\n" + manual_evidence(self.state()) + "\n" + run_evidence(self.task, refresh=True)
            return self.deliver(text)
        Path(self.state()["next"][role]).write_text(text + "\n")

    def discussion(self, text):
        state = self.state()
        name = Path(state["next"]["verify"]).name
        (self.task / ("draft-" + name)).write_text("discussion\n" + text)
        flow = review.handoff.helper("qa-explore/scripts/workflow.py")
        return flow.publish(self.root, None, "verify", name, flow.timing(None))

    def deliver(self, text):
        state = self.state()
        Path(state["delivery"]["draft"]).write_text(text)
        flow = review.handoff.helper("qa-explore/scripts/workflow.py")
        return flow.deliver(state, state["delivery"]["key"], flow.timing(None))

    def enter_tests(self):
        self.submit(self.preview(expect="plan"), "ok")
        self.record("begin", "started\nFixture for local review")
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        (self.task / "mutations.md").write_text("АКТИВНА | fixture | price.js\nСНЯТА | fixture | price.js\n")
        self.test = self.root / "price.test.js"
        self.test.write_text("test('adds 1', () => expect(add(1)).toBe(2))\n")
        self.record("apply", "done\nFixture without batch")
        return self.preview(expect="tests")

    def test_json_format_is_not_a_review_change_but_a_new_target_is(self):
        draft = self.task / "mutation-plan.json"
        plan = {"plan_id": "current", "groups": [{"before": "price + 1", "after": "price - 1"}]}
        draft.write_text(json.dumps(plan))
        self.submit(self.enter_tests(), "changes", "open T1 initial test_fixes | price mismatch")
        draft.write_text(json.dumps(plan, sort_keys=True, indent=4) + "\n")
        self.assertEqual(self.preview()["mode"], "existing")
        draft.write_text(json.dumps(plan).replace("price + 1", "price + 2"))
        self.assertNotEqual(self.preview()["mode"], "existing")
        draft.write_text('{"groups":[],"groups":[]}')
        with self.assertRaises(ValueError):
            self.preview()

    def test_no_git_compare_both_anchors_and_detect_changed_copy(self):
        first = self.enter_tests()
        original = self.test.read_bytes()
        self.submit(first, "changes", "open T1 initial test_fixes | price mismatch")
        self.assertFalse((self.root / ".git").exists())
        self.test.write_bytes(original + b"// local edit\n")
        middle = self.test.read_bytes()
        self.record("apply", "done\nFirst change")
        second = self.preview()
        self.assertEqual(second["mode"], "focus")
        refs = second["sources"][self.test.name]
        self.assertEqual(refs["prior"], refs["full"])
        self.assertEqual(Path(refs["prior"]).read_bytes(), original)
        self.assertFalse(Path(refs["prior"]).stat().st_mode & 0o077)
        self.submit(second, "changes", LOCAL, "open T1 repeat test_fixes | still missing")
        self.test.write_bytes(middle + b"// second edit\n")
        self.record("apply", "done\nSecond change")
        third = self.preview()
        self.assertEqual(third["mode"], "focus")
        refs = third["sources"][self.test.name]
        self.assertEqual(Path(refs["prior"]).read_bytes(), middle)
        self.assertEqual(Path(refs["full"]).read_bytes(), original)
        saved = list((self.task / "review-sources").iterdir())
        self.assertEqual(len(saved), 3)  # Two unit revisions and the unchanged integration suite.
        self.assertEqual({p.read_bytes() for p in saved}, {original, middle, (self.root/"flow.test.js").read_bytes()})
        Path(refs["full"]).write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "snapshot changed"):
            self.submit(third, "changes", LOCAL, "open T1 repeat test_fixes | still missing")
        self.assertEqual(self.preview()["mode"], "full")

    def test_no_git_plan_compare_deduplicates_and_does_not_save_unrelated_data(self):
        original = self.tasks.read_bytes()
        self.submit(self.preview(), "changes", "open P1 initial plan_fixes | review naming")
        self.assertEqual(len(list((self.task / "review-sources").iterdir())), 1)
        self.tasks.write_text(self.tasks.read_text().replace("verify", "review"))
        info = self.preview()
        self.assertEqual(info["mode"], "focus")
        row, = info["sources"].values()
        self.assertEqual(Path(row["full"]).read_bytes(), original)
        self.submit(info, "ok", LOCAL, "closed P1 | source compared")
        self.assertEqual(len(list((self.task / "review-sources").iterdir())), 1)

    def test_prior_test_findings_reach_next_author_without_restoring_old_approval(self):
        result = self.submit(self.enter_tests(), "changes",
                             "open T1 initial test_fixes | unclear input",
                             "open P1 initial plan_fixes | clarify threshold source",
                             "open D1 initial team_decision | confirm scope")
        before = self.task / "before.json"
        before.write_text(json.dumps(review.handoff.pc.inventory(self.root)))
        design = self.change / "design.md"
        design.write_text(design.read_text() + "\n## Decisions\nConfirmed P1 and D1 in QA-42.\n")
        flow = review.handoff.helper("qa-explore/scripts/workflow.py")
        flow.plan(self.state(), "update", {}, review.handoff.pc.inventory(self.root), before)
        plan = self.preview()
        self.assertEqual(plan["pending"], [])
        self.submit(plan, "ok")
        for expected in (["plan"], ["plan", "begin"]):
            if len(expected) == 2:
                self.record("begin", "started\nNew fixture scope")
            state = json.loads(subprocess.check_output([sys.executable, "-IB", review.handoff.__file__],
                                                       cwd=self.root, timeout=10))
            self.assertEqual(state["current"], expected)
            self.assertNotIn("tests", state["reports"])
            self.assertEqual(state["pending_tests"], dict(path=result["report"], categories=result["categories"]))
        self.record("apply", "done\nUpdated tests")
        self.assertEqual(self.preview()["pending"], ["D1", "P1", "T1"])

    def test_grouped_ids_survive_focus_and_history(self):
        first = self.enter_tests()
        result = self.submit(first, "changes", "open T1 initial test_fixes | price.test.js assertion",
                             "open D1 initial team_decision | team to confirm contract",
                             "open E1 initial evidence | need clean install")
        self.assertEqual(result["categories"]["test_fixes"], ["T1"])
        self.assertIn("qa-apply", result["owners"]["test_fixes"])
        self.assertIn("команда", result["owners"]["team_decision"])
        self.assertIn("Автор реализации", result["owners"]["evidence"])
        self.assertEqual(self.state()["route"]["action"], "qa-apply")
        self.test.write_text("const add = require('./price')\n" + self.test.read_text())
        self.record("apply", "done\nFixed test fixture")
        info = self.preview()
        self.assertEqual((info["mode"], info["changed"]), ("focus", ["price.test.js"]))
        self.assertEqual(info["categories"], result["categories"])
        follow = self.submit(info, "changes", LOCAL, "closed T1 | price.test.js now fixed",
                             "open D1 repeat team_decision | still awaits confirmation",
                             "open E1 repeat evidence | clean install not available")
        self.assertFalse(follow["categories"]["test_fixes"])
        self.assertEqual(follow["categories"]["team_decision"], ["D1"])
        self.assertEqual(follow["categories"]["evidence"], ["E1"])
        self.assertEqual(self.state()["route"]["action"], "collect-evidence")
        run = subprocess.run([sys.executable, "-IB", SCRIPT, "--history"], cwd=self.root,
                             text=True, capture_output=True, check=True, timeout=15)
        last = json.loads(run.stdout)[-1]
        self.assertEqual(last["categories"], follow["categories"])
        self.assertEqual(last["owners"], follow["owners"])
        self.assertEqual(self.preview()["owners"], follow["owners"])
        self.assertEqual(last["open"], {"D1": "repeat", "E1": "repeat"})
        self.assertEqual(last["closed"], ["T1"])
        self.assertEqual(last["reason"], follow["reason"])
        self.discussion("Open questions and missing proof")
        self.assertEqual(self.state()["route"]["action"], "collect-evidence")
        self.test.write_text(self.test.read_text() + "\n")
        self.record("apply", "done\nUpdated test fixture")
        repeated = self.preview()
        self.assertEqual(repeated["mode"], "full")
        self.assertIn("другой этап", repeated["reason"])

    def test_follow_up_fixes_use_original_full_review_without_a_pass_or_file_quota(self):
        helpers = [self.root / f"case{i}.test.js" for i in range(4)]
        for path in helpers:
            path.write_text("test('value', () => expect(1).toBe(1))")
        first = self.enter_tests()
        self.assertEqual(first["mode"], "full")
        self.submit(first, "changes", "open T1 initial test_fixes | inconsistent expectation",
                    "open T2 initial test_fixes | missing assertion")
        for path in helpers:
            path.write_text(path.read_text() + "\n")
        self.record("apply", "done\nSame local fix in four files")
        second = self.preview()
        self.assertEqual((second["mode"], second["changed"]), ("focus", [p.name for p in helpers]))
        self.submit(second, "changes", LOCAL, "closed T1 | all four files checked",
                    "open T2 repeat test_fixes | one assertion remains")
        self.assertEqual(self.preview()["mode"], "existing")
        self.test.write_text(self.test.read_text() + "\n")
        self.record("apply", "done\nCorrect one test")
        third = self.preview()
        self.assertEqual((third["mode"], third["pending"], third["changed"]), ("focus", ["T2"], [self.test.name]))
        self.assertEqual(third["full_review"], first["report"])
        self.assertEqual(third["prior"], second["report"])
        self.assertEqual(third["since_full"], sorted([p.name for p in helpers] + [self.test.name]))
        self.assertEqual(self.preview(force=True)["mode"], "full")
        for lines in (("closed T2 | requires local rationale",), (LOCAL,)):
            with self.assertRaises(ValueError):
                self.submit(third, "ok", *lines, "manual checked | 1.1 | checked original reports")
        self.submit(third, "changes", LOCAL, "open T2 repeat test_fixes | check actual called value")
        self.test.write_text(self.test.read_text() + "\n")
        self.record("apply", "done\nFinal targeted change")
        last = self.preview()
        self.assertEqual((last["mode"], last["full_review"]), ("focus", first["report"]))
        with self.assertRaises(ValueError):
            self.submit(last, "ok", LOCAL, "closed T2 | checked actual called value",
                        "manual checked | 1.1 | checked original reports", axes=last["axes"][:-1])
        result = self.submit(last, "ok", LOCAL, "closed T2 | checked actual called value",
                             "manual checked | 1.1 | checked original reports")
        self.assertEqual(result["route"]["action"], "qa-verify")
        self.assertEqual(self.preview()["mode"], "existing")
        Path(first["report"]).rename(self.task / "lost-full.md")
        self.assertNotIn("tests", self.state()["current"])
        self.assertEqual(self.preview()["mode"], "full")

    def test_existing_focus_ok_cannot_survive_damage_to_its_full_review(self):
        first = self.preview()
        self.submit(first, "changes", "open P1 initial plan_fixes | unclear explanation")
        self.tasks.write_text(self.tasks.read_text().replace("verify", "review"))
        self.submit(self.preview(), "ok", LOCAL, "closed P1 | reference now confirmed")
        self.assertEqual(self.preview()["mode"], "existing")
        path = Path(first["report"])
        path.write_text(path.read_text().replace("unclear", "altered"))
        self.assertEqual(self.state()["route"]["action"], "review-plan")
        self.assertEqual(self.preview()["mode"], "full")

    def test_repeated_plan_focus_stops_on_contract_change_or_missing_full_receipt(self):
        initial = self.preview()
        self.submit(initial, "changes", "open P1 initial plan_fixes | unclear explanation")
        self.tasks.write_text(self.tasks.read_text().replace("verify", "review"))
        first = self.preview()
        self.assertEqual(first["mode"], "focus")
        self.submit(first, "changes", LOCAL, "open P1 repeat plan_fixes | clarify source")
        self.tasks.write_text(self.tasks.read_text().replace("review", "explain"))
        second = self.preview()
        self.assertEqual((second["mode"], second["pending"]), ("focus", ["P1"]))
        spec = self.change / "specs/cost/spec.md"
        origin = spec.read_text()
        spec.write_text(origin.replace("output is 2", "output is 3"))
        self.assertEqual(self.preview()["mode"], "full")
        spec.write_text(origin)
        Path(initial["report"]).rename(self.task / "lost.md")
        self.assertEqual(self.preview()["mode"], "full")
        with self.assertRaises(ValueError):
            self.submit(second, "ok", LOCAL, "closed P1 | clarified source")

    def test_only_new_proof_can_be_checked_locally_after_discussion(self):
        self.submit(self.preview(), "ok")
        self.record("begin", "started\nFixture for local review")
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        (self.root / "price.test.js").write_text("test('adds 1', () => expect(add(1)).toBe(2))\n")
        proof = manual_evidence(self.state())
        self.deliver("partial\n" + proof)
        first = self.preview()
        self.submit(first, "changes", "open E1 initial evidence | need both run results")
        self.discussion("Waiting for both runs")
        self.deliver("done\n" + proof + "\n" + run_evidence(self.task))
        info = self.preview()
        self.assertEqual((info["mode"], info["pending"], info["added"]), ("focus", ["E1"], ["apply", "qa-runs"]))
        self.assertFalse(info["changed"])
        self.submit(info, "ok", LOCAL, "closed E1 | supplied matching results",
                    "manual checked | 1.1 | verified all phases")
        self.assertEqual(self.preview()["mode"], "existing")

    def test_pause_only_progress_is_not_an_evidence_change(self):
        self.submit(self.enter_tests(), "ok", "manual checked | 1.1 | verified all phases")
        progress = self.task / "progress.md"
        for line in ("", "\r\n", "qa-resume: finish later\n", "qa-resume: check helper\n\n"):
            progress.write_text(line)
            self.assertEqual(self.preview()["mode"], "existing")
        progress.write_text("qa-resume: finish later\nT-1 Received 400 not 404\n")
        self.assertNotEqual(self.preview()["mode"], "existing")

    def test_note_requires_review_but_does_not_repeat_the_whole_suite(self):
        self.submit(self.enter_tests(), "ok", "manual checked | 1.1 | verified all phases")
        (self.task / "progress.md").write_text("Pause after testing")
        info = self.preview()
        self.assertEqual((info["mode"], info["added"]), ("focus", ["progress.md"]))
        (self.task / "inputs.md").write_text("New source of truth")
        self.assertNotEqual(self.state()["review_mode"], "tests")

    def test_shared_changes_force_full_even_after_focus(self):
        self.submit(self.enter_tests(), "changes", "open T1 initial test_fixes | verify amount")
        self.test.write_text(self.test.read_text() + "\n")
        self.record("apply", "done\nFirst fix")
        self.submit(self.preview(), "changes", LOCAL, "open T1 repeat test_fixes | verify result")
        self.test.write_text(self.test.read_text() + "\n")
        (self.root / "jest.config.js").write_text("module.exports = {}")
        self.record("apply", "done\nNew setup")
        info = self.preview()
        self.assertEqual(info["mode"], "full")
        self.assertIn("jest.config.js", info["dependencies"])

    def test_expect_mismatch_does_not_prepare_or_write(self):
        state = dict(self.state(), route=dict(reason="Нет сдачи", action="check-apply"))
        with patch.object(review.handoff, "inspect", return_value=state), \
                patch.object(review.handoff.pc, "inventory", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "review_mode=plan.*Нет сдачи.*check-apply"):
                self.preview(expect="tests")
            with self.assertRaisesRegex(ValueError, "check-apply"):
                self.preview()
        for args in ([], ["--submit", "invalid"]):
            result = subprocess.run([sys.executable, "-IB", SCRIPT, "--expect", "tests", *args],
                                    cwd=self.root, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("review_mode=plan", result.stderr)
        self.assertEqual(list(self.task.iterdir()), [])
        self.enter_tests()
        with self.assertRaisesRegex(ValueError, "review_mode=tests"):
            self.preview(expect="plan")

    def test_test_edits_do_not_resolve_contract_or_team_decisions(self):
        first = self.enter_tests()
        self.submit(first, "changes", "open P1 initial plan_fixes | incorrect requirement")
        self.test.write_text(self.test.read_text() + "\n")
        self.assertEqual(self.state()["route"]["action"], "qa-update")
        runner = review.handoff.helper("qa-apply/scripts/mutation_runner.py")
        with self.assertRaisesRegex(ValueError, "No pending"):
            runner.check_route(self.root, "price")

    def test_no_automatic_credit_for_ticks_after_lost_snapshot(self):
        self.enter_tests()
        source = self.task / ("before-" + Path(self.state()["reports"]["begin"]["path"]).stem + ".json")
        source.rename(self.task / "lost.json")
        info = self.preview(force=True, expect="plan")
        self.assertEqual(info["plan_check"]["status"], "changes")
        self.assertIn("откройте все задачи", " ".join(info["plan_check"]["issues"]))
        self.tasks.write_text(self.tasks.read_text().replace("[x]", "[ ]"))
        self.assertEqual(self.preview(force=True, expect="plan")["plan_check"]["status"], "ok")

    def test_decision_only_keeps_archive_closed_without_requesting_apply(self):
        result = self.submit(self.enter_tests(), "changes", "open D1 initial team_decision | confirm contract")
        self.assertEqual(result["route"]["action"], "qa-verify")
        self.assertFalse(result["categories"]["test_fixes"])
        self.discussion("Open question for the team")
        state = self.state()
        self.assertEqual(state["route"]["action"], "team-decision")
        flow = review.handoff.helper("qa-explore/scripts/workflow.py")
        report = flow.audit(state)
        self.assertIn("Можно открыть CR на Хабе для обсуждения.", report)
        self.assertEqual(flow.audit(state, portable=True)["current"]["cr"], "discussion")
        self.assertIn("в самом CR", state["route"]["reason"])
        self.assertIn("Правки тестов 0", report)
        self.assertIn("Решения команды 1. D1. " + result["owners"]["team_decision"], report)
        self.assertEqual(state["reports"]["tests"]["result"], "changes")
        self.record("verify", "final\nPremature final report")
        self.assertNotIn("verify", self.state()["current"])
        self.test.write_text(self.test.read_text() + "\n")
        self.assertEqual(self.state()["route"]["action"], "team-decision")
        runner = review.handoff.helper("qa-apply/scripts/mutation_runner.py")
        with self.assertRaisesRegex(ValueError, "No pending"):
            runner.check_route(self.root, "price")

    def test_orphan_needs_explicit_full_plan_review(self):
        self.submit(self.preview(), "ok")
        self.record("apply", "done\nOrphaned report")
        (self.root / "price.js").write_text("module.exports = x => x + 1")
        for kwargs in ({}, {"expect": "plan"}, {"force": True}, {"force": True, "expect": "tests"}):
            with self.assertRaisesRegex(ValueError, "check-apply"):
                self.preview(**kwargs)
        info = self.preview(force=True, expect="plan")
        self.assertEqual((info["role"], info["mode"]), ("plan", "full"))

    def test_scope_retains_anchors_and_lists_changed_dependencies(self):
        self.submit(self.preview(), "changes", "open P1 initial plan_fixes | review the explanation")
        initial = self.tasks.read_text()
        self.tasks.write_text(initial.replace("verify", "check"))
        info = self.preview()
        self.assertEqual(info["mode"], "focus")
        self.assertEqual(self.preview(force=True)["mode"], "full")
        for before, after in (("unit", "integration"), ("Настроить", "Удалить"),
                              ("price.test.js", "other.test.js"), ("adds 1", "adds 2"), ("[ ]", "[x]")):
            with self.subTest(before=before):
                self.tasks.write_text(initial.replace(before, after))
                info = self.preview()
                self.assertEqual(info["mode"], "full")
                self.assertIn("openspec/changes/price/tasks.md", info["dependencies"])
        self.tasks.write_text(initial.replace("verify", "check"))
        (self.task / "inputs.md").write_text("Changed threshold")
        (self.root / "price.js").write_text("module.exports = x => x + 3")
        info = self.preview()
        self.assertEqual(info["mode"], "full")
        self.assertEqual(info["dependencies"], ["T/inputs.md", "price.js"])

    def test_focus_requires_six_axes_scope_and_all_id_resolutions(self):
        self.submit(self.preview(), "changes", "open P1 initial plan_fixes | missing explanation")
        self.tasks.write_text(self.tasks.read_text().replace("verify", "check"))
        info = self.preview()
        close = "closed P1 | comment now clear"
        with self.assertRaises(ValueError):
            self.submit(info, "ok", close)
        with self.assertRaises(ValueError):
            self.submit(info, "ok", LOCAL, close, axes=info["axes"][:-1])
        with self.assertRaises(ValueError):
            self.submit(info, "ok", LOCAL)
        with self.assertRaises(ValueError):
            self.submit(info, "ok", LOCAL, "open P1 repeat evidence | missing proof")
        with self.assertRaises(ValueError):
            self.submit(info, "changes", LOCAL, "open P1 repeat other | invalid category")
        self.assertFalse(Path(info["report"]).exists())
        self.submit(info, "ok", LOCAL, close)

    def test_invalid_plan_cannot_receive_ok(self):
        self.tasks.write_text(self.tasks.read_text().replace("`price.test.js`", "тот же файл"))
        info = self.preview()
        self.assertEqual(info["mode"], "full")
        self.assertIn("plan_check", info["reason"])
        with self.assertRaisesRegex(ValueError, "tasks.md"):
            self.submit(info, "ok")
        self.assertFalse(Path(info["report"]).exists())
        self.submit(info, "changes", "open P1 initial plan_fixes | missing test path")
        self.assertEqual(self.preview()["mode"], "existing")

    def test_block_second_writer_before_numbering_the_review(self):
        info = self.preview()
        io = review.handoff.helper("qa-apply/scripts/mutation_io.py")
        with io.locked(self.root), self.assertRaisesRegex(ValueError, "active"):
            self.submit(info, "ok")
        self.assertFalse(Path(info["report"]).exists())
        self.assertEqual(self.submit(info, "ok")["route"]["action"], "qa-apply")

    def test_no_new_full_review_for_unchanged_unverified_facts(self):
        self.enter_tests()
        log = self.task / "mutations.md"
        # A closed pair with no matching proof is reviewable. An active mutation is not.
        log.write_text("АКТИВНА | fixture | price.js\nСНЯТА | fixture | price.js\n")
        info = self.preview()
        self.assertFalse(info["evidence_ok"])
        self.submit(info, "changes", "open E1 initial evidence | incomplete restore log")
        self.assertEqual(self.preview()["mode"], "existing")
        log.write_text("")
        info = self.preview()
        self.assertEqual(info["mode"], "full")
        self.submit(info, "limited", "open E1 repeat evidence | unverified restore log")
        self.assertEqual((self.preview()["mode"], self.preview()["result"]), ("existing", "limited"))
        log.write_text("АКТИВНА | f | src\nСНЯТА | f | src\n")
        self.assertEqual(self.preview()["mode"], "full")

    def test_existing_report_is_read_only_until_new_facts_or_recall(self):
        first = self.preview()
        saved = self.submit(first, "ok")
        same = self.preview()
        self.assertEqual((same["mode"], same["report"]), ("existing", saved["report"]))
        self.assertNotIn("draft", same)
        with self.assertRaisesRegex(ValueError, "already submitted"):
            self.submit(first, "ok")
        self.assertEqual(self.preview(force=True)["mode"], "full")
        (self.task / "answers.md").write_text("Decision on a requirement")
        with self.assertRaisesRegex(ValueError, "qa-update"):
            self.preview()

    def test_cannot_reuse_recalled_test_review(self):
        self.submit(self.enter_tests(), "changes", "open D1 initial team_decision | confirm contract")
        self.assertEqual(self.preview()["mode"], "existing")
        self.record("verify", "review-tests\nPrior scope disputed")
        self.assertEqual(self.preview()["mode"], "full")

    def test_unverified_mutations_exclude_focus_and_ok(self):
        self.submit(self.enter_tests(), "changes", "open T1 initial test_fixes | assertion needed")
        self.test.write_text(self.test.read_text() + "\n")
        self.record("apply", "done\nqa-batch: unknown")
        info = self.preview()
        self.assertFalse(info["evidence_ok"])
        self.assertEqual(info["mode"], "full")
        with self.assertRaises(ValueError):
            self.submit(info, "ok", "closed T1 | test changed")
        self.submit(info, "limited", "closed T1 | test changed", "open E1 new-fact evidence | missing batch")

    def test_manual_review_needs_proof_and_a_closed_journal(self):
        info = self.enter_tests()
        self.assertEqual(info["evidence_mode"], "manual-review-required")
        with self.assertRaisesRegex(ValueError, "manual mutation"):
            self.submit(info, "ok")
        for ids in ("8.8", "1.1,1.1", "1.1,8.8"):
            with self.assertRaisesRegex(ValueError, "manual checked"):
                self.submit(info, "ok", f"manual checked | {ids} | wrong task checked")
        self.submit(info, "ok", "manual checked | 1.1 | fixture phase results and exact restore")
        for log in ["", "АКТИВНА | fixture | price.js\n"]:
            (self.task / "mutations.md").write_text(log)
            info = self.preview()
            self.assertFalse(info["evidence_ok"])
            with self.assertRaisesRegex(ValueError, "Unverified"):
                self.submit(info, "ok", "manual checked | unproven manual claim")

    def test_missing_approval_cannot_resume_apply_or_keep_reviews_current(self):
        self.submit(self.preview(expect="plan"), "ok")
        path = Path(self.state()["reports"]["plan"]["path"])
        original = path.read_text()
        def drop_proof(expected):
            path.write_text(original.partition(review.MARK)[0])
            state = self.state()
            self.assertEqual((state["current"], state["route"]["action"]), ([], expected))
            self.assertNotIn("delivery", state)
            self.assertEqual(self.preview(force=True, expect="plan")["mode"], "full")
            path.write_text(original)
        drop_proof("review-plan")
        self.record("begin", "started\nFixture for local review")
        drop_proof("check-apply")
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))
        (self.root / "price.test.js").write_text("test('adds 1', () => expect(add(1)).toBe(2))\n")
        self.record("apply", "done\nFixture without batch")
        self.submit(self.preview(), "ok", "manual checked | 1.1 | fixture phase results")
        drop_proof("check-apply")
        self.assertIn("tests", self.state()["current"])
        tests = Path(self.state()["reports"]["tests"]["path"])
        tests.write_text(tests.read_text().partition(review.MARK)[0])
        self.assertEqual(self.state()["route"]["action"], "review-tests")
        self.assertEqual(self.preview()["mode"], "full")

    def test_removed_receipt_cannot_clear_a_pending_id(self):
        path = Path(self.submit(self.enter_tests(), "changes", "open R-01 initial test_fixes | check amount")["report"])
        path.write_text(path.read_text().partition(review.MARK)[0])
        info = self.preview()
        self.assertEqual((info["mode"], info["pending"]), ("full", ["R-01"]))
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.submit(info, "ok", "manual checked | 1.1 | fixture phase results")

    def test_changed_json_cannot_reuse_review(self):
        info = self.enter_tests()
        self.submit(info, "ok", "manual checked | 1.1 | fixture phase results")
        self.assertEqual(self.preview()["mode"], "existing")
        for name in ("unit.json", "integration.json", "unit-list.json", "coverage-proof/combined/run.json"):
            path = self.task / name
            data = path.read_bytes()
            path.write_bytes(data + b" ")
            self.assertEqual(self.preview()["mode"], "full")
            path.write_bytes(data)
            self.assertEqual(self.preview()["mode"], "existing")

    def test_new_and_repeated_open_require_one_role_specific_category(self):
        info = self.preview()
        for key in ("", "unclassified", "unknown", "test_fixes", "plan_fixes evidence"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "категория"):
                self.submit(info, "limited", f"open P1 initial {key} | incomplete review")
            self.assertFalse(Path(info["report"]).exists())
        result = self.submit(info, "changes", "open P1 initial team_decision | need approval")
        self.assertEqual(result["route"]["action"], "team-decision")
        self.assertEqual(list(result["owners"]), ["team_decision"])
        self.tasks.write_text(self.tasks.read_text().replace("verify", "check"))
        with self.assertRaisesRegex(ValueError, "категория"):
            self.submit(self.preview(), "changes", LOCAL, "open P1 repeat | no decision yet")

    def test_legacy_receipt_preserves_ids_and_cannot_narrow(self):
        info = self.preview()
        path = Path(self.submit(info, "changes", "open P1 initial plan_fixes | old review format")["report"])
        data = review.receipt(path)
        body = path.read_text().partition(review.MARK)[0].replace("initial plan_fixes", "initial")
        for key in ("started", "ended", "work", "wait"):
            data.pop(key)
        data["seconds"] = 21
        data["categories"].update(plan_fixes=[], unclassified=["P1"])
        def legacy_record():
            saved = dict(data, hash=review.digest([path.name, body, data]))
            path.write_text(body + review.MARK + json.dumps(saved) + "\n")
        legacy_record()
        existing = self.preview()
        self.assertEqual(existing["mode"], "existing")
        self.assertIn("Рецензент", existing["owners"]["unclassified"])
        self.assertEqual(existing["route"]["action"], "inspect-findings")
        flow = review.handoff.helper("qa-explore/scripts/workflow.py")
        report = flow.audit(self.state())
        self.assertIn("Требуют разбора 1. P1", report)
        self.assertIn("| 21 | нет данных | нет данных |", report)
        for key in ("categories", "fixed", "reason", "plan_valid"):
            data.pop(key)
        legacy_record()
        self.tasks.write_text(self.tasks.read_text().replace("verify", "check"))
        updated = self.preview()
        self.assertEqual(updated["mode"], "full")
        self.assertEqual(updated["categories"]["unclassified"], ["P1"])
        self.assertEqual(updated["pending"], ["P1"])
        classified = self.submit(updated, "changes", "open P1 repeat evidence | source still missing")
        self.assertEqual(classified["categories"]["evidence"], ["P1"])
        self.assertFalse(classified["categories"]["unclassified"])

    def test_old_uncategorized_review_still_allows_genuine_new_evidence(self):
        info = self.enter_tests()
        path = Path(self.submit(info, "changes", "open T1 initial test_fixes | old issue")["report"])
        data = review.receipt(path)
        body = path.read_text().partition(review.MARK)[0].replace("initial test_fixes", "initial")
        data["categories"].update(test_fixes=[], unclassified=["T1"])
        data["hash"] = review.digest([path.name, body, data])
        path.write_text(body + review.MARK + json.dumps(data) + "\n")
        self.assertEqual(self.state()["route"]["action"], "inspect-findings")
        runner = review.handoff.helper("qa-apply/scripts/mutation_runner.py")
        self.assertEqual(runner.check_route(self.root, "price")["route"]["action"], "inspect-findings")
        self.test.write_text(self.test.read_text() + "\n")
        self.assertEqual(runner.check_route(self.root, "price")["route"]["action"], "qa-apply")

    def test_categories_are_bound_to_receipt(self):
        path = Path(self.submit(self.enter_tests(), "changes", "open T1 initial test_fixes | missing import")["report"])
        body, _, encoded = path.read_text().partition(review.MARK)
        data = json.loads(encoded)
        data["categories"].update(test_fixes=[], evidence=["T1"])
        path.write_text(body + review.MARK + json.dumps(data) + "\n")
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.state()
