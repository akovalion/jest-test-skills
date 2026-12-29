"""Independent expected results for three small local Jest projects. No external services."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest

from test_coverage_gate import gate


class BranchAndBoundary(unittest.TestCase):
    def exercise(self, major):
        modules = os.environ.get("QM_TEST_JEST" + major)
        if not modules:
            self.skipTest("Provide Jest " + major)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            small, medium, large = (root / n for n in ("small","medium","large"))
            for base in (small, medium, large):
                base.mkdir()
            # Public adapter, real pure logic and an injected port. The oracle is a literal table.
            (small/"unit.test.js").write_text("""
const {price}=require('./shop')
test.each([[0,0],[1,1],[2,2],[3,3],[4,4],[5,5],[6,6],[7,7],[8,8],[9,9],
           [10,8],[11,9],[12,10],[13,11],[14,12],[15,13],[16,14],[17,15],[18,16],[19,17]])
('price %i',(value,total)=>{
    const log=jest.fn()
    expect(price(value,log)).toBe(total)
    expect(log).toHaveBeenCalledTimes(Number(total !== value))
})
""")
            (small/"integration.test.js").write_text("""
const {order}=require('./shop')
test('mapped result',()=>{
    const send=jest.fn(()=>({id:42}))
    expect(order(10,send)).toBe(42)
    expect(send.mock.calls).toEqual([[{amount:8}]])
})
test('unchanged below threshold',()=>{
    const send=jest.fn(()=>({id:9}))
    expect(order(9,send)).toBe(9)
    expect(send.mock.calls).toEqual([[{amount:9}]])
})
test('no retry',()=>{
    const send=jest.fn(()=>{throw Error('port down')})
    expect(()=>order(12,send)).toThrow('port down')
    expect(send).toHaveBeenCalledTimes(1)
})
""")
            for number in range(2):
                (medium/f"part{number}.js").write_text(
                    f"const tax=require('./tax'); module.exports=n=>tax(n)+{number}")
                table = [[i, i*2+number] for i in range(20)]
                (medium/f"part{number}.test.js").write_text(
                    f"test.each({table})('shared %i',(n,v)=>expect(require('./part{number}')(n)).toBe(v))")
            for number in range(4):
                table = [[i, i+1] for i in range(32*number,32*(number+1))]
                (large/f"group{number}.test.js").write_text(
                    f"test.each({table})('increment %i',(n,v)=>expect(require('./step')(n)).toBe(v))")
            for phase in ("original","broken","adapter","refactor"):
                bad = phase == "broken"
                condition = "n >= 10" if phase != "refactor" else "10 <= n"
                call = "log()" if bad else "if(discount) log()"
                amount = "n" if bad or phase == "adapter" else "total"
                (small/"shop.js").write_text("""
function price(n,log){
    const discount = %s
    %s
    return discount ? n-2 : n
}
exports.price=price
exports.order=(n,send)=>{
    const total=price(n,()=>{})
    return send({amount:%s}).id
}
""" % (condition,call,amount))
                (medium/"tax.js").write_text("module.exports=n=>" +
                    ("n*3" if bad else "n+n" if phase=="refactor" else "n*2"))
                (large/"step.js").write_text("module.exports=n=>" +
                    ("n===127 ? 127 : n+1" if bad else "1+n" if phase=="refactor" else "n+1"))
                out=root/(phase+".json")
                cmd=["node",str(Path(modules).resolve()/"jest/bin/jest.js"),"--runInBand","--no-cache",
                     "--coverage=false","--ci","--json","--outputFile="+str(out),
                     "--config",json.dumps(dict(rootDir=str(root),testEnvironment="node",transform={}))]
                proc=subprocess.run(cmd,cwd=root,timeout=60,capture_output=True)
                self.assertEqual(proc.returncode,int(bad or phase=="adapter"),proc.stderr[-400:])
                data=json.loads(out.read_bytes())
                self.assertEqual(data["numTotalTests"],191)
                self.assertEqual(data["numPendingTests"],0)
                outcomes = {}
                for suite in data["testResults"]:
                    rows=suite["assertionResults"]
                    outcomes[Path(suite["name"]).name] = [r["title"] for r in rows if r["status"]=="failed"]
                self.assertEqual(len(outcomes),8)
                if bad:
                    self.assertEqual(set(outcomes["unit.test.js"]),{"price "+str(i) for i in range(10)})
                    self.assertEqual(outcomes["integration.test.js"],["mapped result"])
                    for i in range(2):
                        self.assertEqual(sorted(outcomes[f"part{i}.test.js"]), sorted(f"shared {j}" for j in range(1,20)))
                    self.assertEqual(outcomes["group3.test.js"],["increment 127"])
                    self.assertEqual(data["numFailedTests"],50)
                elif phase == "adapter":
                    self.assertEqual(outcomes["unit.test.js"], [])
                    self.assertEqual(outcomes["integration.test.js"],["mapped result"])
                    self.assertEqual(data["numFailedTests"],1)
                else:
                    self.assertEqual(data["numPassedTests"],191)

    def test_jest_27(self):
        self.exercise("27")

    def test_jest_30(self):
        self.exercise("30")

    def test_real_coverage_selection_and_mixed_reports(self):
        for major in ("27","30"):
            modules = os.environ.get("QM_TEST_JEST" + major)
            if not modules:
                self.skipTest("Provide Jest " + major)
            with self.subTest(major=major), tempfile.TemporaryDirectory() as name:
                root = Path(name).resolve()
                task = root/"task"
                output = task/"coverage-proof/combined"
                output.mkdir(parents=True)
                product = root/"price.js"
                product.write_text("module.exports=n=>n>1 ? 2 : 1")
                (root/"price.test.js").write_text("test('first',()=>expect(require('./price')(2)).toBe(2))")
                (root/"apply.test.js").write_text(
                    "test('second',()=>{const n=Number(process.env.SAMPLE);expect(require('./price')(n)).toBe(n)})")
                (root/"design.md").write_text('coverage-policy: {"combined":{"goals":{"branches":100},"baseline":{},"files":["price.js"]}}')
                (root/"tasks.md").write_text("## unit: x\n- [x] 1 «to» / «one» - `price.test.js`\n"
                                             "## integration: x\n- [x] 2 «to» / «two» - `apply.test.js`\n")
                state=dict(module=str(root),task=str(task),directory=str(root),change="coverage")
                suites={"unit":{str(root/"price.test.js"):["first"]}, "integration":{str(root/"apply.test.js"):["second"]}}
                files={p.name:"fixture" for p in root.glob("*.js")}
                cmd=["node",str(Path(modules).resolve()/"jest/bin/jest.js"),"--ci","--runInBand","--no-cache",
                    "--config",json.dumps(dict(rootDir=str(root),testEnvironment="node", transform={})),
                    "--coverage","--coverageReporters=json-summary","--coverageDirectory="+str(output),"--json"]
                def jest(*args, sample="1"):
                    return subprocess.run(cmd+list(args),cwd=root,capture_output=True,check=True,timeout=60,
                                          env=dict(os.environ,SAMPLE=sample)).stdout
                paths=[task/(level+".json") for level in ("integration","unit","combined")]
                for level,path in zip(("integration","unit"),paths):
                    path.write_text(json.dumps(list(suites[level])))
                for flags in (["--testMatch=**/price.test.js"],[]):
                    (output/"config.json").write_bytes(jest(*flags,"--showConfig"))
                    paths[2].write_bytes(jest(*flags,"--listTests"))
                    if flags:
                        with self.assertRaisesRegex(ValueError,"Partial coverage selection"):
                            gate.evaluate(state,files,0,configs_only=True,coverage_lists=paths)
                    else:
                        self.assertEqual(gate.evaluate(state,files,0,configs_only=True,coverage_lists=paths)["status"],"ok")
                result=output/"run.json"
                for sample,expected in (("2","limited"),("1","ok")):
                    jest("--outputFile="+str(result),sample=sample)
                    self.assertEqual(gate.evaluate(state,files,0,suites=suites)["status"],expected)
                    if sample=="2":
                        first=result.read_bytes()
                stripped = json.loads(result.read_bytes())
                del stripped["coverageMap"]
                result.write_text(json.dumps(stripped))
                with self.assertRaisesRegex(ValueError, "Missing coverageMap"):
                    gate.evaluate(state,files,0,suites=suites)
                details = {}
                measured = gate.evaluate(state,files,0,suites=suites,measure_only=True,details=details)
                self.assertEqual(measured["status"], "measured")
                self.assertNotIn("receipt", measured)
                self.assertEqual(details["combined"]["measurements"]["map_status"], "unavailable")
                result.write_bytes(first)
                for measurement in (False,True):
                    with self.assertRaisesRegex(ValueError,"Coverage map and summary disagree on branches"):
                        gate.evaluate(state,files,0,suites=suites,measure_only=measurement)
