"""Coverage, discovery and assertions on disposable, local files."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


def helper(name):
    path = Path(__file__).resolve().parents[1] / "skills/unit-tests/scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


gate = helper("coverage_gate")
scenarios = helper("spec_coverage")
mutations = helper("mutation_check")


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
        self.config = dict(globalConfig=dict(rootDir=str(self.root), coverageThreshold=self.current),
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
