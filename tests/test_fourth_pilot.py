"""Fourth pilot. Exercise real stage transitions with isolated records and synthetic Jest JSON."""
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_third_pilot as third
import test_review_routes as routes

runner = third.proofs.runner
H, W = third.H, third.workflow.flow
delivery = H.helper("qa-explore/scripts/delivery.py")
ARGS = ["integration.json", "unit.json", "int-list.json", "unit-list.json", "coverage-proof"]


class FourthPilot(unittest.TestCase):
    def setUp(self):
        self.pilot = third.ThirdPilot()
        self.addCleanup(self.pilot.doCleanups)

    def series(self):
        previous = third.proofs.ProofTests.start

        def start(case):
            case.design.write_text(case.design.read_text().replace('{"lines":95}', '{}'))
            previous(case)

        with patch.object(third.proofs.ProofTests, "start", start):
            case = self.pilot.fixture()
        (case.root/"flow.test.js").write_text("test('integration',()=>expect(1).toBe(1))")
        case.batch_id, _ = case.run_batch(case.spec["groups"], combine=True)
        shutil.copytree(case.root, case.task/"tmp/reference", ignore=shutil.ignore_patterns("node_modules"))
        third.proofs.run_evidence(case.task)
        reject = patch.object(runner.io, "timed_process", side_effect=AssertionError("unexpected Jest"))
        reject.start()
        self.addCleanup(reject.stop)
        return case

    def cli(self, c, *args, exit_code=0):
        with patch.object(sys, "argv", [W.__file__, *args]), patch.object(Path, "cwd", return_value=c.root), \
                patch.object(sys, "stdout", new_callable=StringIO) as output:
            self.assertEqual(W.main(), exit_code)
        return json.loads(output.getvalue())

    def draft(self, c, text="partial\nFixture"):
        state = c.state()
        draft = state["delivery"]
        Path(draft["draft"]).write_text(text)
        return state, draft["key"]

    def approve(self, c):
        info, _ = c.review.prepare(c.root, None, expect="tests")
        self.assertTrue(info["evidence_ok"])
        Path(info["draft"]).write_text("ok\nindependent: yes\n" + "\n".join(
            "axis " + name + " | independent inspection" for name in info["axes"]))
        c.review.submit(c.root, None, False, info["key"], None, "tests")
        return c.flow.audit(c.state(), portable=True)

    def test_partial_measurements_bind_and_allow_discussion_not_final(self):
        c = self.series()
        _, key = self.draft(c, "done\nFixture")
        with self.assertRaisesRegex(ValueError, "Discussion only"):
            self.cli(c, "--deliver", key, "--run-inputs", *ARGS)
        self.draft(c)
        result = self.cli(c, "--deliver", key, "--bind-copy", "tmp/reference", "--run-inputs", *ARGS)
        text = Path(result["report"]).read_text()
        self.assertEqual(text.count("qa-batch: "), 1)
        self.assertIn("qa-batch: " + c.batch_id, result["generated_fields"])
        self.assertEqual(len(result["generated_fields"]), 3)
        self.assertEqual(c.review.run_paths(text)["lists"], ARGS[2:4])
        audit = self.approve(c)
        now, facts = audit["current"], audit["observations"]
        self.assertTrue(now["mutations_reviewed"] and now["runs_bound"] and now["review_evidence"])
        self.assertEqual((facts["package"], facts["coverage_state"]), ("copy-only", "measured"))
        self.assertFalse(now["full_acceptance"])
        result = self.pilot.verify(c)
        self.assertEqual(result["cr"], "discussion")
        self.assertTrue(result["cr_message"].startswith("Можно открыть CR на Хабе"))
        self.assertEqual(H.inspect(c.root, for_chat=True)["cr"], "discussion")
        (c.task/"unit.json").write_text("{}")
        self.assertEqual(H.inspect(c.root, for_chat=True)["cr"], "unconfirmed")
        self.assertEqual(c.flow.audit(c.state(), portable=True)["current"]["cr"], "unconfirmed")
        self.assertNotIn("Можно открыть CR", c.flow.audit(c.state()))

    def test_missing_runs_never_imply_full_evidence(self):
        c = self.series()
        state, key = self.draft(c)
        result = c.flow.deliver(state, key, W.timing(None))
        self.assertEqual(result["generated_fields"], ["qa-batch: " + c.batch_id])
        audit = self.approve(c)
        now, facts = audit["current"], audit["observations"]
        self.assertTrue(now["mutations_reviewed"])
        self.assertFalse(now["runs_bound"] or now["review_evidence"] or now["full_acceptance"])
        self.assertTrue(facts["coverage_unavailable"])
        self.assertIsNone(facts["unmatched"])
        self.assertEqual(facts["coverage_state"], "not-bound")
        self.assertNotIn(str(c.task), json.dumps(audit))

    def test_automatic_binding_does_not_override_invalid_input_or_repair_receipt(self):
        c = self.series()
        marker = "qa-batch: " + c.batch_id
        for line in ("qa-batch: stale", "  " + marker, marker + "\n" + marker, "QA-BATCH: stale"):
            state, key = self.draft(c, "partial\nSynthetic\n" + line)
            with self.assertRaisesRegex(ValueError, "qa-batch"):
                c.flow.deliver(state, key, W.timing(None))
        state, key = self.draft(c, "partial\n" + third.proofs.run_evidence(c.task))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            c.flow.deliver(state, key, W.timing(None), run_inputs=ARGS)
        state, key = self.draft(c)
        with self.assertRaisesRegex(ValueError, "Missing qa-runs file"):
            c.flow.deliver(state, key, W.timing(None), run_inputs=["lost.json", *ARGS[1:]])
        self.assertFalse(list(c.task.glob("????-apply-*.md")))
        result = c.flow.deliver(state, key, W.timing(None))
        report = Path(result["report"])
        report.write_text(report.read_text().replace(marker, ""))
        self.assertFalse(c.review.prepare(c.root, None, expect="tests")[0]["evidence_ok"])

    def test_compare_after_tick_repair_in_separate_folder_without_new_jest(self):
        c = self.series()
        first = c.task/"tmp/reference"
        shadow = first/c.tasks.relative_to(c.root)
        shadow.write_text(shadow.read_text().replace("[x] 3 Helper", "[ ] 3 Helper"))
        original = shadow.read_bytes()
        state, key = self.draft(c)
        info = self.cli(c, "--package-check", "tmp/reference", "--copy", exit_code=1)
        self.assertEqual(info["changed"], [c.tasks.relative_to(c.root).as_posix()])
        self.assertNotIn("bind_args", info)
        with self.assertRaisesRegex(ValueError, "Package mismatch"):
            c.flow.deliver(state, key, W.timing(None), bind_copy="tmp/reference")
        self.assertFalse(list(c.task.glob("????-apply-*.md")))
        dest = info["copy_destination"]
        shutil.copytree(c.root, c.task/dest, ignore=shutil.ignore_patterns("node_modules"))
        info = self.cli(c, "--package-check", dest, "--copy")
        self.assertEqual(info["bind_args"], ["--bind-copy", dest])
        result = self.cli(c, "--deliver", key, *info["bind_args"], "--run-inputs", *ARGS)
        self.assertEqual(result["observations"]["package"]["status"], "copy-only")
        self.assertEqual(shadow.read_bytes(), original)
        self.assertTrue(self.cli(c, "--package-check", dest, exit_code=1)["previous_snapshot_conflict"])

    def test_explicit_mismatch_remains_diagnostic_and_is_never_repaired_in_place(self):
        c = self.series()
        state, key = self.draft(c)
        with self.assertRaisesRegex(ValueError, "partial mismatch"):
            c.flow.deliver(state, key, W.timing(None), bind_copy="tmp/reference", diagnose_package=True)
        shadow = c.task/"tmp/reference"/c.tasks.relative_to(c.root)
        shadow.write_text("stale")
        result = c.flow.deliver(state, key, W.timing(None), bind_copy="tmp/reference", diagnose_package=True)
        self.assertEqual(result["observations"]["package"]["status"], "mismatch")
        self.assertNotIn("ok", c.review.prepare(c.root, None, expect="tests")[0]["draft_format"]["verdicts"])
        self.pilot.review(c)
        with self.assertRaisesRegex(ValueError, "Package mismatch"):
            self.pilot.verify(c)
        self.assertFalse(H.inspect(c.root, for_chat=True)["review_status"]["discussion_allowed"])
        shadow.write_text("different stale contents")
        self.assertFalse(c.review.prepare(c.root, None, expect="tests")[0]["evidence_ok"])
        shadow.write_bytes(c.tasks.read_bytes())
        self.assertFalse(c.review.prepare(c.root, None, expect="tests")[0]["evidence_ok"])
        info = self.cli(c, "--package-check", "tmp/reference", "--copy", exit_code=1)
        self.assertTrue(info["previous_snapshot_conflict"])
        self.assertNotIn("bind_args", info)
        state, key = self.draft(c)
        with self.assertRaisesRegex(ValueError, "Previous Apply snapshot"):
            c.flow.deliver(state, key, W.timing(None), bind_copy="tmp/reference")

    def test_manual_bound_lists_keep_every_generated_field_through_final(self):
        c = self.pilot.fixture(third.coverage.ManualListReuse)
        self.assertEqual(c.collect("--individual")["reuse"], "bound")
        c.mutate()
        c.deliver(capture=True)
        shutil.copytree(c.root, c.task/"tmp/incoming", ignore=shutil.ignore_patterns("node_modules"))
        state, key = c.example.draft("done\nSynthetic results")
        result = W.deliver(state, key, third.workflow.CLOCK, run_inputs=ARGS, bind_package="tmp/incoming")
        saved = Path(result["report"]).read_text()
        for field in ("qa-runs:", "qa-package:", "qa-list-proof:", "qa-submission:"):
            self.assertEqual(saved.count(field), 1)
        self.assertEqual(saved.count("qa-individual:"), 2)
        review = third.workflow.review
        info, _ = review.prepare(c.root, None, expect="tests")
        self.assertTrue(info["evidence_ok"])
        Path(info["draft"]).write_text("ok\nindependent: yes\nmanual checked | 1.1,2.1 | fixture evidence\n" +
                                     "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        review.submit(c.root, None, False, info["key"], None, "tests")
        (c.task/"strict.json").write_text(json.dumps(dict(items=[dict(id="price", type="change", valid=True)])))
        name, _ = c.example.stage("verify", "final\nFixture results")
        result = W.publish(c.root, None, "verify", name, third.workflow.CLOCK,
                           dict(openspec="show.json", validation="strict.json", base_spec=[]))
        self.assertEqual(result["cr"], "final")
        self.assertTrue(W.audit(c.example.state(), portable=True)["current"]["full_acceptance"])

    def test_list_age_and_foreign_suite_checked_even_when_all_json_agree(self):
        c = self.series()
        state, key = self.draft(c)
        for name in ARGS[2:4]:
            os.utime(c.task/name, (1200,1200))
        with self.assertRaisesRegex(ValueError, "Stale --listTests"):
            c.flow.deliver(state, key, W.timing(None), run_inputs=ARGS)
        third.proofs.run_evidence(c.task, refresh=True)
        foreign = str(c.root/"nonexistent.test.js")
        for filename in (ARGS[0], "coverage-proof/combined/run.json"):
            path = c.task / filename
            data = json.loads(path.read_text())
            data["testResults"][0]["name"] = foreign
            path.write_text(json.dumps(data))
        (c.task/ARGS[2]).write_text(json.dumps([foreign]))
        with self.assertRaisesRegex(ValueError, "Missing or unsafe coverage input: nonexistent.test.js"):
            c.flow.deliver(state, key, W.timing(None), run_inputs=ARGS)
        self.assertFalse(list(c.task.glob("????-apply-*.md")))
        third.proofs.run_evidence(c.task, refresh=True)
        c.flow.deliver(state, key, W.timing(None), run_inputs=ARGS)
        self.approve(c)
        os.utime(c.task/ARGS[2], (1200,1200))
        self.assertFalse(c.review.prepare(c.root, None, expect="tests")[0]["evidence_ok"])

    def test_missing_package_file_cannot_reach_cr_via_evidence_finding(self):
        c = self.series()
        (c.task/"tmp/reference/add.js").rename(c.task/"saved-add.js")
        state, key = self.draft(c)
        c.flow.deliver(state, key, W.timing(None), bind_package="tmp/reference",
                       run_inputs=ARGS, diagnose_package=True)
        self.pilot.review(c)
        with self.assertRaisesRegex(ValueError, "Package mismatch"):
            self.pilot.verify(c)
        self.assertFalse(list(c.task.glob("????-verify-*.md")))
        self.assertEqual(H.inspect(c.root, for_chat=True)["cr"], "unconfirmed")

    def test_tampering_with_blocked_or_discussion_never_opens_cr(self):
        for verdict in ("blocked", "discussion"):
            with self.subTest(verdict=verdict):
                c = self.pilot.fixture(third.workflow.Delivery)
                _, result = c.discussion(verdict=verdict)
                self.assertEqual(result["cr"],verdict)
                if verdict == "discussion":
                    self.assertNotIn("qa-verify", result["route"]["reason"])
                path = Path(c.state()["reports"]["verify"]["path"])
                path.write_text(path.read_text().replace("blocked", "discussion", 1)
                                .replace("Waiting for data", "No restrictions"))
                current = H.inspect(c.root, for_chat=True)
                self.assertNotIn("verify", current["current"])
                self.assertEqual((current["cr"], current["route"]["action"]), ("unconfirmed", "qa-verify"))
                self.assertNotIn("Можно открыть CR", W.audit(c.state()))

    def test_open_decision_is_distinct_from_binding_or_approval(self):
        c = self.pilot.fixture(routes.ReviewRoutes)
        result = c.submit(c.enter_tests(), "changes", "open D1 initial team_decision | awaiting answer")
        saved = json.loads(Path(result["checkpoint"]).read_text())
        self.assertTrue(saved["runs_bound"])
        c.discussion("Ask in CR")
        now = W.audit(c.state(), portable=True)["current"]
        self.assertTrue(now["runs_bound"])
        self.assertEqual(now["cr"], "discussion")
        self.assertFalse(now["mutations_reviewed"] or now["review_evidence"] or now["full_acceptance"])

    def test_jest_threshold_does_not_substitute_for_an_agreed_target(self):
        c = self.series()
        path = c.task/"coverage-proof/combined/config.json"
        data = json.loads(path.read_text())
        data["globalConfig"]["coverageThreshold"] = {"global":{"lines":80}}
        path.write_text(json.dumps(data))
        state, key = self.draft(c)
        c.flow.deliver(state, key, W.timing(None), run_inputs=ARGS)
        facts = self.approve(c)["observations"]
        self.assertEqual(facts["coverage_state"], "measured")
        self.assertEqual(facts["coverage"]["combined"]["jest_thresholds"], ["lines"])
        self.assertIn("пороги Jest по lines", c.flow.audit(c.state()))

    def test_current_and_older_drafts_are_distinct_and_never_merged(self):
        c = self.series()
        state, old = self.draft(c, "partial\nprivate stale evidence")
        previous = Path(state["delivery"]["draft"])
        (c.root/"package-lock.json").write_text('{"lockfileVersion":3}')
        info = H.inspect(c.root, for_chat=True, task_status=True)
        self.assertNotEqual(info["delivery"]["key"], old)
        self.assertEqual(info["drafts"], {"current":None, "previous":[previous.name]})
        self.assertFalse(Path(info["delivery"]["draft"]).exists())
        self.assertNotIn("private stale", json.dumps(info))
        with self.assertRaisesRegex(ValueError, "Apply changed"):
            c.flow.deliver(state, old, W.timing(None))
        self.draft(c)
        info = H.inspect(c.root, for_chat=True)
        self.assertEqual(info["drafts"]["current"], Path(info["delivery"]["draft"]).name)
        audit = c.flow.audit(c.state(), portable=True)
        self.assertEqual(audit["current"]["previous_drafts"], 1)
        self.assertNotIn(previous.name, json.dumps(audit))
        self.assertIn("private stale", previous.read_text())

    def test_cr_with_eight_questions_needs_current_verify(self):
        reports = dict(plan=dict(result="ok"), begin=dict(result="started"), apply=dict(result="partial"),
                       tests=dict(result="ok", categories={}), verify=dict(result="discussion"))
        q = dict(open=list(range(8)))
        state = dict(current=list(reports), reports=reports, questions=q)
        route = H.route(reports, state["current"], q, "p")
        self.assertEqual(route["action"], "team-decision")
        self.assertIn("в самом CR", route["reason"])
        self.assertEqual(H.cr_decision(state, True, {}), "discussion")
        self.assertIn("design.md", H.cr_message("discussion", q["open"]))
        for key in ("pending", "issues", "incoming_answer"):
            with patch.dict(q, {key:True}):
                self.assertEqual(H.cr_decision(state, True, {}), "unconfirmed")
        for same, active in ((True, True), (False, False), (None, False)):
            self.assertEqual(H.cr_decision(state, same, {}, active), "unconfirmed")
        for key in ("test_fixes", "plan_fixes", "unclassified"):
            with patch.dict(reports["tests"]["categories"], {key:["T1"]}):
                self.assertEqual(H.cr_decision(state, True, {}), "unconfirmed")
        reports["verify"]["result"] = "blocked"
        self.assertEqual(H.cr_decision(state, True, {}), "blocked")
        self.assertEqual(H.route(reports, state["current"], q, "p")["action"], "inspect-verify")
        state["current"].remove("verify")
        self.assertEqual(H.cr_decision(state, True, {}), "unconfirmed")

    def test_previous_apply_and_review_are_timer_boundaries_even_without_resumed(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name).resolve()
            begin, prior, review = [folder / x for x in ("begin.md", "apply.md", "test.md")]
            begin.write_text("started\n"+W.CLOCK+'{"ended":2164}\nsnapshot: x\nbegin-proof: y\n')
            prior.write_text("partial\n"+W.CLOCK+'{"ended":3512}\n')
            review.write_text("ok\nfixture\n")
            scope = W.handoff.helper("test-review/scripts/review_scope.py")
            with patch.object(scope, "receipt", return_value={"ended":4240}):
                for start, duration in [(2164,None), (3512,None), (4239,None), (4240,862), (4300,802)]:
                    row = W.delivery_clock(dict(started=start, ended=5102, seconds=5102-start),
                                           dict(path=str(begin), digest="x"), dict(path=str(prior)),
                                           dict(path=str(review)))
                    self.assertTrue(row["resumed"])
                    self.assertEqual(row["seconds"], duration)
                    self.assertEqual(row.get("reused_start",False), duration is None)
                    self.assertEqual(row["ended"], 5102)

    def test_preview_warns_without_waiving_the_actual_location(self):
        c = self.pilot.fixture()
        view = runner.overview(runner.prepare(c.state(), c.spec, False))
        warning, = view["coordinate_warnings"]
        self.assertEqual((warning["task"], warning["first_expect"], warning["line"]), ("2", 1, 2))
        checker = runner.checker
        index = checker.assertion_index(b"""test('expect(a).toBe(1)', () => {
  // expect(ignored)
  expect(one)
    .toBe(1)
  expect(two).toBe(2)
})
it('second', () => { expect(three).toBe(3) })
""")
        self.assertIsNone(checker.coordinate_warning(index, "1","x",4,"toBe"))
        self.assertEqual(checker.coordinate_warning(index, "1","x",5,"toBe")["first_expect"], 3)
        self.assertIsNone(checker.coordinate_warning(index, "2","x",7,"toBe"))
        path = c.root/"add.test.js"
        msg = f"\nat Object.toBe ({path}:3:2)\nat Object.toBe ({path}:5:2)"
        self.assertEqual(checker.failure_site(msg, path, "toBe"), 3)
        self.assertIsNone(checker.failure_site("at foo (/else.js:5:4)"+msg, path, "toBe"))
        raw = b"test('ok',()=>{\nexpect(a).toBe(1)\nconst ok = /a/.test(value)\nexpect(b).toBe(2)\n})"
        self.assertEqual(checker.assertion_index(raw)[4, "toBe"], (2, 2))
        target = dict(name="read", ancestors=[], title="read", line=4, matcher="toBe")
        text = ("Error: expect(jest.fn()).toHaveBeenCalledTimes(expected)\n\n"
                f"Expected number of calls: 0\nReceived number of calls: 1\n    at read ({path}:3:2)")
        entry = dict(fullName="read", status="failed", title="read", ancestorTitles=[],
                     location=dict(line=1, column=1), failing=False, invocations=1,
                     failureMessages=[text], failureDetails=[dict(matcherResult={"pass":False})])
        report = dict(success=False, wasInterrupted=False, numFailedTests=1, numFailedTestSuites=1,
                      numPassedTests=0, numRuntimeErrorTestSuites=0, numTotalTestSuites=1, numTotalTests=1,
                      testResults=[dict(name=str(path), status="failed", assertionResults=[entry])])
        with self.assertRaisesRegex(ValueError, "План 4, первая строка падения 3"):
            checker.check_stage(report, path, [target], True)

    def test_summary_separates_missing_files_unknown_goals_and_limits(self):
        counters = {k:dict(total=1, covered=1) for k in ("lines","statements","functions","branches")}
        row = dict(extra=[], missing=[], thresholds=True, map_status="matched", jest=counters, product=counters)
        for patch_row, result in [({}, "compared"), ({"thresholds":False}, "measured"),
                                  ({"map_status":"unavailable"}, "incomplete"), ({"extra":["x"]}, "incomplete"),
                                  ({"missing":["x"]}, "incomplete"), ({"violations":["lines"]}, "limits-not-met")]:
            facts = delivery.compact(dict(coverage={"combined":dict(row, **patch_row)}))
            self.assertEqual(facts["coverage_state"], result)
        empty = {k:dict(total=0,covered=0) for k in counters}
        no_hits = delivery.compact(dict(coverage={"combined":dict(row, jest=empty, product=empty)}))
        self.assertEqual(no_hits["coverage_state"], "incomplete")
