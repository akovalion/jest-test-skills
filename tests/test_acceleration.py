"""Control cases for the module workflow. All modules live in temporary, non-Git directories."""
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import test_plan_lint as plans
import test_mutation_proof as proofs
import test_review_routes as routes
import test_workflow as workflow
import test_coverage_gate as coverage

lint = plans.lint
runner = lint.runner
layout = lint.handoff.helper("qa-explore/scripts/layout.py")
summary = lint.handoff.helper("qa-explore/scripts/summary.py")


class Acceleration(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_scaffold_roundtrip_small_medium_large_and_resume(self):
        c = self.fixture(plans.CoveragePolicy)
        folder = c.design.parent
        target = "test/unit/price.test.js"
        tasks = folder / "tasks.md"
        for n in (4, 40, 128):
            titles = ["case " + str(i) for i in range(n)]
            plans.put(folder / "specs/shop/price/spec.md", plans.ADDED + plans.requirement("Price", *titles))
            before = tasks.read_bytes()
            draft = lint.skeleton(c.root, "price", "shop/price", "unit", target, 1)
            self.assertEqual(tasks.read_bytes(), before)
            self.assertEqual(draft.count("[ ]"), n)
            plans.put(tasks, draft)
            self.assertEqual(lint.check(c.root, "price")["status"], "changes")
            plans.put(tasks, draft.replace("[QA-DRAFT]", "expect total 1, change to 2"))
            report = lint.check(c.root, "price")
            self.assertEqual(report["status"], "ok", report)
            plans.put(tasks, tasks.read_text().replace("[ ]", "[x]", n//2))
            saved = tasks.read_bytes()
            state = lint.handoff.inspect(c.root, for_chat=True, task_status=True)
            progress = state["progress"]
            self.assertEqual(progress["groups"][0]["next"], "1." + str(n//2+1))
            self.assertEqual(progress["marked"], n//2)
            self.assertEqual(len(progress["tasks"]), n)
            self.assertIsNone(progress["tasks"]["1.1"]["reviewed_state"])
            self.assertEqual(tasks.read_bytes(), saved)
        with self.assertRaises(ValueError):
            lint.skeleton(c.root, "price", "shop/price", "unit", "../x.test.js", 1)
        with self.assertRaises(ValueError):
            lint.skeleton(c.root, "price", "shop/price", "unit", target, 1, ["nonexistent"])

    def test_move_all_three_defects_then_retired_folder_and_manifest(self):
        c = self.fixture(plans.CoveragePolicy)
        root, folder = c.root, c.design.parent
        old, new = "src/price.test.ts", "test/unit/price.test.ts"
        config = "test/jest.unit.config.cjs"
        spec = dict(root="test", configs=[config], moves={old:new}, retire=["src"], accept_after="2.1")
        def save():
            plans.put(c.design, plans.DESIGN + "test-layout: " + json.dumps(spec) + "\n")
        save()
        plans.put(root / old, "const pkg = require('../package.json')")
        plans.put(root / "package.json", "{}")
        tasks = folder / "tasks.md"
        body = tasks.read_text() + "## 2. Setup\n- [ ] 2.1 Accept\n- [ ] 2.2 Move " + chr(96)+old+chr(96)+" to "+chr(96)+new+chr(96)+"\n"
        plans.put(tasks, body)
        errors = " ".join(lint.check(root, "price")["issues"])
        for bug in ("package.json", "before joint acceptance", "old path in an open scenario"):
            self.assertIn(bug, errors)
        spec.update(adjust=[old], accept_after="2.3")
        save()
        plans.put(tasks, body.replace(old, new, 1).replace("Accept", "Setup") + "- [ ] 2.3 Accept\n")
        report = lint.check(root, "price")
        self.assertEqual(report["status"], "ok", report)
        self.assertIn(old, report["layout"]["path_repairs"])
        plans.put(root / config, "module.exports = {rootDir:'..'}")
        (root / new).parent.mkdir()
        (root / old).rename(root / new)
        def final():
            problems = []
            layout.check(root, folder, c.design.read_text(), runner, problems, [], applied=True)
            return " ".join(problems)
        self.assertIn("Missing package manifest", final())
        plans.put(root / new, "import data from '../../package.json'")
        self.assertIn("(empty)", final())
        hidden = root / "src/.keep"
        plans.put(hidden, "retained")
        self.assertIn("(not empty)", final())
        self.assertEqual(hidden.read_text(), "retained")
        (root / "src").rename(root.parent / "saved")
        self.assertEqual(final(), "")
        (root / "src").symlink_to(root.parent / "saved", target_is_directory=True)
        with self.assertRaises(ValueError):
            final()

    def test_layout_invalid_inputs_and_no_universal_directory(self):
        c = self.fixture(plans.CoveragePolicy)
        for obj in ({"root":"../x"}, {"root":"src","configs":["jest.config.js"]},
                    {"root":"src","retire":["src"]}, {"root":"src","configs":[False]},
                    {"root":"src","moves":{"a":"b","b":"a"}}, {"root":"src","adjust":["src/x.js"]}):
            plans.put(c.design, plans.DESIGN + "test-layout: " + json.dumps(obj))
            self.assertEqual(lint.check(c.root, "price")["status"], "changes", obj)
        plans.put(c.design, plans.DESIGN + 'test-layout: {"root":"src"}')
        self.assertEqual(lint.check(c.root, "price")["status"], "ok")

    def test_review_physical_files_full_reasons_and_existing(self):
        c = self.fixture(routes.ReviewRoutes)
        c.submit(c.preview(), "ok")
        self.assertEqual(c.preview()["mode"], "existing")
        paths = (c.tasks, c.change/"proposal.md", c.change/"design.md")
        for p in paths:
            p.write_text(p.read_text() + "\n")
        report = c.preview(force=True)
        files = sorted(p.relative_to(c.root).as_posix() for p in paths)
        self.assertEqual(report["changed_files"], files)
        self.assertEqual(report["files_since_full"], files)
        self.assertGreaterEqual(len(report["reasons"]), 2)
        self.assertEqual(report["mode"], "full")

    def test_large_match_exact_paths_duplicates_and_separators(self):
        root = Path("/example")
        keys = [("cost", "A в B", f"case - {i}") for i in range(160)]
        tests = [dict(ancestors=list(key[:2]), title=key[2], run=1, file=str(root/"test/cost.test.js"))
                 for key in keys]
        rows = [(1, c, f"«{r}» / «{s}» - " + chr(96)+"test/cost.test.js"+chr(96)) for c, r, s in keys]
        def match():
            lint.evidence._match(rows, set(keys), set(), tests, root)
        match()
        tests[-1]["file"] = str(root/"other/test/cost.test.js")
        with self.assertRaisesRegex(ValueError, "exact suite"):
            match()
        tests[-1]["file"] = tests[0]["file"]
        tests[-1]["run"] = 0
        with self.assertRaisesRegex(ValueError, "уровень"):
            match()
        tests[-1]["run"] = 1
        rows.append(rows[0])
        with self.assertRaises(ValueError):
            match()

    def test_individual_plan_does_not_write_or_claim(self):
        c = self.fixture(proofs.ProofTests)
        state = c.state()
        before = set(c.task.rglob("*"))
        data = proofs.runner.individual_plan(state, "1", "add.js")
        self.assertEqual(data["pattern"], "^add to 1$")
        self.assertIn(state["files_id"], data["opened"])
        self.assertEqual(set(data["reports"]), {"before", "during", "after"})
        self.assertEqual(before, set(c.task.rglob("*")))
        self.assertNotIn("codes", data)
        for label, src in (("9","add.js"), ("1","add.test.js"), ("1","../add.js")):
            with self.assertRaises((ValueError, OSError)):
                proofs.runner.individual_plan(state, label, src)

    def test_runtime_components_old_receipts_and_no_new_jest(self):
        c = self.fixture(proofs.ProofTests)
        rid, _ = c.run_batch(c.spec["groups"], combine=True)
        state = c.state()
        Path(state["delivery"]["draft"]).write_text("done\nChecks\nqa-batch: " + rid + "\n" +
                                                    proofs.run_evidence(c.task))
        c.flow.deliver(state, state["delivery"]["key"], c.flow.timing(None))
        result = c.task/"mutation-runs"/rid/"result.json"
        original = result.read_bytes()
        parts = json.loads(original)["runtime_parts"]
        self.assertEqual(set(parts), {"launcher", "node", "helpers", "dependencies"})
        mismatch = proofs.runner.io.RuntimeMismatch
        self.assertEqual(mismatch(None, parts).components, ["unknown"])
        for key in parts:
            self.assertEqual(mismatch(parts, {**parts, key:"changed"}).components, [key])
        with mock.patch.object(proofs.runner.io, "timed_process", side_effect=AssertionError("unexpected Jest")):
            good, _ = c.review.prepare(c.root, None)
            self.assertTrue(good["evidence_ok"], good)
            with mock.patch.dict(os.environ, {"CONTROL_VARIABLE":"sentinel_private_marker"}):
                info, data = c.review.prepare(c.root, None)
                self.assertEqual(info, c.review.prepare(c.root, None)[0])
                self.assertFalse(info["evidence_ok"])
                self.assertEqual(info["diagnostic"]["components"], ["process"])
                self.assertIn("runs", info["diagnostic"]["pending"])
                self.assertIsNone(data["runs"])
                self.assertIsNone(data["mutations"])
                self.assertNotIn("sentinel_private_marker", json.dumps(data))
                draft = Path(info["draft"])
                axes = "\n".join("axis " + a + " | independent check" for a in info["axes"])
                draft.write_text("ok\nindependent: yes\n" + axes)
                with self.assertRaisesRegex(ValueError, "Unverified"):
                    c.review.submit(c.root, None, False, info["key"], None, "tests")
                draft.write_text("limited\nindependent: yes\nopen E1 initial evidence | verify environment\n" + axes)
                c.review.submit(c.root, None, False, info["key"], None, "tests")
                self.assertEqual(c.review.prepare(c.root, None)[0]["mode"], "existing")
                summary_data = c.flow.audit(c.state(), portable=True)
                self.assertEqual(summary_data["current"]["failed"], "runtime")
                self.assertEqual(summary_data["current"]["components"], ["process"])
                self.assertNotIn("sentinel_private_marker", json.dumps(summary_data))
            recovered, _ = c.review.prepare(c.root, None)
            self.assertTrue(recovered["evidence_ok"])
            self.assertEqual(recovered["mode"], "full")
            self.assertEqual(recovered["pending"], ["E1"])
            now = c.flow.audit(c.state(), portable=True)["current"]
            self.assertEqual((now["route"], now["failed"], now["open_findings"]["evidence"]),
                             ("review-tests", None, 1))
        self.assertEqual(result.read_bytes(), original)

    def test_clock_union_missing_anchor_and_phase_budget(self):
        def event(stage, start, end, result=None):
            return summary.event(stage, 1, dict(started=start, ended=end, seconds=end-start), result)
        rows = [event("verify", 50, 60, "discussion"), event("apply", 20, 40), event("begin", 20, 25),
                event("propose", 12, 21), summary.event("explore", None, dict(started=10))]
        time = summary.timeline(rows)
        self.assertEqual((time["span"], time["covered"], time["unassigned"]), (50, 38, 12))
        self.assertEqual((time["repeated_starts"], time["overlaps"], time["missing"]), (1, 2, 1))
        self.assertEqual(time["first_verdict"], 50)
        self.assertEqual(time["start_stage"], "explore")
        self.assertEqual(summary.phases({"setup":2,"jest":3}, 7, 2)["jest"], 3)
        for x in ({"secret":3}, {"jest":True}, {"setup":float("nan")}, {"writing":6}):
            with self.assertRaises(ValueError):
                summary.phases(x, 7, 2)

    def test_portable_summary_local_and_ignores_arbitrary_text(self):
        c = self.fixture(workflow.Delivery)
        plans.put(c.task/"stage-times"/"note.json", json.dumps(dict(
            stage="propose", started=10, ended=30, seconds=20, private="sentinel_private_marker",
            mode="sentinel_private_marker", phases={"sentinel_private_marker":2})))
        (c.task/"link").symlink_to(c.root, target_is_directory=True)
        files = set(c.task.rglob("*"))
        out = workflow.flow.audit(c.state(), portable=True)
        self.assertEqual(out["storage"]["skipped"], 1)
        self.assertEqual(set(c.task.rglob("*")), files)
        for token in ("sentinel_private_marker", str(c.root), "price", "cost", ".js", str(c.task)):
            self.assertNotIn(token, json.dumps(out))
        self.assertEqual(out["time"]["covered"], 20)

    def test_coverage_zero_numerator_and_no_observations(self):
        c = self.fixture(coverage.Coverage)
        c.fields["lines"].update(covered=0, pct=0)
        c.fields["branches"].update(total=0, covered=0, pct=100)
        c.save()
        details = {}
        result = coverage.gate.evaluate(c.state, c.inv, 0, details=details)
        self.assertEqual(result["status"], "limited")
        self.assertEqual(result, coverage.gate.evaluate(c.state, c.inv, 0))
        file = details["combined"]["files"]["source.js"]
        self.assertEqual((file["lines"], file["branches"]), ([0, 10], [0, 0]))
        self.assertIsNone(next(r["actual"] for r in result["rows"] if r["metric"] == "branches"))
