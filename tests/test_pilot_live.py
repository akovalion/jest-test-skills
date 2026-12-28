"""Real Jest smoke checks for the isolated hook and multi-case mutation gate."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import test_standalone as public


class Pilot(unittest.TestCase):
    def exercise(self, version):
        deps = os.getenv("QM_TEST_JEST" + version)
        if not deps:
            self.skipTest("Provide Jest " + version)
        c = public.Standalone()
        self.addCleanup(c.doCleanups)
        c.setUp()
        root = c.module
        shutil.copytree(Path(deps), root / "node_modules", symlinks=True)
        (root / "package.json").write_text(json.dumps(dict(name="price", install=["step_setup.js"], scripts={
            "test:unit":"jest --config jest.config.cjs", "test:int":"jest --config int.config.cjs"})))
        (root / "int.config.cjs").write_text("module.exports={testMatch:['**/flow.test.js']}")
        (root / "jest.config.cjs").write_text("module.exports={testMatch:['**/price.test.js']}")
        source = root / "install/step_setup.js"
        source.parent.mkdir()
        source.write_text("process.stdout.write('accepted')\n")
        original = source.stat()
        c.design.write_text(c.design.read_text().replace('["price.js"]','["price.js","install/step_setup.js"]')+
                            'qa-delivery: {"method":"fixture","include":[]}\n')
        c.test.write_text("""const { execFileSync } = require('child_process')
const add = require('./price')
describe('cost',()=>describe('Amount',()=>{
test.each([1,2])('add %i', x => expect(add(x)).toBe(x+2))
test('adds 2',()=>{
 const hook = process.env.JEST_QA_HOOK || require.resolve('./install/step_setup')
 const pre = process.env.JEST_QA_PROBE ? ['--require', process.env.JEST_QA_PROBE] : []
 const result = execFileSync(process.execPath,[...pre,hook],{cwd:require('path').dirname(hook)})
 expect(String(result)).toBe('accepted')
})
}))
""")
        normal = dict(source="price.js",property="increment",observe="return",effect="adds exactly two",
                      before="value + 2",after="value + 1",variants=["add 1","add 2"])
        hook = dict(source="install/step_setup.js",property="response",observe="stdout",effect="expected accepted",
                    before="'accepted'",after="'wrong'",hook=True)
        tasks = c.tasks.read_text()
        for rule in (normal,hook):
            tasks = tasks.replace("verify result", "qa-target: " + json.dumps(rule), 1)
        c.tasks.write_text(tasks)
        c.submit(c.cli(public.REVIEW))
        state = c.cli(public.HANDOFF)
        groups = [dict(source=m["source"], before=m["before"], after=m["after"], reuse="never",
                       targets=[dict(task=k, line=l, matcher="toBe", then=m["effect"]) for k in keys])
                  for m,keys,l in [(normal,["1.1@1","1.1@2"],4),(hook,["1.2"],9)]]
        plan = dict(plan_id=state["plan_id"], groups=groups, adapter="auto")
        file = c.task / "mutation-plan.json"
        file.write_text(json.dumps(plan))
        name = Path(state["next"]["begin"]).name
        (c.task / ("draft-" + name)).write_text("started\nOffline test approval\n")
        c.cli(public.FLOW, "--begin", name)
        template = c.cli(public.RUN, "--template")["draft"]
        keys = {t["task"]:t["contract"] for g in template["groups"] for t in g["targets"]}
        for group in groups:
            for t in group["targets"]:
                t["contract"] = keys[t["task"]]
        file.write_text(json.dumps(plan))
        preview = c.cli(public.RUN)
        self.assertEqual(preview["planned_launches"], 6)
        result = c.cli(public.RUN, "--execute", preview["preview"])
        self.assertEqual(result["launches"], 6)
        self.assertEqual(source.stat().st_ino, original.st_ino)
        self.assertEqual(source.stat().st_mtime_ns, original.st_mtime_ns)
        notes = {label:dict(verified=True,reason="Wrong numeric output" if "@" in label else "Wrong output on stdout")
                 for label in ["1.1@1","1.1@2","1.2"]}
        Path(result["assessment"]).write_text(json.dumps(notes))
        c.cli(public.RUN, "--accept", result["run"])
        self.assertEqual(c.tasks.read_text().count("[x]"),2)
        c.cli(public.RUN, "--check", result["run"])
        trace = next((c.task/"mutation-backup").glob("*/during.hook.json"))
        trace.write_text("{}")
        c.cli(public.RUN, "--check", result["run"], error=True)

    @unittest.skipUnless(shutil.which("node"), "Requires local Node.js")
    def test_exit_listener_cannot_record_a_passing_trace_on_failed_child(self):
        preload = public.ROOT / "qa-apply/scripts/hook_probe.cjs"
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work).resolve()
            hook = folder / "hook-during/module/install/main.cjs"
            hook.parent.mkdir(parents=True)
            hook.write_text("process.on('exit',()=>{process.exitCode=1})\n")
            trace = folder / "during.hook.json"
            env = dict(os.environ,JEST_QA_HOOK=str(hook),JEST_QA_TRACE=str(trace))
            p = subprocess.run(["node","--require",str(preload),str(hook)],env=env,cwd=hook.parent,
                               capture_output=True,text=True,timeout=10)
            self.assertNotEqual(p.returncode,0)
            self.assertIn("Isolated hook did not finish normally",p.stderr)
            self.assertFalse(trace.exists())

    def test_jest27_hook_and_rows(self):
        self.exercise("27")

    def test_jest30_hook_and_rows(self):
        self.exercise("30")
