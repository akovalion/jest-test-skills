"""Small offline examples. Only use the two Jest installations provided by the developer."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from test_mutation_proof import runner


FORMS = [
    "expect(box.value).toBe(5)",
    "expect(box).toStrictEqual({value:5})",
    "expect(box).toMatchObject({value:5})",
    "expect(send).toHaveBeenCalledTimes(0)",
    "expect(sink).toHaveBeenCalledWith(5)",
    "expect(sink).toHaveBeenNthCalledWith(1,5)",
    "expect(problem).toBeInstanceOf(RangeError)",
    "await expect(Promise.reject(problem)).rejects.toBe(first)",
    "expect(arr).toHaveLength(2)",
    "expect(arr).toEqual([1,2])",
    "expect(send).not.toHaveBeenCalled()",
    "expect(fail).toThrow(RangeError)",
    "expect(fail).toThrow(expect.objectContaining({code:'EMPTY'}))",
]
SETUP = """
  const box = {value:bad?6:5}
  const arr = bad ? [1] : [1,2]
  const first = Object.assign(new RangeError('x'), {code:'EMPTY'})
  const problem = bad ? new TypeError('unexpected') : first
  const fail = ()=>{throw problem}
  const send = jest.fn()
  if (bad) send('value')
  const sink = jest.fn()
  sink(box.value)
"""
EXAMPLES = """
test('a coupon can conceal a missing benefit on the second call',()=>{
  function brokenRepeat(benefit) {
    let used = false
    return () => {
      const result = Math.max(120, used ? 0 : benefit)
      used = true
      return result
    }
  }
  const hidden = brokenRepeat(100)
  const visible = brokenRepeat(240)
  expect([hidden(),hidden()]).toStrictEqual([120,120])
  expect([visible(),visible()]).toStrictEqual([240,120])
})
test('one exception must satisfy both conditions',()=>{
  const attempts = [new RangeError('x'), Object.assign(new TypeError('x'),{code:'EMPTY'})]
  const action = ()=>{throw attempts.shift()}
  let failure
  try { action() } catch (e) { failure = e }
  expect(failure).toBeInstanceOf(RangeError)
  expect(failure).not.toMatchObject({code:'EMPTY'})
  expect(attempts).toHaveLength(1)
})
test('rollback preserves state but cannot hide an extra write', async()=>{
  async function migrate(broken){
    const attempts = []
    const state = {D:7}
    const draft = {...state}
    const put = async k => {
      attempts.push(k)
      if (k==='B') throw new Error('B')
      draft[k] = 1
    }
    try {
      if (broken) await Promise.all(['A','B','C'].map(put))
      else for(const k of ['A','B','C']) await put(k)
      Object.assign(state,draft)
    } catch (e) {return {attempts,state,error:e.message}}
  }
  expect(await migrate(false)).toStrictEqual({attempts:['A','B'],state:{D:7},error:'B'})
  expect(await migrate(true)).toStrictEqual({attempts:['A','B','C'],state:{D:7},error:'B'})
})
"""


class RealJest(unittest.TestCase):
    def exercise(self, major):
        deps = os.environ.get("QM_TEST_JEST" + major)
        if not deps:
            self.skipTest("Provide Jest " + major)
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name).resolve()
        source = root / "flag.js"
        test = root / "control.test.js"
        code = "const bad = require('./flag')\n"
        accepted = []
        for i, expr in enumerate(FORMS):
            matcher = re.findall(r"\.(to\w+)\(", expr)[0]
            mode, _ = runner.checker.matcher_route(matcher, expr)
            self.assertEqual(mode == "inspect", i >= 10)
            name = ("accepted" if i < 10 else "other") + str(i)
            code += "test('" + name + "', async()=>{" + SETUP
            if i < 10:
                accepted.append(dict(name=name, title=name, ancestors=[], line=code.count("\n")+1, matcher=matcher))
            code += "  " + expr + "\n})\n"
        test.write_text(code + EXAMPLES)
        for phase in ("before", "during", "after"):
            red = phase == "during"
            source.write_text("module.exports=" + ("true" if red else "false"))
            out = root / (phase + ".json")
            cmd = ["node", str(Path(deps).resolve()/"jest/bin/jest.js"), "--runInBand", "--ci", "--no-cache",
                   "--coverage=false", "--config", json.dumps(dict(rootDir=str(root), testEnvironment="node", transform={})),
                   "--testLocationInResults", "--json", "--outputFile=" + str(out)]
            if major == "27":
                cmd += ["--setupFilesAfterEnv=" + str(runner.HERE.with_name("assertions27.cjs")),
                        "--reporters=default", "--reporters=" + str(runner.HERE.with_name("circus27.cjs"))]
            if red:
                cmd += ["-t", "^accepted"]
            proc = subprocess.run(cmd + ["--runTestsByPath", str(test)], cwd=root, capture_output=True, timeout=60)
            self.assertEqual(proc.returncode, int(red), proc.stderr[-500:])
            data = runner.io.load(out)
            if major == "27":
                runner.legacy.supplement(runner.io, out, data)
            if red:
                for individual in (False, True):
                    check = runner.checker.check_stage
                    self.assertEqual(len(check(data, test, accepted, True, individual=individual)), 10)
                    for target in accepted:
                        if target["matcher"] not in runner.checker.DETAILS:
                            continue
                        report = json.loads(json.dumps(data))
                        rows = report["testResults"][0]["assertionResults"]
                        case = next(row for row in rows if row["fullName"] == target["name"])
                        header = case["failureMessages"][0]
                        case["failureDetails"][0]["matcherResult"]["name"] = target["matcher"]
                        case["failureMessages"][0] = header.replace(target["matcher"], "toEqual", 1)
                        with self.assertRaises(ValueError):
                            check(report, test, accepted, True, individual=individual)
            else:
                self.assertEqual(data["numPassedTests"], len(FORMS)+3)
                self.assertEqual(data["numTotalTests"], data["numPassedTests"])

    def test_jest27(self):
        self.exercise("27")

    def test_jest30(self):
        self.exercise("30")
