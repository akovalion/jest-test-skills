"""Independent manual flow. No qa-module, network or installation needed."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "skills"
REVIEW = ROOT / "test-review/scripts/review_scope.py"
HANDOFF = ROOT / "qa-explore/scripts/handoff.py"
RUN = ROOT / "qa-apply/scripts/mutation_runner.py"
FLOW = ROOT / "qa-explore/scripts/workflow.py"


class Standalone(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.env = dict(os.environ, HOME=str(home), QA_WORK_ROOT=str(home / ".test-work"))
        self.env.pop("NODE_OPTIONS", None)
        self.module = home / "offline module"
        change = self.module / "openspec/changes/price"
        specs = change / "specs/cost"
        specs.mkdir(parents=True)
        (self.module / "package.json").write_text(json.dumps(
            dict(name="price", scripts={"test:unit":"jest --config jest.config.cjs"})))
        (self.module / "jest.config.cjs").write_text("module.exports={}")
        self.source = self.module / "price.js"
        self.original = "module.exports = value => value + 2"
        self.source.write_text(self.original)
        self.test = self.module / "price.test.js"
        self.test.write_text("const add = require('./price')\n"
                             "describe('cost',()=>describe('Amount',()=>{\n"
                             "test('adds 1',()=>expect(add(1)).toBe(3))\n"
                             "test('adds 2',()=>expect(add(2)).toBe(4))\n"
                             "}))\n")
        (specs / "spec.md").write_text("## ADDED Requirements\n### Requirement: Amount\n"
            "The calculator SHALL add two.\n" + "".join(
                f"#### Scenario: adds {i}\n- **WHEN** input {i}\n- **THEN** return {i+2}\n"
                for i in (1, 2)))
        (change / "proposal.md").write_text("proposal")
        self.design = change / "design.md"
        self.design.write_text('coverage-policy: {"combined":{"files":["price.js"],"goals":{"lines":95},"baseline":{}}}\n'
                               "## Existing Tests\nRetain both checks in price.test.js.\n")
        self.tasks = change / "tasks.md"
        self.tasks.write_text("## 1. unit: cost\n" + "".join(
            f"- [ ] 1.{i} «Amount» / «adds {i}» - `price.test.js`, verify result\n" for i in (1,2)))
        self.task = Path(self.cli(HANDOFF)["task"])
        self.task.mkdir(parents=True)

    def cli(self, script, *args, error=False):
        result = subprocess.run([sys.executable, "-IB", str(script), *args], cwd=self.module,
                                capture_output=True, text=True, env=self.env, timeout=70)
        self.assertEqual(result.returncode, 2 if error else 0, (result.stderr,result.stdout))
        if not error:
            return json.loads(result.stdout)

    def submit(self, info, finding=False):
        lines = ["changes" if finding else "ok","independent: yes"]
        lines += ["axis " + name + " | verified full checklist" for name in info["axes"]]
        if finding:
            lines.append("open P1 initial plan_fixes | initial problem")
        else:
            lines.extend("closed " + item + " | evidence at tasks.md" for item in info["pending"])
        Path(info["draft"]).write_text("\n".join(lines))
        return self.cli(REVIEW, "--submit", info["key"], "--started", str(info["started"]), "--wait", "0")

    def test_recheck_history_and_stale_scope(self):
        initial = self.cli(REVIEW)
        self.assertEqual(initial["mode"],"full")
        self.submit(initial, True)
        self.tasks.write_text(self.tasks.read_text().replace("verify result", "check result"))
        change = self.cli(REVIEW)
        self.assertEqual(change["mode"],"focus")
        self.assertEqual(change["pending"],["P1"])
        self.assertEqual(self.cli(REVIEW,"--full")["mode"],"full")
        self.design.write_text(self.design.read_text() + "\n## Contract\nnew contract\n")
        self.cli(REVIEW, "--submit", change["key"], error=True)
        current = self.cli(REVIEW)
        self.assertEqual(current["mode"], "full")
        self.submit(current)
        history = self.cli(REVIEW,"--history")
        self.assertEqual(history[0]["open"], {"P1":"initial"})
        self.assertIn("qa-update", history[0]["owners"]["plan_fixes"])
        self.assertEqual(history[1]["closed"],["P1"])
        self.assertIsInstance(history[1]["seconds"], int)
        self.assertEqual((history[1]["wait"], history[1]["work"]), (0, history[1]["seconds"]))

    def test_submit_with_wait_validates_before_publication(self):
        info = self.cli(REVIEW)
        Path(info["draft"]).write_text("ok\nindependent: yes\n" +
            "\n".join(f"axis {a} | fixture evidence" for a in info["axes"]))
        for args in (["--wait", "0"], ["--started", str(info["started"]), "--wait", "-1"],
                     ["--started", str(info["started"]), "--wait", "86400"]):
            self.cli(REVIEW, "--submit", info["key"], *args, error=True)
            self.assertFalse(Path(info["report"]).exists())
        self.cli(REVIEW, "--submit", info["key"], "--started", str(info["started"] - 20), "--wait", "15")
        row, = self.cli(REVIEW, "--history")
        self.assertEqual((row["wait"], row["work"]), (15, row["seconds"] - 15))

    def test_tail_cannot_bypass_receipt(self):
        report = Path(self.submit(self.cli(REVIEW), True)["report"])
        report.write_text(report.read_text().replace("changes", "ok", 1) + "\n")
        broken = subprocess.run([sys.executable,"-IB",str(HANDOFF)], cwd=self.module,
                                capture_output=True, env=self.env)
        self.assertNotEqual(broken.returncode,0)

    def test_partial_review_never_approved(self):
        info = self.cli(REVIEW)
        Path(info["draft"]).write_text("ok\nindependent: yes\naxis sources | not enough")
        self.cli(REVIEW,"--submit",info["key"], error=True)
        self.assertFalse(Path(info["report"]).exists())

    def exercise(self, name, adapter):
        if not os.getenv(name):
            self.skipTest("Provide " + name + " for the offline Jest fixture")
        self.env.update(QWEN_CODE_SESSION_ID="author", QWEN_CODE_PROMPT_ID="preview")
        shutil.copytree(Path(os.environ[name]), self.module / "node_modules", symlinks=True)
        if adapter == "circus27":
            (self.module / "package.json").write_text(json.dumps(dict(name="price", scripts={
                "test:unit": "jest --config jest.config.cjs", "test:int": "jest --config int.config.cjs"})))
            (self.module / "jest.config.cjs").write_text("module.exports={testMatch:['**/price.test.js']}")
            (self.module / "int.config.cjs").write_text("module.exports={testMatch:['**/flow.test.js']}")
            (self.module / "flow.test.js").write_text(
                "const add = require('./price')\n"
                "describe('flow',()=>describe('Amount',()=>{\n"
                "test('composes',()=>expect(add(add(1))).toBe(5))\n"
                "}))\n")
            delta = self.tasks.parent / "specs/flow"
            delta.mkdir()
            (delta / "spec.md").write_text("## ADDED Requirements\n### Requirement: Amount\n"
                "The calculator SHALL compose.\n#### Scenario: composes\n- **WHEN** input 1\n- **THEN** return 5\n")
            self.tasks.write_text(self.tasks.read_text() +
                "## 2. integration: flow\n- [ ] 2.1 «Amount» / «composes» - `flow.test.js`, verify result\n")
        self.submit(self.cli(REVIEW))
        state = self.cli(HANDOFF)
        groups = [dict(source="price.js", before="value + 2", after="value + 1", reuse="exact",
                       targets=[dict(task=f"1.{i}", line=i+2, matcher="toBe", then="adds exactly two")])
                  for i in (1,2)]
        (self.task / "mutation-plan.json").write_text(json.dumps(
            dict(plan_id=state["plan_id"], groups=groups, combine=True, adapter="auto")))
        self.cli(RUN, error=True)
        name = Path(state["next"]["begin"]).name
        (self.task / ("draft-" + name)).write_text("started\nSynthetic approval for offline test only.\n")
        start = self.cli(FLOW, "--begin", name, "--probe")
        probe = start["probe"]
        self.assertEqual(probe["begin"], name)
        self.assertEqual(probe["files_id"], start["files_id"])
        self.assertFalse(probe["executed"])
        self.assertTrue((self.task / probe["record"]).is_file())
        if adapter == "circus27":
            lists = [self.task / (p + ".json") for p in ("flow", "price")]
            for dest, test in zip(lists, ("flow.test.js", "price.test.js")):
                dest.write_text(json.dumps([str(self.module / test)]))
            preview = self.cli(ROOT / "unit-tests/scripts/coverage_gate.py", "--lists", *lists, "--preview")
            self.assertEqual((preview["suites"], preview["files_id"]), (2, start["files_id"]))
        else:
            preview = self.cli(RUN)
        self.assertEqual(preview["adapter"], adapter)
        self.assertEqual((preview["planned_launches"],preview["saved_by_grouping"]),(3,3))
        self.env["QWEN_CODE_PROMPT_ID"] = "execute"
        result = self.cli(RUN, "--execute", preview["preview"])
        self.assertEqual(result["launches"],3)
        self.assertEqual(self.source.read_text(), self.original)
        self.assertNotIn("[x]", self.tasks.read_text())
        self.cli(RUN, "--accept", result["run"], error=True)
        Path(result["assessment"]).write_text(json.dumps({f"1.{i}":dict(verified=True,
            reason="Returned value is one less than expected for " + str(i)) for i in (1,2)}))
        self.cli(RUN, "--accept", result["run"])
        self.assertEqual(self.tasks.read_text().count("[x]"),2)
        journal = self.task / "mutations.md"
        saved = journal.read_bytes()
        runs = set((self.task / "mutation-runs").iterdir())
        self.env["QWEN_CODE_SESSION_ID"] = "reviewer"
        cached = self.cli(RUN)
        self.assertEqual((cached["existing_run"], cached["planned_launches"]), (result["run"], 0))
        replay = self.cli(RUN, "--execute", cached["preview"])
        self.assertEqual((replay["status"], replay["run"], replay["launches"], replay["config_launches"]),
                         ("existing", result["run"], 0, 0))
        self.assertEqual(journal.read_bytes(), saved)
        self.assertEqual(set((self.task / "mutation-runs").iterdir()), runs)
        self.cli(RUN, "--check", result["run"])
        if adapter == "circus27":
            self.assertEqual(probe["suite_evidence"], "both")
            output = self.cli(RUN,"--suite-evidence","both")
            spec = importlib.util.spec_from_file_location("scenarios",ROOT / "unit-tests/scripts/spec_coverage.py")
            reader = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reader)
            path = self.task / output["paths"]["unit"]
            integration = self.task / output["paths"]["integration"]
            self.assertNotEqual(path.parent, integration.parent)
            integration_data = reader.read_run(integration)
            self.assertFalse(reader.tests_from_jest(integration_data, "run", 0)[1])
            data = reader.read_run(path)
            self.assertFalse(reader.tests_from_jest(data,"run",1)[1])
            # Use these real reports to exercise the pre-review check in isolation.
            scope = importlib.util.spec_from_file_location("review", REVIEW)
            reviewer = importlib.util.module_from_spec(scope)
            scope.loader.exec_module(reviewer)
            coverage = self.task / "fixture-coverage/combined"
            coverage.mkdir(parents=True)
            for name in ("config.json", "coverage-summary.json"):
                (coverage / name).write_text('{"fixture":true}')
            rows = data["testResults"] + integration_data["testResults"]
            n = sum(len(row["assertionResults"]) for row in rows)
            (coverage / "run.json").write_text(json.dumps(dict(success=True, wasInterrupted=False,
                startTime=data["startTime"], testResults=rows, numPassedTests=n, numTotalTests=n,
                numPassedTestSuites=len(rows), numTotalTestSuites=len(rows))))
            reports = dict(output["paths"], lists=[p.name for p in lists], coverage_dir="fixture-coverage")
            self.assertTrue(reviewer.checked_runs(self.task, reports))
            counts = next(path.parent.glob("*.assertions.json"))
            original = counts.read_bytes()
            counts.rename(self.task / "held-counts")
            with self.assertRaisesRegex(ValueError, "Jest evidence"):
                reviewer.checked_runs(self.task, reports)
            counts.write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "observations changed"):
                reviewer.checked_runs(self.task, reports)
            counts.write_text("[]")
            with self.assertRaises(ValueError):
                reader.read_run(path)
        delivery = self.cli(HANDOFF, "--expect", "begin")["delivery"]
        Path(delivery["draft"]).write_text("partial\nqa-batch: " + result["run"] + "\n")
        self.assertEqual(self.cli(FLOW, "--deliver", delivery["key"])["review_mode"], "tests")
        clean = self.cli(REVIEW)
        self.assertTrue(clean["evidence_ok"])
        next(self.task.glob("mutation-backup/*/during.json")).write_text("[]")
        self.cli(RUN, "--check", result["run"], error=True)
        self.cli(REVIEW,"--submit",clean["key"],error=True)
        info = self.cli(REVIEW)
        self.assertFalse(info["evidence_ok"])
        self.assertEqual(info["mode"],"full")
        lines = ["ok", "independent: yes"] + ["axis " + x + " | checked all facts" for x in info["axes"]]
        draft = Path(info["draft"])
        draft.write_text("\n".join(lines))
        self.cli(REVIEW,"--submit",info["key"],error=True)
        lines[0] = "limited"
        draft.write_text("\n".join(lines + ["open T1 initial evidence | corrupted evidence"]))
        result = self.cli(REVIEW, "--submit", info["key"])
        self.assertEqual(result["route"]["action"], "collect-evidence")
        self.assertEqual(self.cli(RUN, "--fresh")["planned_launches"],3)
        name = Path(self.cli(HANDOFF)["next"]["verify"]).name
        (self.task / ("draft-" + name)).write_text("discussion\nSynthetic missing proof")
        self.assertEqual(self.cli(FLOW, "--verify", name)["route"]["action"], "collect-evidence")
        self.assertEqual(self.cli(RUN,"--fresh")["planned_launches"],3)

    def test_jest27(self):
        self.exercise("QM_TEST_JEST27", "circus27")

    def test_jest30(self):
        self.exercise("QM_TEST_JEST30", "native")
