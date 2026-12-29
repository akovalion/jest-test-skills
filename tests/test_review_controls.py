"""Independent review regressions. Temporary local modules, no client, network or installation."""
import argparse
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import test_plan_lint as plans
import test_review_routes as routes
import test_mutation_proof as proofs
import test_coverage_gate as coverage
import test_workflow as workflow

flow = workflow.flow
review = workflow.review
handoff = flow.handoff
runner = proofs.runner
summary = handoff.helper("qa-explore/scripts/summary.py")
layout = handoff.helper("qa-explore/scripts/layout.py")


class ReviewControls(unittest.TestCase):
    def fixture(self, cls):
        c = cls()
        self.addCleanup(c.doCleanups)
        c.setUp()
        return c

    def test_partial_and_ready_reports_are_separate(self):
        c = self.fixture(workflow.Delivery)
        c.discussion(partial=True)
        data = flow.audit(c.state(), portable=True)["current"]
        self.assertEqual(data["verdict"], "discussion")
        self.assertFalse(data["review_evidence"])
        self.assertEqual(data["reviewed_individual"], 1)
        self.assertFalse(data["suites"])
        (c.task / "answers.md").write_text("Incoming answer")
        now = flow.audit(c.state(), portable=True)["current"]
        self.assertTrue(now["pending"])
        self.assertIsNone(now["verdict"])
        self.assertEqual(now["route"], "qa-update")

    def test_real_findings_prevent_discussion_but_evidence_can_be_discussed(self):
        for kind in ("plan_fixes", "test_fixes", "evidence"):
            with self.subTest(kind=kind):
                c = self.fixture(routes.ReviewRoutes)
                c.submit(c.enter_tests(), "changes", f"open F1 initial {kind} | needs action")
                name = Path(c.state()["next"]["verify"]).name
                (c.task/("draft-" + name)).write_text("discussion\nQuestion for the owner")
                args = c.root, None, "verify", name, workflow.CLOCK
                if kind == "evidence":
                    self.assertTrue(flow.publish(*args)["created"])
                    self.assertEqual(flow.audit(c.state(), portable=True)["current"]["route"], "collect-evidence")
                else:
                    with self.assertRaisesRegex(ValueError, "fixes"):
                        flow.publish(*args)
                    self.assertFalse((c.task/name).exists())
                    c.record("verify", "discussion\nLegacy incomplete discussion")
                    self.assertNotIn("verify", c.state()["current"])

    def test_active_plan_findings_and_no_phantom_current_review(self):
        c = self.fixture(routes.ReviewRoutes)
        c.submit(c.preview(), "changes", "open P1 initial plan_fixes | price misunderstood")
        current = flow.audit(c.state(), portable=True)["current"]
        self.assertEqual((current["plan"],current["open_findings"]["plan_fixes"]), ("changes",1))
        c = self.fixture(routes.ReviewRoutes)
        c.submit(c.enter_tests(), "ok", "manual checked | 1.1 | Fixture return value confirmed")
        def status():
            return handoff.inspect(c.root, for_chat=True, task_status=True)
        def marked():
            return status()["progress"]["tasks"]["1.1"]["reviewed_state"]
        self.assertTrue(marked())
        unit = c.task/"unit.json"
        original = unit.read_bytes()
        unit.write_text('{"success":false}')
        self.assertIsNone(marked())
        self.assertFalse(flow.audit(c.state(), portable=True)["current"]["review_evidence"])
        unit.write_bytes(original)
        self.assertTrue(marked())
        log = c.task/"mutations.md"
        before = log.read_bytes()
        log.write_text(log.read_text()+"\nАКТИВНА | I-new | price.js\n")
        self.assertEqual(status()["route"]["action"], "recover-mutation")
        self.assertTrue(flow.audit(c.state(), portable=True)["current"]["active_mutation"])
        self.assertIsNone(marked())
        log.write_bytes(before)
        Path(c.state()["reports"]["apply"]["path"]).rename(c.task/"saved-apply.md")
        self.assertNotIn("tests", status()["current"])
        self.assertEqual(status()["route"]["action"], "check-apply")
        self.assertIsNone(marked())

    def test_explicit_and_unbound_manual_environment_rechecked(self):
        for bound in (False, True):
            with self.subTest(bound=bound):
                c = self.fixture(coverage.ManualListReuse)
                if bound:
                    self.assertEqual(c.collect("--individual")["reuse"], "bound")
                c.mutate()
                if not bound:
                    for p in c.pair:
                        p.write_bytes(p.read_bytes())
                c.deliver()
                info = review.prepare(c.root, None)[0]
                self.assertEqual((info["mode"], info["suite_counts"]), ("existing", {"integration":1,"unit":1}))
                with mock.patch.dict(os.environ, QA_TEST_MODE="different"):
                    self.assertNotIn("verify",c.example.state()["current"])
                    info = review.prepare(c.root, None)[0]
                    self.assertFalse(info["evidence_ok"])
                    self.assertEqual(info["diagnostic"]["components"], ["process"])
                original = c.dependency.read_bytes()
                c.dependency.write_bytes(original+b" ")
                self.assertNotIn("verify",c.example.state()["current"])
                self.assertEqual(review.prepare(c.root,None)[0]["diagnostic"]["components"], ["dependencies"])
                c.dependency.write_bytes(original)
                self.assertIn("verify",c.example.state()["current"])

    def test_changed_observation_after_delivery_prevents_review(self):
        c = self.fixture(coverage.ManualListReuse)
        c.collect("--individual")
        c.mutate()
        state,key = c.deliver(capture=True)
        flow.deliver(state,key,workflow.CLOCK)
        for file in ("unit.json","coverage-proof/combined/run.json"):
            path = c.task/file
            data = json.loads(path.read_bytes())
            data["testResults"][-1]["assertionResults"][0]["numPassingAsserts"] = 9000
            path.write_text(json.dumps(data))
        info = review.prepare(c.root,None)[0]
        self.assertFalse(info["evidence_ok"])
        self.assertEqual(info["diagnostic"]["failed"],"binding")
        self.assertIn("since Apply", info["evidence_error"])

    def test_bad_evidence_before_delivery_cannot_be_done(self):
        c = self.fixture(coverage.ManualListReuse)
        c.collect("--individual")
        c.mutate()
        state,key = c.deliver(capture=True)
        for mode,reason in (("rename","fullName"), ("stale","startTime"),
                            ("mixed","Coverage map and summary disagree"), ("low","Coverage goals")):
            with self.subTest(mode=mode):
                saved = {}
                for file in ("unit.json","coverage-proof/combined/run.json","coverage-proof/combined/coverage-summary.json"):
                    path = c.task/file
                    saved[path] = path.read_bytes()
                    data = json.loads(saved[path])
                    if file.endswith("summary.json"):
                        if mode in ("low","mixed"):
                            for fields in data.values():
                                fields["lines"].update(covered=0,pct=0)
                                fields["statements"].update(covered=0,pct=0)
                    elif mode=="low" and file.endswith("run.json"):
                        data["coverageMap"][str(c.source)]["s"]["0"] = 0
                    elif mode=="stale":
                        data["startTime"] = 1
                    elif mode=="rename":
                        data["testResults"][-1]["assertionResults"][0].update(title="Other",fullName="cost Price Other")
                    path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, reason):
                    flow.deliver(state,key,workflow.CLOCK)
                for path,raw in saved.items():
                    path.write_bytes(raw)
                self.assertNotIn("apply", c.example.state()["current"])

    def test_individual_phase_duplicate_and_future_report(self):
        c = self.fixture(coverage.ManualListReuse)
        c.mutate()
        state,key = c.deliver(capture=True)
        first = next((c.task/"mutation-individual").iterdir())
        for phase in ("during","after","endTime","overlap"):
            path = first/(("during" if phase in ("endTime","overlap") else phase)+".json")
            original = path.read_bytes()
            if phase=="during":
                path.write_bytes(b'{"success":true,'+original[1:])
            else:
                data = json.loads(original)
                if phase == "endTime":
                    data["testResults"][0]["endTime"] = data["startTime"] + 86400000
                elif phase == "overlap":
                    data["testResults"][0]["endTime"] = json.loads((first/"after.json").read_bytes())["startTime"] + 1
                else:
                    data["startTime"] += 86400000
                path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "Duplicate JSON|after its saved report|endTime|Overlapping"):
                flow.deliver(state,key,workflow.CLOCK)
            path.write_bytes(original)

    def test_reject_temporary_changes_between_mutation_phases(self):
        for name,phase_number in (("unit.cjs", 1),("node_modules/jest/bin/jest.js", 2)):
            with self.subTest(name=name):
                c = self.fixture(proofs.ProofTests)
                state = c.state()
                config = dict(c.spec,combine=True)
                batch = runner.prepare(state, config, False)
                observed = []
                process = c.b.phase_process(batch["jobs"][0], observed)
                change = c.root/name
                original = change.read_bytes()
                def run(*a, **kw):
                    result = process(*a, **kw)
                    if len(observed)==phase_number:
                        change.write_bytes(original+b" ")
                    elif len(observed)>phase_number:
                        change.write_bytes(original)
                    return result
                args = argparse.Namespace(execute=batch["preview"], fresh=False, timeout=1, progress=False)
                with mock.patch.object(runner.io,"timed_process",side_effect=run):
                    with self.assertRaisesRegex(ValueError, "between phases"):
                        runner.execute(state,config,batch,args)
                self.assertEqual(len(observed),phase_number)
                self.assertFalse(list(c.task.glob("mutation-runs/*/result.json")))
                self.assertFalse(runner.unfinished(c.task))
                self.assertEqual((c.root/"add.js").read_text(),"module.exports = x => x+1")

    def test_bom_and_legacy_auxiliary_only(self):
        c = self.fixture(plans.CoveragePolicy)
        delta = c.design.parent/"specs/shop/price/spec.md"
        plans.put(delta,"\ufeff"+plans.ADDED+plans.requirement("Discount","bonus")+
                  "## MODIFIED Requirements\n"+plans.requirement("Price","one"))
        self.assertIn("bonus"," ".join(plans.lint.check(c.root,"price")["issues"]))
        draft = plans.lint.skeleton(c.root,"price","shop/price","unit","test/x.test.js",1)
        self.assertEqual(draft.count("[QA-DRAFT]"),2)
        tasks = c.design.parent/"tasks.md"
        tasks.write_text(tasks.read_text()+"## 2. Setup\n- [ ] 2.1 Delete obsolete test OLD-001\n")
        c.design.write_text(c.design.read_text()+"OLD-001 -> 2.1\n")
        self.assertIn("служебной"," ".join(plans.lint.check(c.root,"price")["issues"]))

    def test_jest_pattern_and_import_literals(self):
        c = self.fixture(proofs.ProofTests)
        c.tasks.write_text(c.tasks.read_text().replace("«1»","«Double»").replace("«2»","«double»"))
        with self.assertRaisesRegex(ValueError,"Ambiguous Jest name"):
            runner.individual_plan(c.state(),"1","add.js")
        text = """
        // require('../old.json')
        /* import '../bad.json' */
        const note = "require('../sample.js')"
        jest.mock('./api.js')
        const pkg = require.resolve('../../package.json')
        import foo from '../foo.js'
        """
        self.assertEqual(list(layout.references(text)),["./api.js","../../package.json","../foo.js"])

    def test_e1_cannot_pin_discussion_after_reports_change(self):
        c = self.fixture(workflow.Delivery)
        c.discussion()
        previous = flow.audit(c.state(), portable=True)["current"]
        self.assertEqual((previous["verdict"],previous["route"]), ("discussion","collect-evidence"))
        report = c.task/"unit.json"
        report.write_text('{"success":false}')
        stale = flow.audit(c.state(), portable=True)["current"]
        self.assertEqual((stale["verdict"],stale["route"],stale["failed"]), (None,"review-tests","runs"))
        self.assertIn("Следующий шаг - review-tests", flow.audit(c.state()))
        name, _ = c.stage("verify", "discussion\nWaiting for data.")
        with self.assertRaisesRegex(ValueError, "stale review"):
            flow.publish(c.root, None, "verify", name, workflow.CLOCK)

    def test_old_path_after_acceptance_and_reverse_move(self):
        c = self.fixture(plans.CoveragePolicy)
        folder=c.design.parent
        old, new = "legacy/a.test.js", "test/unit/a.test.js"
        spec = dict(root="test",moves={old:new},accept_after="2.2")
        plans.put(c.design, plans.DESIGN+"test-layout: "+json.dumps(spec))
        plans.put(c.root/old, "test('valid',()=>expect(1).toBe(1))")
        header = plans.HEADER + plans.task("1.1","one",file=new)+"## 2. Setup\n"
        quote=chr(96)
        old,new = quote+old+quote,quote+new+quote
        for source,dest,tail in ((old,new,""),(new,old,""),(old,new,"- [ ] 2.3 Run "+old+"\n")):
            plans.put(folder/"tasks.md",header+"- [ ] 2.1 Move "+source+" to "+dest+"\n- [ ] 2.2 Accept\n"+tail)
            result=plans.lint.check(c.root,"price")
            self.assertEqual(result["status"],"ok" if source==old and not tail else "changes",result)

    def test_incomplete_overlapping_and_duplicate_clocks(self):
        def event(s,a,b,result=None):
            return summary.event(s,1,dict(started=a,ended=b,seconds=b-a if a else None),result)
        initial=event("propose",1,5)
        self.assertIsNone(initial["resumed"])
        late=event("verify",10,100,"discussion")
        early=event("verify",50,60,"final")
        missing=event("verify",None,30,"discussion")
        t=summary.timeline([initial,late,early])
        self.assertEqual(t["first_verdict"],59)
        t=summary.timeline([initial,missing,early])
        self.assertEqual((t["first_verdict"],t["missing"]),(29,1))
        c = self.fixture(workflow.Delivery)
        for label in ("a","b"):
            plans.put(c.task/"stage-times"/(label+".json"), json.dumps(dict(
                stage="propose",started=140,ended=240,seconds=100,wait=10,explore_started=100,explore_ended=130)))
            plans.put(c.task/"suite-runs"/label/"timing.json",json.dumps(dict(level="unit",seconds=3,config_launches=2)))
            plans.put(c.task/"suite-runs"/label/"unit.json",'{"startTime":130}')
        out = flow.audit(c.state(),portable=True)
        self.assertEqual(out["suite_launches"],1)
        self.assertEqual(out["configuration_calls"],2)
        self.assertEqual(len(out["time"]["stages"]),2)
        self.assertEqual(out["unreadable"],2)
