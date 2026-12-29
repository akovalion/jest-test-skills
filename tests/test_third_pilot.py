"""Reproduce the third pilot locally. The control fixtures never run project code."""
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_mutation_proof as proofs
import test_coverage_gate as coverage
import test_workflow as workflow

H = proofs.runner.handoff
S = H.helper("qa-explore/scripts/summary.py")


class ThirdPilot(unittest.TestCase):
    def fixture(self, cls=proofs.ProofTests):
        c = cls()
        self.addCleanup(c.doCleanups)
        c.setUp()
        return c

    def start(self, *, policy=False):
        initial = proofs.ProofTests.start
        def start(case):
            if policy:
                # The actual plan checker requires a contract per target under qa-delivery.
                case.design.write_text(case.design.read_text() +
                    'qa-delivery: {"method":"unpacked package","include":["add.js"]}\n')
                prop = dict(source="add.js", property="add one", before="x+1", after="x-1",
                            observe="add", effect="returns two less than expected")
                case.tasks.write_text("## unit: add\n" + "".join(
                    f"- [ ] {i} «to» / «{i}» - `add.test.js` qa-target: " + json.dumps(prop) + "\n" for i in [1,2]))
            initial(case)
        with patch.object(proofs.ProofTests, "start", start):
            c = self.fixture()
        if policy:
            c.spec["groups"] = proofs.runner.template(c.state())["draft"]["groups"]
            for i, group in enumerate(c.spec["groups"],1):
                group["targets"][0].update(matcher="toBe",line=i)
        (c.root/"package-lock.json").write_text('{"lockfileVersion":3}')
        (c.root/"flow.test.js").write_text("test('integration',()=>expect(1).toBe(1))")
        run, _ = c.run_batch(c.spec["groups"], combine=True)
        shutil.copytree(c.root, c.task/"tmp"/"sample", ignore=shutil.ignore_patterns("node_modules"))
        c.body = ('partial\nFixture\nqa-package: {"kind":"copy","root":"tmp/sample"}\nqa-batch: ' +
                  run + "\n" + proofs.run_evidence(c.task))
        fail = patch.object(proofs.runner.io, "timed_process", side_effect=AssertionError("unexpected Jest"))
        fail.start()
        self.addCleanup(fail.stop)
        c.original = self.deliver(c, c.body)
        self.assertEqual(c.original["observations"]["package"]["status"], "copy-only")
        return c

    def deliver(self, c, body):
        state = c.state()
        draft = Path(state["delivery"]["draft"])
        draft.write_text(body)
        return c.flow.deliver(state, state["delivery"]["key"], c.flow.timing(int(time.time()), 0))

    def review(self, c):
        info, _ = c.review.prepare(c.root, None, expect="tests")
        axes = ["axis " + a + " | independently examined" for a in info["axes"]]
        self.assertEqual(info["draft_format"]["name"], Path(info["draft"]).name)
        self.assertEqual(info["draft_format"]["new_origins"], ["initial"])
        Path(info["draft"]).write_text("\n".join(["changes", "independent: yes",
            "open E-02 initial evidence | verify the fixture inputs"] + axes))
        return c.review.submit(c.root, None, False, info["key"], int(time.time()), "tests", wait=0)

    def verify(self, c):
        name = Path(c.state()["next"]["verify"]).name
        (c.task/("draft-" + name)).write_text("discussion\nUnresolved E-02. Fixture only.\n")
        return c.flow.publish(c.root, None, "verify", name, c.flow.timing(None))

    def assert_routes(self, c, expected):
        for state in (c.state(), H.inspect(c.root,for_chat=True), H.inspect(c.root,for_chat=True,task_status=True)):
            self.assertEqual(state["route"]["action"], expected)
        self.assertEqual(c.flow.audit(c.state(), portable=True)["current"]["route"], expected)
        self.assertEqual(c.review.prepare(c.root, None, expect="tests")[0]["route"]["action"], expected)

    def test_return_to_author_no_replay_no_lost_id(self):
        c = self.start()
        with patch.dict(os.environ, QWEN_CODE_SESSION_ID="new", QWEN_CODE_PROMPT_ID="new", GIGACODE_TOOL_CALL_ID="new"):
            self.assertTrue(c.review.prepare(c.root,None)[0]["evidence_ok"])
        with patch.dict(os.environ, NODE_ENV="temporary-fixture-input"):
            submitted = self.review(c)
            saved = Path(submitted["checkpoint"]).read_text()
            self.assertNotIn("temporary-fixture-input",saved)
            self.assertNotIn(str(c.root),saved)
            self.assertNotIn("E-02",saved)
            status = json.loads(saved)
            self.assertEqual((status["environment"],status["fresh"],status["time"]["wait"]),(["settings"],False,0))
            self.assert_routes(c, "collect-evidence")
            self.assertTrue(H.inspect(c.root,for_chat=True)["review_status"]["discussion_allowed"])
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            self.deliver(c, c.body)
        relocated = c.task/"copy.json"
        relocated.write_text(json.dumps(json.loads((c.task/"unit.json").read_text()),indent=2))
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            self.deliver(c, c.body.replace('"unit.json"', '"copy.json"'))
        self.assertEqual(len(list(c.task.glob("????-apply-*.md"))), 1)
        self.assert_routes(c, "review-tests")
        info = c.review.prepare(c.root,None)[0]
        self.assertEqual((info["mode"],info["pending"]),("full",["E-02"]))
        self.assertFalse(H.inspect(c.root,for_chat=True)["review_status"]["discussion_allowed"])
        with self.assertRaisesRegex(ValueError, "stale review"):
            self.verify(c)
        with patch.dict(os.environ, NODE_ENV="temporary-fixture-input"):
            self.assertTrue(self.verify(c)["created"])
            self.assertEqual(c.state()["reports"]["verify"]["result"], "discussion")

    def test_unavailable_runtime_does_not_conceal_multiple_losses(self):
        c = self.start()
        with patch.dict(os.environ, QA_PILOT_UNKNOWN="fixture-only"):
            self.review(c)
            self.assertEqual(c.review.prepare(c.root, None)[0]["mode"], "existing")
            (c.task/"progress.md").write_text("qa-resume: return here\n")
            self.assertEqual(c.review.prepare(c.root, None)[0]["mode"], "existing")
            for name in ("unit.json","int-list.json","coverage-proof/combined/run.json","tmp/sample/add.js"):
                (c.task/name).write_text("{}")
            next((c.task/"mutation-backup").glob("*/during.json")).rename(c.b.home/"saved.json")
            info = c.review.prepare(c.root, None)[0]
            self.assertEqual(info["diagnostic"]["environment"],["other"])
            self.assertEqual(info["diagnostic"]["integrity"],{"runs":"changed","lists":"changed",
                "coverage":"changed","mutations":"missing","package":"changed"})
            self.assertNotIn("ok",info["draft_format"]["verdicts"])
            self.assertFalse(H.recheck(c.state()))
            self.assert_routes(c,"collect-evidence")
            self.assertFalse(H.inspect(c.root,for_chat=True)["review_status"]["discussion_allowed"])
            with self.assertRaisesRegex(ValueError, "stale review"):
                self.verify(c)
            self.assertFalse(list(c.task.glob("????-verify-*.md")))

    def test_bound_reuse_and_new_package_with_unchanged_proofs(self):
        c = self.start(policy=True)
        self.assertTrue(c.original["observations"]["package"]["required"])
        command = [workflow.flow.__file__, "--package-check", "tmp/sample", "--copy"]
        with patch.object(sys, "argv", command), patch.object(Path, "cwd", return_value=c.root), \
                patch.object(sys, "stdout", new_callable=StringIO) as output:
            self.assertEqual(workflow.flow.main(), 0)
        report = json.loads(output.getvalue())
        self.assertEqual((report["delivery_limit"],report["lockfiles"]), ("partial", ["package-lock.json"]))
        self.assertTrue(report["reference"].startswith("qa-package: "))
        self.assertEqual(json.loads(report["reference"].partition(":")[2]),dict(kind="copy",root="tmp/sample"))
        self.review(c)
        with self.assertRaisesRegex(ValueError, "verified package"):
            self.deliver(c, c.body.replace("partial", "done", 1))
        state = H.inspect(c.root,for_chat=True)
        self.assertEqual(state["reuse"]["status"], "bound")
        self.assertEqual(state["reuse"]["checks"]["coverage"], "bound")
        with patch.dict(os.environ, TZ="fixture-only"):
            self.assertEqual(H.inspect(c.root,for_chat=True)["reuse"]["status"],"inspect")
        with self.assertRaisesRegex(ValueError,"No new evidence"):
            self.deliver(c,c.body)
        shutil.copytree(c.task/"tmp"/"sample", c.task/"tmp"/"unpacked")
        body = 'partial\nPackage is now available\n' + "\n".join(state["reuse"]["references"])
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            self.deliver(c,body.replace('"copy"', '"package"').replace("tmp/sample", "tmp/unpacked").split("qa-runs:")[0])
        result = self.deliver(c,body.replace('"copy"', '"package"').replace("tmp/sample","tmp/unpacked"))
        self.assertEqual(result["observations"]["package"]["status"], "verified")
        self.assertEqual(result["route"]["action"], "review-tests")
        self.assertEqual(c.review.prepare(c.root,None)[0]["pending"],["E-02"])

    def test_lockfile_after_review_changes_the_route_and_invalidates_old_draft(self):
        c = self.start()
        self.review(c)
        before = H.inspect(c.root,for_chat=True)
        (c.root/"package-lock.json").rename(c.b.home/"preserved.json")
        after = H.inspect(c.root,for_chat=True)
        self.assertEqual(after["plan_id"],before["plan_id"])
        self.assertEqual(after["current"],["plan","begin"])
        self.assertEqual(after["route"]["action"],"qa-apply")
        self.assertNotEqual(before["next"]["verify"],after["next"]["verify"])
        self.assertEqual(after["reuse"]["status"],"inspect")

    def test_preserve_earlier_status_and_avoid_following_links(self):
        c = self.fixture()
        path = c.task/"status"
        path.rename(c.task/"preserved-status")
        other = c.b.home/"other"
        other.mkdir()
        path.symlink_to(other, target_is_directory=True)
        result = self.deliver(c, "partial\nNo checks completed yet")
        self.assertIsNone(result["checkpoint"])
        self.assertIn("apply", c.state()["current"])
        self.assertEqual(list(other.iterdir()),[])

    def test_config_probe_before_coverage_and_partial_measurement(self):
        c = self.fixture(coverage.ManualListReuse)
        state, _ = c.deliver(capture=True)
        design = c.example.folder/"design.md"
        design.write_text(design.read_text().replace('{"lines":95}','{}'))
        config = c.task/"coverage-proof/combined/config.json"
        data = json.loads(config.read_bytes())
        def check(*args):
            return subprocess.run([sys.executable, "-IB",coverage.gate.__file__,*args],capture_output=True,
                                  cwd=c.root,timeout=10,text=True)
        data["globalConfig"]["onlyChanged"] = True
        config.write_text(json.dumps(data))
        self.assertIn("Partial coverage selector",check("--configs-only").stderr)
        data["globalConfig"]["onlyChanged"] = False
        config.write_text(json.dumps(data))
        combined = c.task / "combined-list.json"
        combined.write_text(json.dumps([str(c.suites[0])]))
        args = ["--configs-only", "--coverage-lists", *c.pair, combined]
        self.assertIn("Partial coverage selection",check(*args).stderr)
        combined.write_text(json.dumps(list(map(str,c.suites))))
        select = check(*args)
        self.assertEqual(select.returncode,0,select.stderr)
        self.assertEqual(json.loads(select.stdout)["coverage_mode"],"measure-only")
        measured = check("--measure-only")
        self.assertEqual(measured.returncode,0,measured.stderr)
        answer=json.loads(measured.stdout)
        self.assertEqual((answer["status"],answer["maximum"]),("measured","partial"))
        for key in ["receipt","delivery","show_ref"]:
            self.assertNotIn(key,answer)
        self.assertIn("Discussion only",check().stderr)

    def test_cli_summary_without_primary_run_never_returns_a_delivery(self):
        c = self.fixture(coverage.ManualListReuse)
        c.deliver(capture=True)
        (c.task/"coverage-proof/combined/run.json").rename(c.task/"saved-run.json")
        command = [sys.executable, "-IB", coverage.gate.__file__, "--coverage-dir", "coverage-proof"]
        result = subprocess.run(command, cwd=c.root, capture_output=True, timeout=15, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("run.json", result.stderr)
        self.assertNotIn("receipt", result.stdout)
        self.assertNotIn("delivery", result.stdout)

    def test_broken_seal_and_placeholder_cannot_approve_manual_review(self):
        c = self.fixture(coverage.ManualListReuse)
        c.collect("--individual")
        c.mutate()
        state,key = c.deliver(capture=True)
        delivered = c.flow.flow.deliver(state,key,c.flow.CLOCK)
        info = c.flow.review.prepare(c.root,None)[0]
        self.assertTrue(info["evidence_ok"])
        draft = Path(info["draft"])
        axes = ["axis " + name + " | independently examined" for name in info["axes"]]
        draft.write_text("\n".join(["ok", "independent: yes", "manual checked | 1.1,2.1 | <факт и источник>", *axes]))
        with self.assertRaisesRegex(ValueError,"placeholders"):
            c.flow.review.submit(c.root,None,False,info["key"],None,"tests")
        report = Path(delivered["report"])
        report.write_text(report.read_text().partition("qa-submission:")[0])
        for path in (c.task/"unit.json",c.task/"coverage-proof/combined/run.json"):
            data = json.loads(path.read_text())
            data["testResults"][-1]["assertionResults"][0]["numPassingAsserts"]=9000
            path.write_text(json.dumps(data))
        info = c.flow.review.prepare(c.root,None)[0]
        self.assertFalse(info["evidence_ok"])
        self.assertNotIn("ok",info["draft_format"]["verdicts"])
        self.assertEqual(info["diagnostic"]["integrity"],{"index":"unavailable"})

    def test_unbound_review_active_mutation_and_new_runtime_never_grant_a_verdict(self):
        c=self.start()
        report=Path(c.state()["next"]["tests"])
        report.write_text("limited\nNo receipt\n")
        self.assertFalse(H.inspect(c.root,for_chat=True)["review_status"]["discussion_allowed"])
        with self.assertRaisesRegex(ValueError, "stale review"):
            self.verify(c)
        report.rename(c.b.home/"test-legacy.md")
        log=c.task/"mutations.md"
        before=log.read_bytes()
        log.write_text(log.read_text()+"\nАКТИВНА | I-new | add.js\n")
        info=c.review.prepare(c.root,None)[0]
        self.assertEqual(info["route"]["action"],"recover-mutation")
        Path(info["draft"]).write_text("changes\nindependent: yes\n")
        with self.assertRaisesRegex(ValueError,"Unresolved mutation"):
            c.review.submit(c.root,None,False,info["key"],None,"tests")
        log.write_bytes(before)
        with patch.dict(os.environ, NODE_ENV="first-review"):
            self.review(c)
            original=H.inspect(c.root,for_chat=True)
            self.assertTrue(original["review_status"]["unchanged"])
        with patch.dict(os.environ, NODE_ENV="second-review"):
            self.assert_routes(c,"review-tests")
            with self.assertRaisesRegex(ValueError,"review-tests"):
                proofs.runner.check_route(c.root,None)
        self.assertEqual(len(list(c.task.glob("????-tests-*.md"))),1)

    def test_relocated_coverage_is_not_new_and_missing_journal_is_visible(self):
        c=self.start()
        self.review(c)
        first=c.task/"coverage-proof"
        other=c.task/"other"
        shutil.copytree(first,other)
        config=other/"combined/config.json"
        config.write_text(config.read_text().replace(str(first),str(other)))
        with self.assertRaisesRegex(ValueError,"No new evidence"):
            self.deliver(c,c.body.replace('"coverage-proof"','"other"'))
        log=c.task/"mutations.md"
        log.write_text("\n".join(line for line in log.read_text().splitlines() if not line.startswith("QM-ACCEPT")))
        with patch.dict(os.environ, TZ="changed"):
            info=c.review.prepare(c.root,None)[0]
            self.assertFalse(info["evidence_ok"])
            self.assertEqual(info["diagnostic"]["integrity"]["mutations"],"changed")

    def test_reviewer_does_not_replace_open_runtime_finding_without_resolution(self):
        c=self.start()
        with patch.dict(os.environ, NODE_ENV="first-only"):
            self.review(c)
            info=c.review.prepare(c.root,None,force=True)[0]
            facts=["changes","independent: yes","closed E-02 | checked the identical reports",
                   "open E-03 new-fact evidence | same technical reason"]
            facts.extend("axis "+a+" | independent fixture" for a in info["axes"])
            Path(info["draft"]).write_text("\n".join(facts))
            with self.assertRaisesRegex(ValueError,"repeat"):
                c.review.submit(c.root,None,True,info["key"],None,"tests")

    def test_known_thresholds_survive_unknown_neighbor(self):
        c=self.fixture(coverage.ManualListReuse)
        state,_=c.deliver(capture=True)
        source=c.task/"coverage-proof/combined"
        policy={}
        for level in ("unit","integration"):
            folder=source.parent/level
            shutil.copytree(source,folder)
            config=json.loads((folder/"config.json").read_text())
            config["globalConfig"]["coverageDirectory"]=str(folder)
            config["configs"][0]["testMatch"]=[level]
            (folder/"config.json").write_text(json.dumps(config))
            metric={k:dict(total=10,covered=1,pct=10) for k in coverage.gate.KEYS}
            (folder/"coverage-summary.json").write_text(json.dumps({"total":metric,str(c.source):metric}))
            run = json.loads((folder/"run.json").read_text())
            run["coverageMap"] = proofs.coverage_map(c.source, 10, 1)
            (folder/"run.json").write_text(json.dumps(run))
            policy[level]=dict(files=["price.js"],goals={"lines":95} if level=="unit" else {},baseline={})
        (c.example.folder/"design.md").write_text("coverage-policy: "+json.dumps(policy))
        inventory=H.pc.inventory(c.root)["files"]
        row,=coverage.gate.evaluate(state,inventory,0,measure_only=True)["rows"]
        self.assertEqual((row["scope"],row["metric"],row["issues"]),("unit","lines",["goal"]))
        (source.parent/"unit/run.json").rename(c.task/"saved-run.json")
        with self.assertRaisesRegex(ValueError, "Missing or unsafe coverage input: run.json"):
            coverage.gate.evaluate(state,inventory,0,measure_only=True)

    def test_intervals_space_and_resumed_timer(self):
        rows = [(0,110),(457,1299),(5791,6177),(7339,8155),(8155,9861),(11465,11486),
                (12924,12929),(12929,13931),(12929,15956)]
        result=S.timeline([S.event("apply",i,dict(started=a,ended=b,seconds=b-a)) for i,(a,b) in enumerate(rows)])
        self.assertEqual((result["span"], result["covered"], result["unassigned"], result["waiting_unknown"]),
                         (15956,6913,9043,9))
        c = self.start()
        path=c.task/"clean-install-01"/"node_modules"
        path.mkdir(parents=True)
        (path/"temporary").write_bytes(b"abc")
        self.assertEqual(S.storage(c.task)["section_bytes"]["installs"], 3)
        prior = c.state()["reports"]["apply"]
        clock=workflow.flow.delivery_clock(dict(started=1,ended=int(time.time()),resumed=True),None,prior)
        self.assertIsNone(clock["work"])
        self.assertIsNone(clock["seconds"])
        self.assertTrue(clock["reused_start"])
