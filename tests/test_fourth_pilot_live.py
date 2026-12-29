"""An all-green coverage report can hide a broken callback contract. Local Jest only."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_mutation_proof import runner

checker = runner.checker

module = """
module.exports = () => {
    const data = new Map()
    return function read(k, fn, left, right) {
        if (data.has(k)) {
            return data.get(k)
        }
        const result = fn(left, right)
        data.set(k, result)
        return result
    }
}
""".lstrip()
tests = """
const create = require('./example.js')
test('basic_T1', () => {
    const read = create()
    const emit = jest.fn(() => 'same')
    expect(read(1,emit,2,3)).toBe('same')
})
test('strict_T1', () => {
    const read = create()
    const emit = jest.fn(() => 'same')
    expect(read(1,emit,2,3)).toBe('same')
    expect(emit).toHaveBeenCalledWith(2,3)
    expect(emit).toHaveBeenCalledTimes(1)
})
test('basic_T2', () => {
    const read = create()
    read(1,() => 'same',2,3)
    const repeat = jest.fn(() => 'same')
    expect(read(1,repeat,2,3)).toBe('same')
})
test('strict_T2', () => {
    const read = create()
    read(1,() => 'same',2,3)
    const repeat = jest.fn(() => 'different')
    const result = read(1,repeat,2,3)
    expect(result).toBe('same')
    expect(repeat).toHaveBeenCalledTimes(0)
})
""".lstrip()

runs = [
    ("control", module, {}),
    ("double_first",module.replace("const result = fn(left, right)","fn(left, right)\n        const result = fn(left, right)"),
     {"strict_T1":"toHaveBeenCalledTimes"}),
    ("swap_arguments",module.replace("fn(left, right)","fn(right, left)"),{"strict_T1": "toHaveBeenCalledWith"}),
    ("repeat_and_return_new",module.replace("return data.get(k)","return fn(left, right)"),{"strict_T2":"toBe"}),
    ("repeat_but_keep_answer",module.replace("return data.get(k)","fn(left,right)\n            return data.get(k)"),{"strict_T2":"toHaveBeenCalledTimes"})]

positions = {
    ("strict_T1", "toHaveBeenCalledWith"): "expect(emit).toHaveBeenCalledWith",
    ("strict_T1", "toHaveBeenCalledTimes"): "expect(emit).toHaveBeenCalledTimes",
    ("strict_T2", "toBe"): "expect(result)",
    ("strict_T2", "toHaveBeenCalledTimes"): "expect(repeat)"
}
positions = {key: next(i for i,s in enumerate(tests.splitlines(),1) if pattern in s)
             for key, pattern in positions.items()}


class CallbackEffects(unittest.TestCase):
    def exercise(self, major):
        modules = os.getenv("QM_TEST_JEST" + major)
        if not modules:
            self.skipTest("Provide Jest " + major)
        jest = Path(modules).resolve() / "jest"
        self.assertEqual(json.loads((jest/"package.json").read_text())["version"].split(".")[0], major)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root/"probe.test.js").write_text(tests)
            for label, src, expected in runs:
                (root/"example.js").write_text(src)
                dest=root/(label+".json")
                out=root/label
                config=dict(rootDir=str(root),cacheDirectory=str(root/"cache"),transform={},testEnvironment="node",
                            collectCoverageFrom=["example.js"],coverageDirectory=str(out),coverageReporters=["json-summary"])
                cmd=["node",str(jest/"bin/jest.js"),"--ci","--runInBand","--no-cache","--config",json.dumps(config),
                     "--coverage","--json","--outputFile="+str(dest)]
                proc=subprocess.run(cmd,cwd=root,timeout=30,env={"PATH":os.environ["PATH"],"HOME":folder,"TMPDIR":folder,"LC_ALL":"C"},capture_output=True)
                self.assertTrue(dest.is_file(),proc.stderr[-500:])
                data=json.loads(dest.read_bytes())
                self.assertEqual((data["numTotalTests"], data["numPendingTests"], data["numFailedTests"]), (4,0,len(expected)))
                self.assertEqual(proc.returncode,int(bool(expected)),proc.stderr[-500:])
                checks=data["testResults"][0]["assertionResults"]
                failures={}
                for check in checks:
                    if check["status"]!="failed": continue
                    text=check["failureMessages"][0]
                    matcher=expected[check["title"]]
                    self.assertIn(matcher, text)
                    line = checker.failure_site(text, root/"probe.test.js", matcher)
                    self.assertEqual(line, positions[check["title"], matcher], text)
                    failures[check["title"]]={"assertion":matcher,"first_failure":line}
                self.assertEqual(set(failures), set(expected))
                summary=json.loads((out/"coverage-summary.json").read_text())[str(root/"example.js")]
                pct={k:summary[k]["pct"] for k in ("lines","statements","branches","functions")}
                self.assertEqual(set(pct.values()), {100}, (label, pct))

    def test_jest_27(self):
        self.exercise("27")

    def test_jest_30(self):
        self.exercise("30")
