"""Synthetic, fully local mutation proofs. No project execution or installation."""
import importlib.util
import json
from pathlib import Path
import os
import argparse
import time
import unittest
import uuid
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
module = importlib.util.spec_from_file_location('runner', ROOT/'skills/qa-apply/scripts/mutation_runner.py')
runner = importlib.util.module_from_spec(module)
module.loader.exec_module(runner)


def coverage_map(source, total=1, covered=1):
    """Synthetic Istanbul map with one counter of each kind per line."""
    ids = list(map(str, range(total)))
    hits = {k: int(int(k) < covered) for k in ids}
    coords = {k: dict(start=dict(line=int(k) + 1, column=0)) for k in ids}
    return {str(source): dict(statementMap=coords, s=hits, fnMap=coords, f=hits,
                              branchMap={k: dict(locations=[coords[k]]) for k in ids},
                              b={k: [n] for k,n in hits.items()})}


def run_evidence(task, *, refresh=False):
    """Files for routing and hash comparisons only. No simulated Jest result is valid for final."""
    folder = task / "coverage-proof/combined"
    folder.mkdir(parents=True, exist_ok=True)
    paths = dict(unit="unit.json", integration="integration.json", lists=["int-list.json", "unit-list.json"],
                 coverage_dir="coverage-proof")
    root = task.parents[2] / task.parent.name
    unit = "add.test.js" if (root / "add.test.js").exists() else "price.test.js"
    suites = {"unit": str(root / unit), "int": str(root / "flow.test.js")}
    helpers = sorted(str(p) for p in root.glob("case*.test.js"))
    planned = runner.task_map(root / "openspec/changes" / task.name / "tasks.md")
    started = time.time_ns() // 1000000
    source = root / ("add.js" if unit == "add.test.js" else "price.js")
    config = dict(rootDir=str(root), collectCoverage=True, coverageDirectory=str(folder),
                  coverageReporters=["json-summary"])
    metrics = {k:dict(total=1, covered=1, pct=100) for k in ("statements","lines","functions","branches")}
    def suite(level):
        names = [(*r["ancestors"], r["title"]) for r in planned.values() if r["level"] == level]
        cases = [dict(title=x[-1], ancestorTitles=list(x[:-1]), fullName=" ".join(x), status="passed",
                      failing=False, invocations=1, numPassingAsserts=1) for x in names or [(level,)]]
        return dict(name=suites[level], status="passed", assertionResults=cases)
    for path in ([task / n for n in (paths["unit"], paths["integration"], *paths["lists"])] +
                 [folder / n for n in ("config.json", "coverage-summary.json", "run.json")]):
        if refresh or not path.exists():
            if path.name == "config.json":
                value = dict(globalConfig=config, configs=[config])
            if path.name == "coverage-summary.json":
                value = {"total":metrics, str(source):metrics}
            if path.name in paths["lists"]:
                value = [suites[path.stem.split("-")[0]]]
                if path.name == "unit-list.json":
                    value.extend(helpers)
            elif path.name in ("unit.json", "integration.json", "run.json"):
                labels = ("int", "unit") if path.stem == "run" else ("int" if path.stem == "integration" else "unit",)
                rows = [suite(level) for level in labels]
                if "unit" in labels:
                    case = dict(title="value", fullName="value", ancestorTitles=[], status="passed",
                                failing=False, invocations=1, numPassingAsserts=1)
                    rows.extend(dict(name=name, status="passed", assertionResults=[case]) for name in helpers)
                tests = sum(len(row["assertionResults"]) for row in rows)
                value = dict(success=True, wasInterrupted=False, startTime=started, testResults=rows,
                             numPassedTests=tests, numTotalTests=tests,
                             numPassedTestSuites=len(rows), numTotalTestSuites=len(rows))
                if path.name == "run.json":
                    value["coverageMap"] = coverage_map(source)
            path.write_text(json.dumps(value))
    return "qa-runs: " + json.dumps(paths)


def manual_evidence(state, labels=None):
    """Write three synthetic phases per checked scenario and return Apply draft lines."""
    root, task = Path(state["module"]), Path(state["task"])
    begin = Path(state["reports"]["begin"]["path"]).name
    tasks = runner.task_map(Path(state["directory"]) / "tasks.md")
    drafts = []
    for label, row in tasks.items():
        if not row["done"] or (labels is not None and label not in labels):
            continue
        source = next(p for p in root.glob("*.js") if not runner.TEST.search(p.name) and ".config." not in p.name)
        target = root / row["file"]
        lines = target.read_text().splitlines()
        line = next(i for i, value in enumerate(lines, 1) if ".toBe(" in value)
        name = uuid.uuid4().hex
        folder = task / "mutation-individual" / name
        folder.mkdir(parents=True)
        (folder / "source.orig").write_bytes(source.read_bytes())
        (folder / "source.mutant").write_bytes(source.read_bytes() + b"\nthrow Error('fixture')")
        runner.io.journal(task, f"АКТИВНА | I-{name} | {source.name} | {begin} | {state['files_id']}")
        start = time.time_ns() // 1000000
        for i, phase in enumerate(runner.PHASES):
            red = i == 1
            status = "failed" if red else "passed"
            fail = dict(matcherResult={"name":"toBe", "pass":False})
            assertion = dict(fullName=row["name"], status=status, ancestorTitles=row["ancestors"],
                             title=row["title"], location=dict(line=line, column=1), failing=False,
                             invocations=1, numPassingAsserts=int(not red), failureDetails=[fail] if red else [],
                             failureMessages=[f"at expect ({target}:{line}:3)"] if red else [])
            report = dict(success=not red, numFailedTests=int(red), numFailedTestSuites=int(red),
                          numPassedTests=int(not red), startTime=start + i, numRuntimeErrorTestSuites=0,
                          numTotalTestSuites=1, numTotalTests=1, testResults=[dict(name=str(target),
                          status=status, assertionResults=[assertion], endTime=start+i+1)])
            runner.io.put(folder / (phase+".json"), report)
        runner.io.journal(task, f"СНЯТА | I-{name} | {source.name}")
        drafts.append("qa-individual: " + json.dumps(dict(task=label, id=name, source=source.name, line=line,
                      matcher="toBe", codes=[0,1,0], reason="The fixture changed the verified return value")))
    return "\n".join(drafts)


class ProofTests(unittest.TestCase):
    """Use real plan and start transactions, synthetic Jest phases and temporary files."""

    def setUp(self):
        import test_batch_mode as bm
        self.b = bm.BatchMode()
        self.b.setUp()
        self.addCleanup(self.b.doCleanups)
        self.root = self.b.root
        self.spec, _ = self.b.setup_jobs()
        (self.root/"flow.test.js").write_text("test('int', () => expect(add(1)).toBe(2))")
        self.spec.update(adapter="native")
        self.b.patch(mock.patch.dict(os.environ, QA_WORK_ROOT=str(self.b.home / "work")))
        self.d = self.root / "openspec/changes/check"
        (self.d / "specs/add").mkdir(parents=True)
        self.source = self.d / "specs/add/spec.md"
        self.source.write_text("## ADDED Requirements\n### Requirement: to\nThe operator SHALL add one.\n" +
            "".join(f"#### Scenario: {i}\n- **WHEN** add {i}\n- **THEN** return {i+1}\n" for i in (1, 2)))
        (self.d / "proposal.md").write_text("## Impact\nadd")
        self.design = self.d / "design.md"
        self.design.write_text('## Existing Tests\nCheck both in add.test.js\n'
            'coverage-policy: {"combined":{"files":["add.js"],"goals":{"lines":95},"baseline":{}}}\n')
        self.tasks = self.d / "tasks.md"
        self.tasks.write_text("## unit: add\n" + "".join(
            f"- [ ] {i} «to» / «{i}» - `add.test.js`\n" for i in (1, 2)) + "## Setup\n- [x] 3 Helper\n")
        self.flow = runner.handoff.helper("qa-explore/scripts/workflow.py")
        self.review = runner.handoff.helper("test-review/scripts/review_scope.py")
        self.task = Path(self.state()["task"])
        self.task.mkdir(parents=True)
        self.start()

    def state(self):
        return runner.handoff.inspect(self.root)

    def start(self):
        info, _ = self.review.prepare(self.root, None)
        Path(info["draft"]).write_text("ok\nindependent: yes\n" + "\n".join(
            "axis " + name + " | fixture evidence" for name in info["axes"]))
        self.review.submit(self.root, None, False, info["key"], None)
        name = Path(self.state()["next"]["begin"]).name
        (self.task / ("draft-"+name)).write_text("started\nFixture only")
        self.flow.publish(self.root, None, "begin", name, self.flow.timing(None))
        self.spec["plan_id"] = self.state()["plan_id"]

    def update(self, path, text):
        snap = self.task / "before.json"
        runner.io.put(snap, runner.pc.inventory(self.root, contracts=True))
        path.write_text(text)
        now = {}
        state = runner.handoff.inspect(self.root, capture_snapshot=now)
        result = self.flow.plan(state, "update", self.flow.timing(None), now, snap)
        self.assertEqual(result["status"], "ok", result)
        self.start()

    def run_batch(self, groups, *, fail=False, **options):
        state = self.state()
        spec = dict(self.spec, groups=groups, **options)
        (self.task / "mutation-plan.json").write_text(json.dumps(spec))
        batch = runner.prepare(state, spec, False)
        args = argparse.Namespace(execute=batch["preview"], fresh=False, timeout=1, progress=False, accept=True)
        calls = []
        job = batch["jobs"][0]
        effect = OSError("no reporter") if fail else self.b.phase_process(job, calls)
        with mock.patch.object(runner.io, "timed_process", side_effect=effect), \
                mock.patch.object(runner, "verify_group", wraps=runner.verify_group) as verify, \
                mock.patch.object(runner, "groups", side_effect=AssertionError("rebuilding jobs")):
            result = runner.execute(state, spec, batch, args)
            self.assertEqual(verify.call_count, len(batch["jobs"]))
        run = Path(result["assessment"]).parent
        runner.io.put(run / "assessment.json", {t["task"]:dict(verified=True,reason="Changed return value at target")
            for j in batch["jobs"] for t in j["targets"]})
        runner.assess(state, run, args)
        return run.name, len(calls)

    def draft(self, body):
        st = self.state()
        path = Path(st["delivery"]["draft"])
        path.write_text("done\nFixture only\n" + body)
        st["reports"]["apply"] = dict(path=str(path))
        return st

    def mark(self):
        self.tasks.write_text(self.tasks.read_text().replace("[ ]", "[x]"))

    def test_all_cached_accepted_batch_is_read_only_without_receipt_replay(self):
        first, second = self.spec["groups"]
        self.run_batch([second])
        rid, _ = self.run_batch([first, second])
        st = self.state()
        journal = self.task / "mutations.md"
        previous = journal.read_bytes()
        runs = set((self.task / "mutation-runs").iterdir())
        with mock.patch.object(runner, "verify_group", wraps=runner.verify_group) as check, \
                mock.patch.object(runner.pc, "inventory", wraps=runner.pc.inventory) as inventory, \
                mock.patch.object(runner.io, "runtime", wraps=runner.io.runtime) as runtime:
            batch = runner.prepare(st, self.spec, False)
            view = runner.overview(batch)
            self.assertEqual((view.get("existing_run"), view["planned_launches"]), (rid, 0))
            result = runner.execute(st, self.spec, batch, argparse.Namespace(execute=view["preview"]))
            self.assertEqual((result["status"], result["run"], result["launches"]), ("existing", rid, 0))
            self.assertEqual((check.call_count, inventory.call_count, runtime.call_count), (2, 1, 1))
        self.assertEqual(journal.read_bytes(), previous)
        self.assertEqual(set((self.task / "mutation-runs").iterdir()), runs)
        for spec in (dict(self.spec, groups=[second, first]), dict(self.spec, combine=False)):
            self.assertEqual(runner.prepare(st, spec, False)["existing_run"], rid)
        self.assertFalse(runner.prepare(st, self.spec, True).get("existing_run"))
        (self.task / "mutation-runs" / rid / "assessment.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "assessment"):
            runner.prepare(st, self.spec, False)

    def test_cache_hit_after_focus_cannot_create_new_apply_or_full_review(self):
        test = self.root / "add.test.js"
        test.write_text("const add = require('./add')\ndescribe('add',()=>describe('to',()=>{\n"
                        "test('1',()=>expect(add(1)).toBe(2))\ntest('2',()=>expect(add(2)).toBe(3))\n}))\n")
        groups = [dict(g, reuse="isolated-unit", targets=[dict(g["targets"][0], line=i+3)])
                  for i, g in enumerate(self.spec["groups"])]
        self.run_batch(groups[1:])

        def deliver(run, *, refresh=False):
            state = self.state()
            body = "done\nChecks\nqa-batch: " + run + "\n" + run_evidence(self.task, refresh=refresh)
            Path(state["delivery"]["draft"]).write_text(body)
            return self.flow.deliver(state, state["delivery"]["key"], self.flow.timing(None))

        for mode, origin in [("full", "initial"), ("focus", "repeat")]:
            if mode == "focus":
                test.write_text(test.read_text().replace("add(1)", "add( 1 )"))
            rid, count = self.run_batch(groups)
            self.assertEqual(count, 3)
            self.assertEqual(deliver(rid, refresh=True)["route"]["action"], "review-tests")
            info, _ = self.review.prepare(self.root, None)
            self.assertEqual(info["mode"], mode)
            rows = ["changes", "independent: yes", f"open T1 {origin} test_fixes | incorrect test data"]
            if mode == "focus":
                rows.append("scope local | isolated correction")
            Path(info["draft"]).write_text("\n".join(rows + [f"axis {a} | fixture evidence" for a in info["axes"]]))
            self.review.submit(self.root, None, False, info["key"], None, "tests")
        state = self.state()
        spec = dict(self.spec, groups=groups)
        batch = runner.prepare(state, spec, False)
        self.assertEqual(runner.overview(batch)["existing_run"], rid)
        with mock.patch.object(runner.io, "timed_process", side_effect=AssertionError("unexpected Jest")):
            result = runner.execute(state, spec, batch, argparse.Namespace(execute=batch["preview"]))
        self.assertEqual(result["run"], rid)
        with self.assertRaisesRegex(ValueError, "No new evidence"):
            deliver(result["run"])
        info, _ = self.review.prepare(self.root, None)
        self.assertEqual((info["mode"], info["pending"]), ("existing", ["T1"]))
        self.assertEqual(len(list(self.task.glob("????-apply-*.md"))), 2)

    def test_config_ending_like_a_test_is_never_an_independent_sibling(self):
        config = self.root / "jest.unit.test.js"
        config.write_text("module.exports = {}")
        self.b.scripts["test:unit"] = "jest --config jest.unit.test.js"
        self.b.package()
        groups = [dict(self.spec["groups"][0], reuse="isolated-unit")]
        self.run_batch(groups)
        spec = dict(self.spec, groups=groups)
        self.assertTrue(runner.prepare(self.state(), spec, False)["reuse"][0])
        config.write_text("module.exports = {moduleNameMapper:{add: 'stable.js'}}")
        self.assertFalse(runner.prepare(self.state(), spec, False)["reuse"][0])

    def test_manual_uses_same_source_rules(self):
        self.mark()
        path = (self.root / "add.js").rename(self.root / "configureDiscount.js")
        proof = runner.verified_targets(self.draft(manual_evidence(self.state())), strict=True)
        self.assertEqual(proof["manual"], ["1", "2"])
        path.rename(self.root / "config.js")
        with self.assertRaisesRegex(ValueError, "implementation source"):
            runner.verified_targets(self.draft(manual_evidence(self.state())), strict=True)

    def test_isolated_edit_keeps_only_the_independent_sibling_and_rechecks_raw_proofs(self):
        test = self.root / "add.test.js"
        initial = ("const add = require('./add')\ndescribe('add',()=>describe('to',()=>{\n"
                   "test('1',()=>expect(add(1)).toBe(2))\ntest('2',()=>expect(add(2)).toBe(3))\n}))\n")
        test.write_text(initial)
        first, second = [dict(g, reuse="isolated-unit", targets=[dict(g["targets"][0], line=i+3)])
                         for i, g in enumerate(self.spec["groups"])]
        spec = dict(self.spec, groups=[first, second])
        self.run_batch([second])
        self.run_batch([first, second])

        def cached(fresh=False):
            batch = runner.prepare(self.state(), spec, fresh)
            return [bool(item) for item in batch["reuse"]]

        self.assertEqual(cached(), [True, True])
        (self.root / "other.test.js").write_text("test('other',()=>{})")
        self.assertEqual(cached(), [True, True])
        altered = initial.replace("add(1)", "add( 1 )")
        test.write_text(altered)
        self.assertEqual(cached(), [False, True])
        self.assertEqual(cached(True), [False, False])
        batch = runner.prepare(self.state(), spec, False)
        self.assertEqual(runner.overview(batch)["planned_launches"], 3)
        test.write_text(altered.replace("add(2)", "add( 2 )"))
        with self.assertRaisesRegex(ValueError, "changed"):
            runner.recheck(self.state(), batch["jobs"][1], batch["reuse"][1])
        for edit in [altered.replace("require('./add')", "require('./new')"),
                     altered.replace("'1'", "'another'"), altered + "afterEach(reset)\n",
                     altered.replace("add( 1 )", "jest.fn()"), altered.replace("add( 1 )", "add(1 + )"),
                     altered + "test.each(values)('x', check)\n"]:
            test.write_text(edit)
            self.assertEqual(cached(), [False, False])
        test.write_text(altered)
        rid, launches = self.run_batch([first, second])
        self.assertEqual(launches, 3)
        self.mark()
        state = self.draft("qa-batch: " + rid)
        self.assertEqual(runner.verified_targets(state, strict=True)["targets"], ["1", "2"])
        folder = self.task / "mutation-backup" / batch["reuse"][1]["id"]
        (folder / "during.json").write_text("{}")
        with self.assertRaises(ValueError):
            runner.verified_targets(state, strict=True)

    def test_partial_batch_with_unverified_targets_cannot_pass_even_after_checkboxes(self):
        rid, _ = self.run_batch(self.spec["groups"][:1])
        self.mark()
        state = self.draft("qa-batch: " + rid)
        for strict in (False, True):
            with self.assertRaisesRegex(ValueError, "targets: 2"):
                runner.verified_targets(state, strict=strict)
        with self.assertRaisesRegex(ValueError, "targets: 2"):
            self.flow.deliver(state, state["delivery"]["key"], self.flow.timing(None))

    def test_mixed_delivery_and_manual_claims_bound_to_one_target_and_journal(self):
        rid, _ = self.run_batch(self.spec["groups"][:1])
        self.mark()
        manual = manual_evidence(self.state(), {"2"})
        state = self.draft("qa-batch: " + rid + "\n" + manual)
        with mock.patch.object(runner.io, "runtime", wraps=runner.io.runtime) as runtime:
            proof = runner.verified_targets(state, strict=True)
            self.assertEqual(runtime.call_count, 1)
        self.assertEqual((proof["mode"], proof["manual"], proof["targets"]), ("mixed", ["2"], ["1", "2"]))
        self.assertEqual(proof,runner.verified_targets(state))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            runner.verified_targets(self.draft("qa-batch: " + rid + "\n" + manual + "\n" + manual))
        self.draft("qa-batch: " + rid + "\n" + manual)
        next(self.task.glob("mutation-individual/*/during.json")).write_text("{}")
        with self.assertRaises(ValueError):
            runner.verified_targets(state)

    def test_failed_attempt_can_fall_back_to_individual_or_mixed_without_dropping_scope(self):
        with self.assertRaisesRegex(OSError, "no reporter"):
            self.run_batch(self.spec["groups"], fail=True)
        self.mark()
        manual = manual_evidence(self.state())
        self.assertEqual(runner.verified_targets(self.draft(manual))["mode"], "manual-review-required")
        with self.assertRaisesRegex(ValueError, "did not complete"):
            runner.verified_targets(self.draft(manual.splitlines()[1]))
        rid, _ = self.run_batch(self.spec["groups"][:1], individual=["2"])
        with self.assertRaisesRegex(ValueError, "Missing individual"):
            runner.verified_targets(self.draft("qa-batch: " + rid))
        mixed = self.draft("qa-batch: " + rid + "\n" + manual.splitlines()[1])
        self.assertEqual(runner.verified_targets(mixed, strict=True)["mode"], "mixed")

    def test_manual_rejects_stale_reports_missing_copies_and_old_journal(self):
        self.mark()
        state = self.draft(manual_evidence(self.state()))
        path = next(self.task.glob("mutation-individual/*/before.json"))
        row = runner.io.load(path)
        path.write_text(json.dumps(dict(row,startTime=1)))
        with self.assertRaisesRegex(ValueError, "устарел"):
            runner.verified_targets(state)
        path.write_text(json.dumps(row))
        (path.parent / "source.orig").write_bytes(b"other version")
        with self.assertRaisesRegex(ValueError, "Исходник"):
            runner.verified_targets(state)
        with self.assertRaisesRegex(ValueError, "targets: 1, 2"):
            runner.verified_targets(self.draft(""))

    def test_jest_unnamed_call_count_needs_exact_failure_and_source_location(self):
        test = self.root / "count.test.js"
        test.write_text("test('count', () => expect(save).toHaveBeenCalledTimes(0))")
        target = dict(name="count", title="count", ancestors=[], line=1, matcher="toHaveBeenCalledTimes")
        header = ("expect(jest.fn()).toHaveBeenCalledTimes(expected)\n\n"
                  "Expected number of calls: 0\nReceived number of calls: 1")
        frame = f"\n    at Object.<anonymous> ({test}:1:25)"
        def verify(individual, message, result):
            case = dict(fullName="count", status="failed", title="count", ancestorTitles=[],
                        location=dict(line=1, column=1), failing=False, invocations=1, retryReasons=[],
                        failureDetails=[dict(matcherResult=result)], failureMessages=[message])
            data = dict(success=False, numFailedTests=1, numFailedTestSuites=1, numPassedTests=0,
                        numTotalTestSuites=1, numTotalTests=1, numRuntimeErrorTestSuites=0,
                        testResults=[dict(name=str(test), status="failed", assertionResults=[case])])
            return runner.checker.check_stage(data, test, [target], True, individual=individual)
        error = "Error: " + header + frame
        for individual in (False, True):
            for red in ({"pass": False}, {"pass": False, "message": header},
                        {"pass": False, "name": target["matcher"]}):
                self.assertEqual(verify(individual, error, red), {"count": "toHaveBeenCalledTimes"})
                for invalid in (error.replace(":1:25", ":2:25"), error.replace("Times", "With"),
                                error.replace(".toHave", ".not.toHave"), error.replace("calls: 1", "calls: 0"),
                                "setup failed\n" + error, frame):
                    with self.assertRaises(ValueError):
                        verify(individual, invalid, red)
            for bad in ({"pass": True}, {}, {"name": "toBe", "pass": False},
                        {"pass": False, "message": "different assertion"}):
                with self.assertRaises(ValueError):
                    verify(individual, error, bad)

    def test_individual_unnamed_matcher_needs_the_expected_header_and_frame(self):
        self.mark()
        state = self.draft(manual_evidence(self.state()))
        path = next(self.task.glob("mutation-individual/*/during.json"))
        row = runner.io.load(path)
        red = row["testResults"][0]["assertionResults"][0]
        red["failureDetails"][0]["matcherResult"].pop("name")
        frame = red["failureMessages"][0]
        red["failureMessages"] = ["expect(received).toBe(expected)\n" + frame]
        path.write_text(json.dumps(row))
        self.assertEqual(runner.verified_targets(state)["targets"], ["1", "2"])
        for message in (frame, "expect(received).toEqual(expected)\n" + frame,
                        "expect(received).toBe(expected)\n" + frame.replace(":3)", ":1:3)")):
            red["failureMessages"] = [message]
            path.write_text(json.dumps(row))
            with self.assertRaises(ValueError):
                runner.verified_targets(state)

    def test_later_failed_attempt_invalidates_earlier_manual_observations(self):
        self.mark()
        state = self.draft(manual_evidence(self.state()))
        begin = Path(state["reports"]["begin"]["path"]).name
        runner.io.journal(self.task, f"QM-START | {begin} | {'f'*32} | 1,2")
        with self.assertRaisesRegex(ValueError, "later batch"):
            runner.verified_targets(state, strict=True)

    def test_never_refreshes_only_the_disputed_group_and_reaccepts_all_targets(self):
        first, second = self.spec["groups"]
        self.run_batch([second])
        self.run_batch([first, second])
        state = self.state()
        original = runner.prepare(state, self.spec, False)
        self.assertTrue(all(original["reuse"]))
        self.assertEqual(runner.overview(runner.prepare(state, self.spec, True))["planned_launches"], 6)
        groups = [dict(first, reuse="never"), second]
        preview = runner.prepare(state, dict(self.spec, groups=groups), False)
        self.assertEqual(preview["reuse"], [None, original["reuse"][1]])
        self.assertEqual(runner.overview(preview)["planned_launches"], 3)
        with mock.patch.object(runner.io, "journal", wraps=runner.io.journal) as journal:
            rid, calls = self.run_batch(groups)
        self.assertEqual(calls, 3)
        writes = [call.args[1] for call in journal.call_args_list if "QM-TRY | " in call.args[1]]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("QM-START | "))
        self.assertEqual(writes[0].splitlines()[1:], ["QM-TRY | " + preview["jobs"][0]["key"] + " | 1"])
        proof = runner.verified_targets(self.draft("qa-batch: " + rid), strict=True)
        self.assertEqual(proof["targets"], ["1", "2"])
        self.assertEqual(runner.prepare(self.state(), self.spec, False)["reuse"], preview["reuse"])

    def test_never_revokes_before_first_group_even_if_run_stops(self):
        first, second = self.spec["groups"]
        second = dict(second, reuse="isolated-unit")
        self.run_batch([second])
        rid, _ = self.run_batch([first, second])
        original = dict(self.spec, groups=[first, second])
        old = runner.prepare(self.state(), original, False)["reuse"]
        self.assertTrue(all(old))
        groups = [dict(first, reuse="never"), second]
        with mock.patch.object(runner, "check_route", side_effect=ValueError("route changed")):
            with self.assertRaisesRegex(ValueError, "route changed"):
                self.run_batch(groups)
        with self.assertRaisesRegex(ValueError, "did not complete"):
            runner.verified_targets(self.draft("qa-batch: " + rid), strict=True)
        self.assertEqual(runner.prepare(self.state(), original, False)["reuse"], [None, old[1]])
        with self.assertRaisesRegex(OSError, "no reporter"):
            self.run_batch(groups, fail=True)
        self.assertEqual(runner.prepare(self.state(), original, False)["reuse"], [None, old[1]])

    def test_never_refreshes_the_entire_merged_group_once(self):
        self.run_batch(self.spec["groups"], combine=True)
        groups = [dict(g, reuse="never") for g in self.spec["groups"]]
        split = dict(self.spec, groups=[groups[0], self.spec["groups"][1]], combine=True)
        self.assertEqual(runner.overview(runner.prepare(self.state(), split, False))["planned_launches"], 6)
        preview = runner.prepare(self.state(), dict(self.spec, groups=groups, combine=True), False)
        self.assertEqual(runner.overview(preview)["planned_launches"], 3)
        rid, calls = self.run_batch(groups, combine=True)
        self.assertEqual(calls, 3)
        self.assertEqual(runner.verified_targets(self.draft("qa-batch: " + rid), strict=True)["targets"], ["1", "2"])
        entries = (self.task / "mutations.md").read_text().split("QM-START | ")[-1].splitlines()
        self.assertEqual([s for s in entries if s.startswith("QM-TRY | ")],
                         ["QM-TRY | " + preview["jobs"][0]["key"] + " | 1,2"])
        self.assertEqual(runner.prepare(self.state(), dict(self.spec, combine=True), False)["reuse"], [None])

    def test_integration_still_requires_never(self):
        tasks = {n: dict(row, level="int") for n, row in runner.task_map(self.tasks).items()}
        groups = [dict(g, reuse="never") for g in self.spec["groups"]]
        self.assertEqual(len(runner.groups(self.root, dict(self.spec, groups=groups), tasks)), 2)
        for reuse in ("exact", "isolated-unit"):
            with self.subTest(reuse=reuse), self.assertRaisesRegex(ValueError, "Always rerun integration"):
                runner.groups(self.root, dict(self.spec, groups=[dict(groups[0], reuse=reuse)]), tasks)

    def test_unit_cache_only_transfers_on_explicit_editorial_rebinding(self):
        groups = self.spec["groups"]
        rid, calls = self.run_batch(groups, combine=True)
        self.assertEqual(calls, 3)
        self.update(self.design, self.design.read_text()+"\n## Editorial note\nFixed spelling.\n")
        self.assertEqual(runner.prepare(self.state(),dict(self.spec,combine=True),False)["reuse"],[None])
        changed = dict(self.spec, combine=True, editorial_from=rid, groups=[dict(g, reuse="never") for g in groups])
        with self.assertRaisesRegex(ValueError, "Editorial"):
            runner.prepare(self.state(), changed, False)
        next_id, calls = self.run_batch(groups, combine=True, editorial_from=rid)
        self.assertEqual(calls, 0)
        proof = runner.verified_targets(self.draft("qa-batch: " + next_id), strict=True)
        self.assertEqual(proof["targets"], ["1","2"])
        (self.root / "add.js").write_text("module.exports = x => x+1 // changed")
        with self.assertRaisesRegex(ValueError, "Editorial"):
            runner.prepare(self.state(),dict(self.spec,combine=True,editorial_from=rid),False)

    def test_editorial_reuse_checks_original_start_and_test_time(self):
        begin = Path(self.state()["reports"]["begin"]["path"])
        rid, _ = self.run_batch(self.spec["groups"], combine=True)
        first = runner.io.load(next(self.task.glob("mutation-backup/*/before.json")))["startTime"]
        self.update(self.design, self.design.read_text()+"\n## Editorial note\nFixed spelling.\n")
        spec = dict(self.spec, combine=True, editorial_from=rid)
        later = (first + 1000) * 1_000_000
        os.utime(self.state()["reports"]["begin"]["path"], ns=(later, later))
        self.assertIsNotNone(runner.prepare(self.state(), spec, False)["reuse"][0])
        for path in (begin, self.root / "add.test.js"):
            with self.subTest(path=path.name):
                original = path.stat()
                try:
                    os.utime(path, ns=(later, later))
                    self.assertEqual(runner.prepare(self.state(), spec, False)["reuse"], [None])
                finally:
                    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
