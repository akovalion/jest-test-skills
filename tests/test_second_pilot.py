"""Control cases from the second pilot. All data are synthetic, local and disposable."""
import argparse
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import test_plan_lint as plans
import test_mutation_proof as proofs
import test_coverage_gate as coverage
import test_workflow as workflow
import test_review_routes as routes

lint = plans.lint
runner, gate = lint.runner, lint.gate
delivery = lint.handoff.helper("qa-explore/scripts/delivery.py")
summary = lint.handoff.helper("qa-explore/scripts/summary.py")
control = dict(source="price.js",property="factor",effect="returns triple",observe="return",before="x*2",after="x*3")
policy = 'qa-delivery: {"method":"local package", "include":["src/price.test.ts"]}\n'


class Pilot(unittest.TestCase):
    def setUp(self):
        self.c = plans.CoveragePolicy()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.root, self.task = self.c.root, self.c.task
        self.folder = self.c.design.parent
        self.tasks = self.folder/"tasks.md"
        self.c.design.write_text(self.c.original+policy)
        self.source = self.root/"price.js"

    def plan(self, labels, meta):
        plans.put(self.folder/"specs/shop/price/spec.md",plans.ADDED+plans.requirement("Price",*labels))
        self.tasks.write_text(plans.HEADER+"".join(
            plans.task("1."+str(i),name).rstrip()+" qa-target: "+json.dumps(rule)+"\n"
            for i,(name,rule) in enumerate(zip(labels,meta),1)))

    def test_scales_and_four_rows(self):
        for count in (4,27,128):
            titles = ["case "+str(i) for i in range(count)]
            rules = [control.copy() for t in titles]
            if count == 27:
                rules[0]["variants"] = ["answer "+str(i) for i in range(4)]
            self.plan(titles,rules)
            report = lint.check(self.root,"price")
            self.assertEqual(report["status"],"ok",report)
            draft = runner.template(self.c.state())
            self.assertEqual(len(draft["draft"]["groups"]),30 if count==27 else count)
            self.assertEqual(report["targets"]["cases"],len(draft["draft"]["groups"]))
            self.assertIsNone(draft["draft"]["groups"][0]["targets"][0]["matcher"])
            self.assertNotIn("[x]",self.tasks.read_text())

    def test_new_property_reopens_only_its_checked_task(self):
        self.plan(["first","second"],[control,control])
        before = runner.pc.inventory(self.root)
        self.plan(["first","second"],[control,dict(control,property="another property")])
        self.tasks.write_text(self.tasks.read_text().replace("[ ]","[x]"))
        after = runner.pc.inventory(self.root)
        self.assertEqual(runner.pc.changed_contracts(before,after,runner.pc.scope("price")),["1.2"])

    def test_scaffold_two_destinations_one_pass(self):
        plans.put(self.folder/"specs/shop/price/spec.md",plans.ADDED+plans.requirement("Price","one")+
                  plans.requirement("Tax","vat"))
        first = dict(section=1,capability="shop/price",level="unit",file="test/price.test.js",
                     requirements=["Price"],legacy=[["Price","one","OLD-001"]])
        second = dict(section=1,capability="shop/price",level="unit",file="test/tax.test.js",
                      requirements=["Tax"])
        text = lint.scaffold(self.root,"price",[first,second])
        self.assertEqual(text.count("## "),1)
        self.assertIn("OLD-001",text)
        self.assertIn("test/tax.test.js",text)
        with self.assertRaises(ValueError):
            lint.scaffold(self.root,"price",[first])
        with self.assertRaises(ValueError):
            lint.scaffold(self.root,"price",[first,dict(second,requirements=["Price"])])

    def test_inventory_catches_all_seven_and_excess(self):
        names = [f"create-{n}-{'a' if n<20 else 'b'}.js" for n in range(27)]
        for file in names+["seed.js"]:
            plans.put(self.root/"mig"/file,"exports.up=1")
        coverage = {"unit":{"files":["mig/"+x for x in names]}}
        for pattern,count in [("*-a.js",7),("create-*.js",0),("*.js",1)]:
            config = dict(directory="mig",pattern=pattern,exclude=["seed.js"],scopes=["unit"])
            issues = []
            row, = lint.source_groups(self.root,"qa-files: "+json.dumps(config),coverage,issues)
            self.assertEqual(len(row["missing"])+len(row["extra"]),count)
            self.assertEqual(bool(issues),bool(count))

    def test_bad_target_and_observation_are_visible_before_execution(self):
        self.plan(["first","second"],[dict(control,before="absent"),dict(control,source="package.json")])
        report = lint.check(self.root,"price")
        self.assertEqual(report["status"],"changes")
        self.assertTrue(any("1.1" in e for e in report["issues"]))
        self.assertTrue(any("1.2" in e for e in report["issues"]))
        self.plan(["masked"],[dict(control,until="return")])
        self.assertEqual(lint.check(self.root,"price")["status"],"changes")
        self.tasks.write_text(plans.HEADER+plans.task("1.1","masked").strip()+" qa-defer: owner decision\n")
        self.assertEqual(lint.check(self.root,"price")["targets"]["deferred"],{"1.1":"owner decision"})
        self.tasks.write_text(self.tasks.read_text().replace("[ ]","[x]"))
        self.assertEqual(lint.check(self.root,"price")["status"],"changes")

    def test_independent_property_not_just_matcher(self):
        self.plan(["one"],[control])
        row = runner.task_map(self.tasks)["1.1"]
        runner.approved(row,"price.js","x*2","x*3","returns triple")
        for args in (("cost.js","x*2","x*3","returns triple"),
                     ("price.js","x*2","x*4","returns triple"),
                     ("price.js","x*2","x*3","different effect")):
            with self.assertRaises(ValueError):
                runner.approved(row,*args)

    def test_simultaneous_target_drift_is_listed_before_any_jest_command(self):
        names = ["case "+str(n) for n in range(1,15)]
        rules = [dict(control,property=name) for name in names]
        rules[0] = dict(control,property="numbering",before="autoId:true",after="autoId:false")
        rules[13] = dict(control,property="error identity",before="throw err",after="throw Error()")
        self.plan(names,rules)
        self.tasks.write_text(self.tasks.read_text().replace(" 1."," 3."))
        draft = runner.template(self.c.state())["draft"]
        tasks = runner.targets(runner.task_map(self.tasks))
        self.assertFalse(runner.target_issues(draft,tasks))
        changed = [1,7,8,10,11,12,14]
        for n in changed:
            group = draft["groups"][n-1]
            group["targets"][0].update(matcher="toEqual", line=4)
            if n==1:
                group.update(before="name:'a'",after="name:'b'")
            elif n==14:
                group.update(before="break",after="continue")
            else:
                group["targets"][0]["then"] = "checks a different property"
        issues = runner.target_issues(draft,tasks)
        self.assertEqual([x.split()[0] for x in issues],["3."+str(n) for n in changed])
        self.assertIn("before, after",issues[0])
        self.assertIn("before, after",issues[-1])

    def test_nine_hook_tasks_keep_independent_limits_and_six_three_two_package(self):
        names = ["entry "+str(n) for n in range(1,10)]
        self.plan(names,[control]*9)
        rows = self.tasks.read_text().replace(" 1."," 2.").splitlines()
        self.tasks.write_text("\n".join(line.partition("qa-target:")[0]+"qa-defer: pending isolated mode"
                                        if "qa-target:" in line else line for line in rows)+"\n")
        draft = runner.template(self.c.state())
        self.assertEqual(draft["excluded"],["2."+str(n) for n in range(1,10)])
        self.assertEqual(draft["draft"]["groups"],[])
        pack = ["src/price.test.ts"]+["src/test%d.test.js"%n for n in range(5)]
        pack.extend(["src/jest%d.cjs"%n for n in range(3)])
        pack.extend(["src/fixtures/%d.js"%n for n in range(2)])
        for p in pack:
            plans.put(self.root/p,"module.exports = {}")
        plans.put(self.root/"package.json",'{"name":"pilot"}')
        state = self.c.state()
        inventory = runner.pc.inventory(self.root)["files"]
        dest = self.task/"tmp/incoming"
        shutil.copytree(self.root,dest)
        def result():
            return delivery.package(state,'qa-package: {"kind":"package","root":"tmp/incoming"}',inventory,runner)
        self.assertEqual(result()["status"],"verified")
        (dest/pack[-1]).rename(dest/"wrong.js")
        (dest/pack[6]).write_text("different")
        self.assertEqual(result()["missing"],[pack[-1]])
        self.assertEqual(result()["changed"],[pack[6]])
        (dest/"src").rename(dest/"moved")
        self.assertEqual(result()["missing"],sorted(pack))

    def test_hook_config_checked_as_data_before_showconfig(self):
        config = self.root / "jest.config.cjs"
        settings = "module.exports={testMatch:['**/tests.js']}"
        pkg = dict(scripts={"test:unit":"jest --config jest.config.cjs", "test:int":"jest"})
        config.write_text(settings)
        runner.hook_settings(self.root,pkg)
        for value in ("require('./install/step_setup.js')\n"+settings,
                      "module.exports={globalSetup:'./src/load.js'}",
                      "module.exports={transform:{js:'./transform.js'}}",
                      "module.exports={testEnvironment:require('./other.js')}"):
            config.write_text(value)
            with self.subTest(config=value), self.assertRaises(ValueError):
                runner.hook_settings(self.root,pkg)

    def test_strict_four_rows_and_one_checkbox(self):
        titles = ["empty","yes","y","ok"]
        self.plan(["one"],[dict(control,variants=titles)])
        rows = lint.evidence._task_rows(self.tasks)
        tasks = runner.targets(runner.task_map(self.tasks))
        runner.require_family(tasks,set(tasks))
        with self.assertRaises(ValueError):
            runner.require_family(tasks,{"1.1@1"})
        cases = [dict(title=name,ancestors=["shop/price","Price"],run=1,status="passed",
                      file=str(self.root/"src/price.test.ts")) for name in titles]
        def check(data):
            lint.evidence._match(rows,{("shop/price","Price","one")},set(),data,self.root)
        check(cases)
        for data in (cases[:-1],cases+[cases[0]],cases+[dict(cases[0],title="extra")],
                     [dict(cases[0],status="skipped"),*cases[1:]],[dict(cases[0],run=0),*cases[1:]],
                     [dict(cases[0],file="other"),*cases[1:]]):
            with self.assertRaises(ValueError):
                check(data)

    def test_delivery_real_inventory_and_changed_inputs(self):
        self.plan(["one"],[control])
        plans.put(self.root/"package.json",'{"name":"pilot"}')
        plans.put(self.root/"src/price.test.ts","test code")
        plans.put(self.root/"src/helper.ts","helper")
        state = self.c.state()
        inventory = runner.pc.inventory(self.root)["files"]
        def compare(kind="package", **kw):
            body = "qa-package: "+json.dumps(dict(root="tmp/artifact",kind=kind))
            return delivery.check(state,body,inventory,runner,**kw)
        dest = self.task/"tmp/artifact"
        shutil.copytree(self.root,dest)
        self.assertEqual(compare(final=True)["status"],"verified")
        self.assertEqual(compare("copy")["status"],"copy-only")
        self.assertEqual(delivery.check(state,"",inventory,runner)["status"],"unknown")
        with self.assertRaises(ValueError):
            compare("copy",final=True)
        with self.assertRaises(ValueError):
            compare("copy",complete=True)
        with self.assertRaises(ValueError):
            delivery.check(state,"",inventory,runner,complete=True)
        (dest/"src/helper.ts").rename(dest/"renamed.ts")
        (dest/"package.json").write_text("{}")
        (dest/"outside").symlink_to(self.root)
        (dest/"node_modules").mkdir()
        result = compare()
        self.assertEqual(result["missing"],["src/helper.ts"])
        self.assertEqual(result["changed"],["package.json"])
        self.assertEqual(result["forbidden"],["node_modules","outside"])
        self.assertEqual(result["extra"],["renamed.ts"])
        with self.assertRaises(ValueError):
            compare(complete=True)
        with self.assertRaises(ValueError):
            delivery.check(state,'qa-package: {"kind":"package","root":"tmp/.."}',inventory,runner)

    def test_coverage_facts_preserve_mixed_metrics_and_paths_stay_local(self):
        fields = {k:dict(total=n,covered=h,pct=(10000*h//n)/100) for k,h,n in [
            ("lines",176,187),("functions",90,92),("statements",188,207),("branches",38,54)]}
        source = str(self.source)
        data = {"total":fields,source:fields}
        facts = gate.measurements(data,["price.js","missing.js"],self.root,{"price.js"})
        self.assertEqual(facts["missing"],["missing.js"])
        view = dict(coverage=dict(integration=facts))
        self.assertIn("38/54 (70,37%)","\n".join(delivery.render(view)))
        self.assertNotIn("price.js",json.dumps(delivery.compact(view)))
        self.assertNotIn("missing.js",json.dumps(delivery.compact(view)))
        extra = gate.measurements(data,[],self.root,{"price.js"})
        self.assertEqual(extra["extra"],["price.js"])
        self.assertIsNone(extra["product"]["branches"]["pct"])
        data["total"] = dict(fields,lines=fields["branches"])
        with self.assertRaises(ValueError):
            gate.measurements(data,["price.js"],self.root,{"price.js"})

    def test_setup_false_positive_without_broad_exception(self):
        hook = self.root/"install/step_setup.js"
        plans.put(hook,"exports.install=1")
        package = {"install":["step_setup.js"]}
        name = "install/step_setup.js"
        self.assertEqual(runner.implementation(self.root,name,set(),hook=True,package=package),hook)
        for protected,flag,pkg in [({hook},True,package),(set(),False,package),(set(),True,{})]:
            with self.assertRaises(ValueError):
                runner.implementation(self.root,name,protected,hook=flag,package=pkg)
        plans.put(self.root/"install/initialize.js", "exports.install=1")
        with self.assertRaises(ValueError):
            runner.implementation(self.root,"install/initialize.js",set(),package={"install":["initialize.js"]})
        for path in ["install/jest.setup.js","install/setup.config.js","install/demo.test.js"]:
            plans.put(self.root/path,"entry")
            with self.assertRaises(ValueError):
                runner.implementation(self.root,path,set(),hook=True,package={"install":[path]})

    def test_timing_segments_and_gap_boundaries(self):
        def event(name,start,end):
            return summary.event(name,None,dict(started=start,ended=end,seconds=end-start))
        stats = summary.timeline([event("begin",10,15),event("apply-segment",15,19),
                                  event("apply",30,34),event("tests",37,40)])
        self.assertEqual((stats["covered"],stats["unassigned"],stats["span"]),(16,14,30))
        self.assertEqual([x["seconds"] for x in stats["gaps"]],[11,3])
        self.assertEqual(stats["gaps"][0]["left"]["stage"],"apply-segment")

    def test_targets_and_deferred_rows_never_mix_or_drop_policy(self):
        self.plan(["first"],[control])
        self.c.design.write_text(self.c.original)
        original = self.tasks.read_text()
        with self.assertRaisesRegex(ValueError, "qa-delivery"):
            delivery.check(self.c.state(),"",runner.pc.inventory(self.root)["files"],runner)
        conflict = original.replace("qa-target:", "qa-defer: setup unknown qa-target:")
        self.tasks.write_text(conflict)
        with self.assertRaises(ValueError):
            runner.task_map(self.tasks)
        with self.assertRaises(ValueError):
            runner.scenarios.target(conflict)

    def test_mixed_kit_versions_cannot_skip_a_full_review(self):
        c = routes.ReviewRoutes()
        c.setUp()
        self.addCleanup(c.doCleanups)
        with patch.object(routes.review.handoff,"KIT_VERSION","2026.12.26.1"), \
                patch.object(routes.review.handoff,"RECEIPT_VERSION",2):
            c.submit(c.preview(),"changes","open P1 initial plan_fixes | check quantity")
        state = c.state()
        self.assertEqual(state["version_issue"],"plan")
        self.assertNotIn("plan",state["current"])
        c.tasks.write_text(c.tasks.read_text().replace("verify","check"))
        info = c.preview()
        self.assertEqual((info["mode"],info["pending"]),("full",["P1"]))
        self.assertTrue(any("версия комплекта" in text for text in info["reasons"]))
        c.submit(info,"ok","closed P1 | exact source compared")
        self.assertEqual(c.preview()["mode"],"existing")

    def test_partial_needs_current_runs_config_and_level(self):
        c = coverage.ManualListReuse()
        c.setUp()
        self.addCleanup(c.doCleanups)
        state, _ = c.deliver(capture=True)
        paths = workflow.review.run_paths(Path(state["delivery"]["draft"]).read_text())
        files = runner.pc.inventory(c.root)["files"]
        def observations():
            view = {}
            workflow.review.checked_runs(c.task, paths, report_data=(state,files,view))
            return view
        view = observations()
        self.assertEqual(view["unmatched"], [])
        self.assertEqual(view["coverage"]["combined"]["product"]["lines"]["covered"], 1)
        for filename, field in [("unit.json","startTime"), ("integration.json","startTime"),
                                ("coverage-proof/combined/run.json","startTime"),
                                ("coverage-proof/combined/config.json","globalConfig")]:
            path = c.task / filename
            raw = path.read_bytes()
            data = json.loads(raw)
            if field == "startTime":
                data[field] = 1
            else:
                data[field]["collectCoverage"] = False
            path.write_text(json.dumps(data))
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                observations()
            path.write_bytes(raw)
        paths["unit"],paths["integration"] = paths["integration"],paths["unit"]
        paths["lists"] = list(reversed(paths["lists"]))
        self.assertEqual(observations()["unmatched"], ["1.1","2.1"])

    def test_missing_goals_preserve_measured_facts_only(self):
        c = coverage.ManualListReuse()
        c.setUp()
        self.addCleanup(c.doCleanups)
        state, _ = c.deliver(capture=True)
        design = c.example.folder / "design.md"
        design.write_text(design.read_text().replace('{"lines":95}','{}'))
        files = runner.pc.inventory(c.root)["files"]
        details = {}
        with self.assertRaisesRegex(ValueError,"Discussion only"):
            gate.evaluate(state,files,0,details=details)
        self.assertEqual(details["combined"]["measurements"]["measured"],1)
        result = gate.evaluate(state,files,0,details=details,measure_only=True)
        self.assertEqual(set(result),{"status","artifacts"})
        self.assertEqual(result["status"],"measured")

    def test_pause_overlap_never_counts_work_twice(self):
        c = workflow.Delivery()
        c.setUp()
        self.addCleanup(c.doCleanups)
        # Keep the plan receipt on the same simulated clock as Begin and Apply.
        with patch("time.time", return_value=1):
            c.begin()
        def clock(end):
            return dict(started=30, ended=end, seconds=end-30, wait=0, work=end-30)
        workflow.flow.pause(c.root,None,clock(40))
        state,key = c.draft()
        workflow.flow.deliver(state,key,clock(50))
        stats = workflow.flow.audit(c.state(),portable=True)["time"]
        self.assertEqual((stats["span"], stats["covered"], stats["unassigned"], stats["invalid_resume"]),
                         (49, 39, 10, 1))
        report = workflow.flow.audit(c.state())
        self.assertIn("Суммы работы и ожидания неизвестны",report)
        self.assertNotIn("работа 47",report)

    def test_missing_journal_pair_or_attempt_revokes_exact_replay(self):
        c = proofs.ProofTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        rid, _ = c.run_batch(c.spec["groups"],combine=True)
        run = c.task / "mutation-runs" / rid
        log = c.task / "mutations.md"
        lines = log.read_text().splitlines()
        for drop in (("АКТИВНА","СНЯТА"),("QM-TRY",),("QM-PROOF",),("СНЯТА",),("QM-SCOPE",)):
            log.write_text("\n".join(s for s in lines if not s.startswith(drop))+"\n")
            with self.subTest(drop=drop), self.assertRaises(ValueError):
                proofs.runner.assess(c.state(),run,argparse.Namespace(accept=False))
            with self.subTest(strict=drop), self.assertRaises(ValueError):
                proofs.runner.verified_targets(c.draft("qa-batch: "+rid+"\n"),strict=True)
        for tag in ("QM-ACCEPT","QM-PROOF","QM-TRY"):
            edited = lines.copy()
            pos = next(i for i,s in enumerate(lines) if s.startswith(tag+" | "))
            if tag == "QM-TRY":
                edited.insert(pos,edited[pos])
            elif tag == "QM-PROOF":
                edited.append(edited.pop(pos))
            else:
                edited.insert(0,edited.pop(pos))
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                runner.io.proof_chain(edited)

    def test_stopped_survivor_records_reason_and_never_credits_it(self):
        c = proofs.ProofTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        state = c.state()
        spec = dict(c.spec,combine=True)
        batch = runner.prepare(state,spec,False)
        observed = []
        process = c.b.phase_process(batch["jobs"][0],observed)
        def run(*a,**kw):
            result = process(*a,**kw)
            return (0,0.1) if len(observed)==2 else result
        args = argparse.Namespace(execute=batch["preview"],fresh=False,timeout=1,progress=False)
        with patch.object(runner.io,"timed_process",side_effect=run):
            with self.assertRaises(ValueError):
                runner.execute(state,spec,batch,args)
        item = runner.io.load(next(c.task.glob("mutation-runs/*/stopped.json")))
        self.assertEqual((item["position"]["phase"],item["category"]),("during","survived"))
        self.assertFalse(runner.unfinished(c.task))
        self.assertFalse(list(c.task.glob("mutation-runs/*/result.json")))
