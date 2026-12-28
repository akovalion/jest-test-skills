"""Regression examples for observation, projection and mutation planning. No project data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_batch_mode as batches
import test_mutation_proof as proofs

runner = proofs.runner
review = runner.handoff.helper("test-review/scripts/property_review.py")
checker = runner.checker


class Observations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.change = self.root / "openspec/changes/price"
        self.spec = self.change / "specs/cost/spec.md"
        self.spec.parent.mkdir(parents=True)
        self.spec.write_text("## ADDED Requirements\n### Requirement: Price\nCalculate.\n"
                             "#### Scenario: rounds\n- **WHEN** input 1 or 2\n- **THEN** return total 3 or 4\n")
        self.test = self.root / "price.test.js"
        self.state = dict(module=str(self.root), directory=str(self.change))
        self.rows, self.failures = {}, {}
        self.contract = dict(source="price.js", before="x+2", after="x+1", property="return total",
                             observe="result.total", effect="returned one less", variants=["one", "two"])
        self.props = {}
        for n in (1, 2):
            label = "1.1@" + str(n)
            name = "cost Price " + ("one" if n == 1 else "two")
            self.props[label] = self.contract["property"]
            self.rows[label] = dict(file=self.test.name, parent="1.1", ancestors=["cost", "Price"],
                                    contract=self.contract, name=name, title=name.split()[-1], scenario="rounds")
            item = dict(task=label, name=name, line=n+1, matcher="toBe")
            case = dict(fullName=name, status="failed", failureMessages=[f"Expected {n+2}\nReceived {n+1}\n    at fake"])
            review.capture(self.failures, self.root / "mutation-backup" / str(n), [item],
                           dict(testResults=[dict(assertionResults=[case])]))
        self.ok = "property checked | 1.1@1,1.1@2 | result.total | totals fell from 3,4 to 2,3"

    def prepare(self, operand, declaration="const amount = result.total"):
        self.test.write_text(declaration + "\n" + "".join(
            f"expect({operand.replace('(1)', '('+str(n-2)+')')}).toBe({n})\n" for n in (3, 4)))
        self.files = {self.test.name: runner.pc.digest(self.test)}
        return review.prepare(self.state, self.rows, self.failures, runner, self.files)

    def validate(self, view, *notes):
        review.validate(notes, view, self.props, self.root, self.files, runner)

    def test_stack_only_diagnostic_does_not_copy_temporary_paths_or_invent_values(self):
        facts = {}
        row = dict(fullName="one", status="failed", failureMessages=["at test (/tmp/private.js:10:4)"])
        review.capture(facts, self.root / "example", [dict(task="1",name="one",line=10,matcher="toBe")],
                       dict(testResults=[dict(assertionResults=[row])]))
        self.assertIn("только стек", facts["1"]["failure"])
        self.assertNotIn("/tmp", facts["1"]["failure"])

    def test_read_correct_field_group_only_identical_effects(self):
        view = self.prepare("add(1).total")
        self.assertEqual(len(view["groups"]), 1)
        self.assertEqual(len(view["cases"]), 2)
        self.assertIn("return total 3", view["scenarios"]["1.1"]["when_then"])
        self.assertEqual(view["cases"]["1.1@1"]["failure"], "Expected 3\nReceived 2")
        self.assertEqual(view["cases"]["1.1@2"]["failure"], "Expected 4\nReceived 3")
        self.assertIn("add(2)", view["cases"]["1.1@2"]["assertion"])
        self.validate(view, self.ok)
        for notes in [[], [self.ok, self.ok], [self.ok.replace(",1.1@2", "")],
                      [self.ok.replace("result.total | ", "")], [self.ok.replace("total |", "audit |")],
                      [self.ok.replace("1.1@2", "1.1@3")]]:
            with self.assertRaises(ValueError):
                self.validate(view, *notes)
        self.rows["1.1@2"]["contract"] = dict(self.contract, effect="lost a different value")
        with self.assertRaises(ValueError):
            self.validate(self.prepare("result.total"), self.ok)

    def test_each_direct_wrong_field_fails_even_with_a_claim_of_approval(self):
        for expression in ("price(1).audit", "add(add(1).audit).audit", "result['audit']", "result?.audit",
                           "box(result.audit).total", "result.audit /* service */", "result!.audit", "(result.audit)"):
            view = self.prepare(expression)
            self.assertEqual(view["cases"]["1.1@1"]["read"], "conflict")
            for note in (self.ok, self.ok.replace("checked", "traced").replace("totals", "price.test.js:1 | totals")):
                with self.assertRaises(ValueError):
                    self.validate(view, note)

    def test_alias_needs_trace_at_a_real_test_line(self):
        view = self.prepare("amount")
        note = self.ok.replace("checked", "traced").replace("totals", "price.test.js:1 | totals")
        self.validate(view, note)
        for bad in (self.ok, note.replace(":1 ", ":99 "), note.replace("price.test.js", "../x")):
            with self.assertRaises(ValueError):
                self.validate(view, bad)
        self.test.write_text(self.test.read_text().replace("result.total", "result.audit"))
        with self.assertRaises(ValueError):
            self.validate(view, note)

    def test_transformation_reaches_review_without_automatic_signoff(self):
        for expr, source in [("convert(result.total).amount", "const convert = n => ({amount:n})"),
                             ("toInvoice(result).amount", "const {toInvoice}=require('./invoice')")]:
            view = self.prepare(expr, source)
            with self.assertRaises(ValueError):
                self.validate(view, self.ok)
            note = self.ok.replace("checked", "traced").replace("totals", "price.test.js:1 | totals")
            self.validate(view, note)
            self.validate(view, note.replace("1.1@1,1.1@2", "1.1@1").replace(".js:1", ".js:2"),
                          note.replace("1.1@1,1.1@2", "1.1@2").replace(".js:1", ".js:3"))
        for key in ("result.total ", "result.order.total", "result.итог"):
            self.assertNotEqual(review.projection(key, "expect(result.audit).toBe(4)", "toBe"), "effect")
        lines = ["expect(", "  result.audit", ").toBe(7)"]
        self.assertEqual(review.projection("result.total", checker.assertion_context(lines, 3), "toBe"), "conflict")
        self.assertFalse(review.linked_trace(["const unrelated = 1", "expect(alias).toBe(7)"], 1,
                                             dict(line=2, matcher="toBe"), "result.total", checker))

    def test_quotes_do_not_turn_urls_into_comments_or_fake_attributes_into_reads(self):
        for literal in ["'https://example.invalid/a'", '"a/*x*/b"', "`https://example.invalid/a`"]:
            for key, value in [("total", "direct"), ("audit", "conflict")]:
                code = f"expect(price(1, {literal}).{key}).toBe(3)"
                self.assertEqual(review.projection("result.total", code, "toBe"), value)

    def test_trace_distinguishes_field_from_alias_or_comment(self):
        item = dict(line=2, matcher="toBe")
        def traced(binding, value="amount"):
            return review.linked_trace([binding, "expect(" + value + ").toBe(4)"], 1, item, "result.total", checker)
        for binding in ["const amount = result.total", "const amount = result['total']",
                        "const {total: amount} = price(1)", "const {total: amount} = await price(1)",
                        "const {total: amount} = result", "const {a, total: amount} = result"]:
            self.assertTrue(traced(binding))
            self.assertFalse(traced(binding, "paid"))
        for binding in ["const amount = result.audit", "const {audit: amount} = result",
                        "const {audit: amount, total} = result", "const info = 'total'", "it('total',()=>{",
                        "const amount = result.audit // total", "const other = result.total"]:
            self.assertFalse(traced(binding), binding)
        self.assertTrue(traced("const convert = n => ({amount:n})", "convert(result.total).amount"))

    def test_main_spec_and_effect_without_returned_object(self):
        main = self.root / "openspec/specs/cost/spec.md"
        main.parent.mkdir(parents=True)
        main.write_text(self.spec.read_text().replace("ADDED Requirements", "Requirements"))
        self.spec.write_text("## ADDED Requirements\n")
        self.contract["observe"] = "send at port"
        view = self.prepare("snapshot")
        self.assertEqual(view["scenarios"]["1.1"]["spec"], "openspec/specs/cost/spec.md")
        self.validate(view, self.ok.replace("result.total", "send at port"))
        del self.failures["1.1@2"]
        with self.assertRaises(ValueError):
            self.prepare("snapshot")

    def test_many_variants_one_scenario_no_lost_ids(self):
        row, failure = self.rows["1.1@1"], self.failures["1.1@1"]
        for n in range(3, 129):
            label, name = "1.1@" + str(n), "cost Price row " + str(n)
            self.rows[label] = dict(row, name=name)
            self.failures[label] = dict(failure, name=name)
            self.props[label] = self.props["1.1@1"]
        view = self.prepare("result.total")
        self.assertEqual(len(view["scenarios"]), 1)
        self.assertEqual(len(view["groups"]), 1)
        self.assertEqual(set(view["cases"]), set(self.props))
        self.validate(view, self.ok.replace("1.1@1,1.1@2", ",".join(self.props)))
        info = dict(key="current", property_checks=view)
        page = review.page(info, "current", "120", "12")
        self.assertIsNone(page["next"])
        self.assertEqual(len(page["property_checks"]["cases"]), 8)
        self.assertEqual(len(page["property_checks"]["groups"][0]["ids"]), 8)
        for args in [("old", "0", "16"), ("current", "0", "0"), ("current", "128", "10")]:
            with self.assertRaises(ValueError):
                review.page(info, *args)
        view = self.prepare("amount")
        lines = [f"property traced | {k} | result.total | price.test.js:1 | alias amount observed" for k in self.props]
        with patch.object(runner, "path_in_module", wraps=runner.path_in_module) as read:
            self.validate(view, *lines)
            self.assertEqual(read.call_count, 1)


class ReviewRoute(unittest.TestCase):
    def example(self, field):
        # Synthetic phases for the workflow only. Real Jest is exercised separately.
        case = proofs.ProofTests()
        self.addCleanup(case.doCleanups)
        start = proofs.ProofTests.start

        def begin(c):
            formula = "sum" if field == "total" else "sum+1"
            (c.root/"add.js").write_text("module.exports=x=>{const sum=x+1;return {total:"+formula+",audit:sum}}")
            (c.root/"add.test.js").write_text(
                "const add=require('./add')\n"
                "describe('add',()=>describe('to',()=>{\n"
                "it.each([['small',1,2],['large',2,3]])('%s',(_,v,n)=>{\n"
                "  const result=add(v)\n"
                "  expect(result." + field + ").toBe(n)\n"
                "})}))\n")
            c.source.write_text(c.source.read_text().split("#### Scenario: 2")[0])
            target = dict(source="add.js", property="add one", before="x+1", after="x-1",
                          observe="result.total", effect="2 to 0 and 3 to 1", variants=["small","large"])
            c.design.write_text(c.design.read_text()+'qa-delivery: {"method":"synthetic package","include":[]}\n')
            c.tasks.write_text("## unit: add\n- [ ] 1 «to» / «1» - `add.test.js` qa-target: "+json.dumps(target)+"\n")
            start(c)

        with patch.object(proofs.ProofTests, "start", begin):
            case.setUp()
        groups = runner.template(case.state())["draft"]["groups"]
        for group in groups:
            group["targets"][0].update(matcher="toBe", line=5)
        run, _ = case.run_batch(groups, combine=True)
        state = case.state()
        Path(state["delivery"]["draft"]).write_text("partial\nCheck the remaining level\nqa-batch: "+run+"\n")
        case.flow.deliver(state, state["delivery"]["key"], case.flow.timing(None))
        info, _ = case.review.prepare(case.root, None)
        self.assertTrue(info["evidence_ok"], info.get("evidence_error"))
        self.assertEqual(len(info["property_checks"]["scenarios"]), 1)
        self.assertEqual(set(info["property_checks"]["cases"]), {"1@1", "1@2"})
        return case, info

    def test_batch_review_cannot_accept_a_different_field(self):
        for field in ("total", "audit"):
            case, info = self.example(field)
            approval = "ok\nindependent: yes\n" + "".join(f"axis {a} | fixture evidence\n" for a in info["axes"])
            draft = Path(info["draft"])
            def submit():
                case.review.submit(case.root, None, False, info["key"], None, "tests")
            draft.write_text(approval + "property checked | 1@1,1@2 | returned smaller value\n")
            with self.assertRaises(ValueError):
                submit()
            draft.write_text(approval + "property checked | 1@1,1@2 | result.total | values became 0 and 1\n")
            if field == "audit":
                with self.assertRaisesRegex(ValueError, "другое поле"):
                    submit()
                self.assertFalse(Path(info["report"]).exists())
            else:
                submit()
                self.assertEqual(case.review.prepare(case.root, None)[0]["mode"], "existing")
                path = next((case.task/"mutation-backup").glob("*/during.json"))
                path.write_bytes(path.read_bytes() + b" ")
                drift = case.review.prepare(case.root, None)[0]
                self.assertFalse(drift["evidence_ok"])
                self.assertNotIn("property_checks", drift)


class Matchers(unittest.TestCase):
    def fixture(self, cls):
        c = cls()
        self.addCleanup(c.doCleanups)
        c.setUp()
        return c

    def test_no_jest_for_inversion_or_uncertain_throw_frame(self):
        c = self.fixture(batches.BatchMode)
        spec, tasks = c.setup_jobs()
        c.version("30.2.0")
        (c.root/"add.test.js").write_text("expect(add).toThrow(TypeError)\nexpect(port).not.toHaveBeenCalled()")
        for group, matcher in zip(spec["groups"], ["toThrow", "toHaveBeenCalled"]):
            group["targets"][0]["matcher"] = matcher
        with patch.object(runner.subprocess, "run", side_effect=AssertionError("unexpected launch")):
            with self.assertRaisesRegex(ValueError, "1 add.test.js:1 inspect.*2 add.test.js:2 inspect"):
                runner.groups(c.root, spec, tasks)

    def test_individual_preview_uses_actual_line_without_writes(self):
        c = self.fixture(proofs.ProofTests)
        state = c.state()
        lines = (c.root/"add.test.js").read_text().splitlines()
        n = next(i for i, t in enumerate(lines, 1) if ".toBe(" in t)
        before = set(c.task.rglob("*"))
        view = runner.individual_plan(state, "1", "add.js", "toBe", n)
        self.assertEqual(view["planned_launches"], 3)
        self.assertEqual(view["check"]["mode"], "individual")
        for pair in [("toBe", 0), ("toBe", None), ("toThrow", n), ("toBe", n+100)]:
            with self.assertRaises(ValueError):
                runner.individual_plan(state, "1", "add.js", *pair)
        self.assertEqual(before, set(c.task.rglob("*")))

    def test_plan_rejects_async_detail_and_split_negation_before_jest(self):
        for modifier, wanted in (("rejects", "toMatchObject"), ("resolves", "toHaveLength"),
                                 ("rejects", "toBeInstanceOf"), ("resolves", "toHaveBeenCalledTimes"), ("not", "toBe")):
            code = ["expect(p)." + modifier, "  ." + wanted + "(5)"]
            self.assertEqual(checker.matcher_route(wanted, checker.assertion_context(code, 2))[0], "inspect")
        for value in ("x", "url('https://example.test')", "'a/*b*/'"):
            self.assertEqual(checker.matcher_route("toBe", "expect("+value+").not /*invert*/ .toBe(5)")[0], "inspect")
            self.assertEqual(checker.matcher_route("toMatchObject", "expect("+value+").rejects.toMatchObject({})")[0],
                             "inspect")
        self.assertEqual(checker.matcher_route("toEqual", "expect(x).toEqual(expect.not.stringMatching('a'))")[0],
                         "batch")
        for name, args in [("toHaveBeenNthCalledWith", "2, {a:5}"), ("toHaveBeenCalledWith", "[1,2]")]:
            self.assertEqual(checker.matcher_route(name, f"expect(send).{name}({args})")[0], "inspect")
        for n in ("2", "i"):
            self.assertEqual(checker.matcher_route("toHaveBeenNthCalledWith",
                             "expect(send).toHaveBeenNthCalledWith(" + n + ",5)")[0], "individual")

    def test_invalid_length_diff_header_or_missing_detail_is_not_proof(self):
        length = ("expect(received).toHaveLength(expected)\n\nExpected length: 2\n"
                  "Received length: 1\nReceived array:  [1]")
        obj = ("expect(received).toMatchObject(expected)\n\n- Expected  - 1\n+ Received  + 1\n\n"
               "  Object {\n-   x: 2\n+   x: 1\n  }")
        many = ("expect(jest.fn()).toHaveBeenNthCalledWith(n, ...expected)\n\nn: 2\n"
                "Expected: 5\nReceived\n       1: 3\n->     2: 4\n\nNumber of calls: 2")
        for individual in (False, True):
            self.assertEqual(checker.exact_detail("toHaveBeenNthCalledWith", many, {}, individual=individual), individual)
            missing = many.replace("->     2: 4\n", "").replace("calls: 2", "calls: 1")
            self.assertEqual(checker.exact_detail("toHaveBeenNthCalledWith", missing, {}, individual=individual), individual)
            self.assertFalse(checker.exact_detail("toHaveBeenNthCalledWith", missing.replace("calls: 1", "calls: 2"),
                                                 {}, individual=individual))
            for name, message, invalid in [
                ("toHaveLength", length, [length.replace("length: 1","length: 02"), length.replace("array:", "arbitrary")]),
                ("toMatchObject", obj, [obj.replace("Expected  - 1","Expected  - 9999"), obj.replace("x: 2", "x: 1")])]:
                self.assertTrue(checker.exact_detail(name, message, {}, individual=individual))
                for wrong in [*invalid, message.splitlines()[0], message.replace(name, "toEqual")]:
                    self.assertFalse(checker.exact_detail(name, wrong, {"name": name, "message": wrong},
                                                          individual=individual))

    def test_rejects_unrelated_or_ambiguous_spy_failures(self):
        c = self.fixture(batches.BatchMode)
        path = c.root / "add.test.js"
        path.write_text("expect(spy).toHaveBeenCalledWith(3)")
        matcher = "toHaveBeenCalledWith"
        target = dict(name="send", ancestors=[], title="send", line=1, matcher=matcher)
        header = "expect(jest.fn()).toHaveBeenCalledWith(...expected)\n\nExpected: 3\nReceived: 2\n\nNumber of calls: 1"
        message = "Error: " + header + f"\n    at send ({path}:1:6)"

        def check(text=message, result=None, **replace):
            row = dict(fullName="send", status="failed", title="send", ancestorTitles=[], location=dict(line=1, column=1),
                       failing=False, invocations=1, failureMessages=[text],
                       failureDetails=[dict(matcherResult=result if result is not None else {"pass":False})])
            row.update(replace)
            report = dict(success=False, wasInterrupted=False, numFailedTests=1, numFailedTestSuites=1, numPassedTests=0,
                          numRuntimeErrorTestSuites=0, numTotalTestSuites=1, numTotalTests=1,
                          testResults=[dict(name=str(path), status="failed", assertionResults=[row])])
            return checker.check_stage(report, path, [target], True)
        self.assertEqual(check(), {"send":matcher})
        self.assertEqual(check(result={"pass":False, "message":header}), {"send":matcher})
        for bad in [message.replace("3\n", "2\n"), message.replace(":1:6", ":2:6"), message.replace("calls: 1","calls: 2"),
                    message.replace(matcher, "toEqual"), message.replace(".toHave", ".not.toHave"),
                    message.replace(str(path), str(path)+"x"), "setup\n"+message]:
            with self.assertRaises(ValueError):
                check(bad)
        with self.assertRaises(ValueError):
            check(message.replace(matcher, "toEqual"), {"name":matcher, "pass":False, "message":header})
        for bad in [{"pass":True}, {"pass":False,"name":"toBe"}, {}, {"pass":False,"message":"other"}]:
            with self.assertRaises(ValueError):
                check(result=bad)
        for bad in [dict(invocations=2), dict(retryReasons=["retry"]), dict(status="pending"),
                    dict(failureMessages=[message,message]), dict(fullName="different")]:
            with self.assertRaises(ValueError):
                check(**bad)
