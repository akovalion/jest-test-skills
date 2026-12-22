"""Verify completed tasks against the actual OpenSpec requirement and individual case."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/qa-explore/scripts/plan_check.py"
spec = importlib.util.spec_from_file_location("plan_check", SCRIPT)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


class PlanUpdate(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.prefix = "openspec/changes/price/"
        self.directory = self.root / self.prefix
        self.delta = self.directory / "specs/nested/cart/spec.md"
        self.delta.parent.mkdir(parents=True)
        self.tasks = self.directory / "tasks.md"
        self.initial = ("## 1. unit: nested/cart\n"
                        "- [x] 1.1 «Price» / «one» - `price.test.js`, verify result\n"
                        "- [x] 1.2 «Price» / «two» - `price.test.js`, verify result\n"
                        "## Setup\n- [x] 2.1 install fixture\n")
        self.body = ("## ADDED Requirements\n### Requirement: Price\nA SHALL double.\n"
                     "#### Scenario: one\n- **GIVEN** customer A\n- **WHEN** input 2\n- **THEN** output 4\n"
                     "#### Scenario: two\n- **WHEN** input 3\n- **THEN** output 6\n")
        self.tasks.write_text(self.initial)
        self.delta.write_text(self.body)
        self.before = json.loads(json.dumps(pc.inventory(self.root)))

    def flagged(self):
        result = pc.changes(self.before, pc.inventory(self.root), self.prefix, False)
        return [label for record in result["new_checked"] for label in record["tasks"]]

    def test_snapshot_preserves_only_policy_lines_in_each_active_change(self):
        policy = 'coverage-policy: {"combined":{"goals":{"lines":95},"baseline":{},"files":["a.js"]}}'
        path = self.directory / "design.md"
        path.write_text("Other notes\n" + policy + "\n## Existing Tests\nPrivate notes")
        for folder in ("other", "archive/old"):
            design = self.directory.parent / folder / "design.md"
            design.parent.mkdir(parents=True)
            design.write_text("No coverage yet")
        full = pc.inventory(self.root)
        light = pc.inventory(self.root, contracts=False)
        self.assertEqual(full["coverage_policies"], {self.prefix + "design.md": policy,
                                                     "openspec/changes/other/design.md": ""})
        self.assertEqual(full["files"], light["files"])
        self.assertFalse(light["coverage_policies"])

    def test_confirmed_oq_allows_only_the_exact_label_to_disappear(self):
        for note in ("Предварительная гипотеза по коду", "Предварительно по факту"):
            self.delta.write_text(self.body.replace("A SHALL", note + ", OQ-001. A SHALL"))
            raw = json.loads(json.dumps(pc.inventory(self.root)))
            self.delta.write_text(self.body)
            for questions in (dict(open=["OQ-001"]), dict(closed=["OQ-002"]),
                              dict(closed=["OQ-001"], pending=True), dict(closed=["OQ-001"], issues=["date"])):
                self.before = pc.confirmed_snapshot(raw, self.prefix, questions)
                self.assertEqual(self.flagged(), ["1.1", "1.2"])
            self.before = pc.confirmed_snapshot(raw, self.prefix, dict(closed=["OQ-001"]))
            self.assertEqual(self.flagged(), [])
            self.assertEqual(pc.changed_contracts(self.before, pc.inventory(self.root), self.prefix), [])
            for token in ("customer A", "input 2", "output 4", "A SHALL double"):
                self.delta.write_text(self.body.replace(token, token + " changed"))
                expected = ["1.1", "1.2"] if token.startswith("A SHALL") else ["1.1"]
                self.assertEqual(self.flagged(), expected)
                self.assertEqual(pc.changed_contracts(self.before, pc.inventory(self.root), self.prefix), expected)
            self.delta.write_text(self.body)
            self.tasks.write_text(self.initial.replace("price.test.js", "changed.test.js", 1))
            self.assertEqual(self.flagged(), ["1.1"])
            self.tasks.write_text(self.initial)

    def test_only_new_empty_standard_proposal_can_resume_with_skip_specs(self):
        meta = self.directory / ".openspec.yaml"
        header = "schema: spec-driven\ncreated: 2026-01-02\n"
        meta.write_text(header)
        self.delta.rename(self.root / "parked.md")
        with_tasks = pc.inventory(self.root)
        self.tasks.rename(self.root / "parked-tasks.md")
        skeleton = pc.inventory(self.root)
        def outside(before, text, resume=True):
            meta.write_text(text)
            diff = pc.changes(before, pc.inventory(self.root), self.prefix, False, resume_proposal=resume)
            return self.prefix + ".openspec.yaml" in diff["outside"]
        allowed = header + "skip_specs: true\n"
        self.assertFalse(outside(skeleton, allowed))
        self.assertTrue(outside(skeleton, allowed, False))
        self.assertTrue(outside(with_tasks, allowed))
        for text in (allowed.replace("01-02", "01-03"), allowed.replace("spec-driven", "other"),
                     allowed + "key: value\n", allowed.replace("true", "false")):
            self.assertTrue(outside(skeleton, text))

    def test_existing_tasks_unchanged_under_single_period_or_other_scenario(self):
        self.assertEqual(pc.inventory(self.root, contracts=False)["files"], self.before["files"])
        self.assertFalse(self.flagged())
        self.tasks.write_text(self.initial.replace("result","result."))
        self.assertFalse(self.flagged())
        self.delta.write_text(self.body+"\n#### Scenario: three\n- **WHEN** 3\n- **THEN** 6\n")
        self.assertFalse(self.flagged())

    def test_only_plain_explanation_spacing_is_ignored(self):
        self.tasks.write_text(self.initial.replace("verify result", "verify   result"))
        self.assertFalse(self.flagged())
        for value in ('"one two"', '`one two`', 'value = 1 2', '«one two»'):
            line = self.initial.replace("verify result", value, 1)
            self.tasks.write_text(line)
            self.before = pc.inventory(self.root)
            self.tasks.write_text(line.replace("one two", "one  two").replace("1 2", "1  2"))
            self.assertEqual(self.flagged(), ["1.1"])

    def test_changed_case_must_be_reopened(self):
        for token in ("customer A","input 2","output 4"):
            with self.subTest(token=token):
                self.delta.write_text(self.body.replace(token, "changed"))
                self.assertEqual(self.flagged(), ["1.1"])
        self.tasks.write_text(self.initial.replace("[x] 1.1","[ ] 1.1"))
        self.assertFalse(self.flagged())
        self.tasks.write_text(self.initial)
        self.delta.write_text(self.body.replace("SHALL double","SHALL decrement"))
        self.assertEqual(self.flagged(), ["1.1","1.2"])

    def test_identity_change_and_new_tick_cannot_hide_behind_description(self):
        for old,new in (("unit","integration"), ("1.1","1.3"), ("one","three"),
                        ("price.test.js","other.test.js"), ("verify result","skip result"),
                        ("install fixture","skip fixture")):
            with self.subTest(old=old):
                self.tasks.write_text(self.initial.replace(old,new,1))
                self.assertTrue(self.flagged())
        self.tasks.write_text(self.initial + "- [x] 2.2 another setup\n")
        self.assertEqual(self.flagged(),["2.2"])

    def test_main_scenarios_and_unrelated_specs(self):
        base = self.root / "openspec/specs/nested/cart/spec.md"
        base.parent.mkdir(parents=True)
        self.delta.rename(base)
        base.write_text(self.body.replace("ADDED ",""))
        (self.directory/".openspec.yaml").write_text("skip_specs: true")
        self.before = pc.inventory(self.root)
        base.write_text(base.read_text().replace("output 6","output 4"))
        self.assertEqual(self.flagged(),["1.2"])

    def test_intervening_edits_after_begin_cannot_be_hidden_by_a_late_update_snapshot(self):
        self.tasks.write_text(self.initial.replace("[x]", "[ ]"))
        start = json.loads(json.dumps(pc.inventory(self.root)))
        self.assertEqual(set(start["contracts"][self.prefix+"tasks.md"]), {"1.1", "1.2"})
        def changed():
            return pc.changed_contracts(start, pc.inventory(self.root), self.prefix)
        self.tasks.write_text(self.initial + "- [x] 2.2 another setup\n")
        self.assertEqual(changed(), [])
        self.tasks.write_text(self.initial.replace("verify result", "explain result"))
        self.assertEqual(changed(), [])
        self.tasks.write_text(self.initial.replace("price.test.js", "next.test.js", 1))
        self.assertEqual(changed(), ["1.1"])
        self.tasks.write_text(self.initial)
        self.delta.write_text(self.body.replace("output 6", "output 4"))
        self.assertEqual(changed(), ["1.2"])
        self.tasks.write_text(self.initial.replace("[x] 1.2", "[ ] 1.2"))
        self.assertEqual(changed(), [])
        start.pop("contracts")
        self.assertEqual(changed(), ["1.1"])

    def test_legacy_snapshot_rejects_reuse_after_unverifiable_change(self):
        with self.assertRaisesRegex(ValueError, "Missing task snapshot"):
            pc.changes(self.before, pc.inventory(self.root, contracts=False), self.prefix, False)
        self.before["version"] = 1
        self.assertFalse(self.flagged())
        self.delta.write_text(self.body.replace("output 4","output 9"))
        with self.assertRaisesRegex(ValueError, "Старый снимок"):
            self.flagged()
