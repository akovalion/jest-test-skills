"""Offline plan checks with the installed runner and Verify parsers."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "skills/qa-explore/scripts/plan_lint.py"
spec = importlib.util.spec_from_file_location("plan_lint", SCRIPT)
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)
POLICY = 'coverage-policy: {"combined":{"files":["price.js"],"goals":{"lines":80},"baseline":{}}}\n'
DESIGN = POLICY + "## Existing Tests\nСтарых проверок не найдено в src и test.\n"
HEADER = "## 1. Модульные тесты: shop/price\n"
MAIN = "## Requirements\n"
ADDED = "## ADDED Requirements\n"


def requirement(rule, *scenarios):
    return f"### Requirement: {rule}\nСистема SHALL вернуть итог.\n" + "".join(
        f"#### Scenario: {name}\n- **WHEN** сумма 1\n- **THEN** итог 1\n" for name in scenarios)


def task(number, name, rule="Price", file="src/price.test.ts"):
    return f"- [ ] {number} «{rule}» / «{name}» - `{file}`, проверка и мутация\n"


def put(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


class CoveragePolicy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, QA_WORK_ROOT=str(home / "reports"))
        env.start()
        self.addCleanup(env.stop)
        self.root = home / "module"
        folder = self.root / "openspec/changes/price"
        self.design = folder / "design.md"
        self.original = DESIGN.replace("80", "95")
        put(self.root / "price.js", "module.exports = x => x*2")
        put(self.root / "cost.js", "module.exports = x => x")
        put(self.design, self.original)
        put(folder / "proposal.md", "## Impact\nshop/price")
        put(folder / "tasks.md", HEADER + task("1.1", "one"))
        put(folder / "specs/shop/price/spec.md", ADDED + requirement("Price", "one"))
        self.review = lint.handoff.helper("test-review/scripts/review_scope.py")
        self.flow = lint.handoff.helper("qa-explore/scripts/workflow.py")
        self.task = Path(self.state()["task"])
        self.task.mkdir(parents=True)

    def state(self):
        return lint.handoff.inspect(self.root)

    def snapshot(self):
        path = self.task / "before-update.json"
        put(path, json.dumps(lint.handoff.pc.inventory(self.root)))
        return path

    def update(self, path):
        return self.flow.plan(self.state(), "update", {}, lint.handoff.pc.inventory(self.root), path)

    def preview(self):
        return self.review.prepare(self.root, None, expect="plan")[0]

    def submit(self, info, *extra, result="ok"):
        rows = [result, "independent: yes"] + [f"axis {a} | checked source" for a in info["axes"]]
        put(Path(info["draft"]), "\n".join(rows + list(extra)))
        return self.review.submit(self.root, None, False, info["key"], None, "plan")

    def decision(self, changes, **fields):
        row = dict(changes=changes, source="Owner CR 123", reason="Contract changed")
        row.update(fields)
        return "coverage-decision: " + json.dumps(row) + "\n"

    def test_update_reuses_initial_history_but_rechecks_before_recording(self):
        self.submit(self.preview(), "open P1 initial plan_fixes | clarify source", result="changes")
        before = self.snapshot()
        for lowered in (False, True):
            put(self.design, (self.original.replace("95", "70") if lowered else self.original) + "\n## Details\n")
            command = ["workflow.py", "--plan", "update", "--snapshot", str(before)]
            with patch.object(lint.handoff, "reports", wraps=lint.handoff.reports) as scans, \
                    patch.object(Path, "cwd", return_value=self.root), patch.object(sys, "argv", command), \
                    patch("builtins.print") as reply:
                status = self.flow.main()
            result = json.loads(reply.call_args[0][0])
            self.assertEqual(scans.call_count, 1 if lowered else 2)
            self.assertEqual(status, int(lowered))
            if lowered:
                self.assertEqual(result["coverage_changes"]["combined.goals.lines"], [95, 70])
            else:
                self.assertEqual(result["route"]["action"], "review-plan")

    def test_stricter_limits_additions_and_order_are_safe(self):
        before = self.snapshot()
        put(self.design, self.original.replace("95", '96,"branches":90')
            .replace('"price.js"', '"price.js","cost.js"'))
        stronger = self.update(before)
        self.assertEqual(stronger["status"], "ok", stronger)
        self.assertEqual(stronger["coverage_changes"]["combined.goals.lines"], [95, 96])
        self.assertNotIn("coverage_decision", stronger)
        before = self.snapshot()
        put(self.design, self.design.read_text().replace('"price.js","cost.js"', '"cost.js","price.js"'))
        self.assertNotIn("coverage_changes", self.update(before))
        old = dict(unit=dict(files=["a"], goals={}, baseline={"lines": -5}),
                   integration=dict(files=["b"], goals={"lines": 80}, baseline={}))
        for new, needs_decision in ((-1, False), (-6, True), (90, True), (None, True)):
            changed = dict(old, unit=dict(old["unit"], baseline={} if new is None else {"lines": new}))
            self.assertEqual(lint.policy_diff(old, changed), ({"unit.baseline.lines": [-5, new]}, needs_decision))

    def test_pre_edit_policy_and_the_same_decision_reach_independent_review(self):
        before = self.snapshot()
        changes = {"combined.goals.lines": [95, 1]}
        lowered = self.original.replace("95", "1")
        for decision in ("", self.decision(changes, source=" "), self.decision(changes, reason=" "),
                         self.decision(changes, source="TBD"), self.decision(changes, reason="уточнить"),
                         self.decision({"combined.goals.lines": [95, 90]}), self.decision(changes) * 2):
            put(self.design, lowered + decision)
            result = self.update(before)
            self.assertEqual(result["status"], "changes", result)
            self.assertEqual(result["coverage_changes"], changes)
        self.assertFalse((self.task / "stage-times").exists())
        put(self.design, lowered + self.decision(changes))
        valid = self.update(before)
        self.assertEqual(valid["status"], "ok", valid)
        info = self.preview()
        self.assertEqual(info["plan_check"]["coverage_decision"], valid["coverage_decision"])
        token = valid["coverage_decision"]["id"]
        for rows in ([], ["coverage checked | bad | checked owner CR 123"]):
            with self.assertRaisesRegex(ValueError, "coverage checked"):
                self.submit(info, *rows)
        self.submit(info, f"coverage checked | {token} | checked owner CR 123")
        self.assertEqual(self.preview()["mode"], "existing")
        put(self.design, lowered + "\n## Further clarification\n")
        self.assertNotIn("coverage_decision", self.update(self.snapshot()))

    def test_repeated_updates_before_first_review_keep_original_after_rejection(self):
        self.check_early_update(False)

    def test_repeated_updates_before_first_review_keep_original_after_pending_decision(self):
        self.check_early_update(True)

    def check_early_update(self, with_decision):
        before = self.snapshot()
        changes = {"combined.goals.lines": [95, 70]}
        lowered = self.original.replace("95", "70")
        put(self.design, lowered + (self.decision(changes) if with_decision else ""))
        self.assertEqual(self.update(before)["status"], "ok" if with_decision else "changes")
        before = self.snapshot()
        put(self.design, lowered + "\n## Explanation\n")
        blocked = self.update(before)
        self.assertEqual((blocked["status"], blocked["coverage_changes"]), ("changes", changes))
        with self.assertRaisesRegex(ValueError, "coverage-decision"):
            self.submit(self.preview())
        put(self.design, lowered + self.decision(changes))
        self.assertEqual(self.update(before)["status"], "ok")
        info = self.preview()
        token = info["plan_check"]["coverage_decision"]["id"]
        self.submit(info, f"coverage checked | {token} | checked CR 123")
        self.assertEqual(self.preview()["mode"], "existing")
        self.assertNotIn("coverage_changes", self.update(self.snapshot()))

    def test_unapproved_reduction_cannot_be_forgotten_by_a_second_fix(self):
        self.submit(self.preview(), "open P1 initial plan_fixes | clarify source", result="changes")
        before = self.snapshot()
        changes = {"combined.goals.lines": [95, 70]}
        lowered = self.original.replace("95", "70")
        put(self.design, lowered + self.decision(changes))
        self.assertEqual(self.update(before)["status"], "ok")
        self.submit(self.preview(), "open P1 repeat plan_fixes | clarify source", result="changes")
        before = self.snapshot()
        put(self.design, lowered + "\n## Explanation\n")
        self.assertEqual(self.update(before)["coverage_changes"], changes)
        info = self.preview()
        self.assertEqual(info["plan_check"]["status"], "changes")
        with self.assertRaisesRegex(ValueError, "coverage-decision"):
            self.submit(info, "closed P1 | supplied")
        put(self.design, lowered + self.decision(changes) + "\n## Explanation\n")
        info = self.preview()
        token = info["plan_check"]["coverage_decision"]["id"]
        self.submit(info, "closed P1 | supplied", f"coverage checked | {token} | checked CR 123")
        self.assertEqual(self.preview()["mode"], "existing")

    def test_approval_beats_a_late_snapshot_and_intervening_changes_verdict(self):
        approved = self.submit(self.preview())["report"]
        put(self.design, self.original.replace("95", "1"))
        path = self.snapshot()
        info = self.preview()
        self.assertEqual(info["plan_check"]["status"], "changes")
        with self.assertRaisesRegex(ValueError, "coverage-decision"):
            self.submit(info)
        self.submit(info, "open P1 regression plan_fixes | decreased target", result="changes")
        result = self.update(path)
        self.assertEqual(result["status"], "changes")
        self.assertEqual(result["coverage_from"], Path(approved).name)
        self.assertEqual(result["coverage_changes"], {"combined.goals.lines": [95, 1]})
        put(self.design, self.original)
        self.assertEqual(self.update(path)["status"], "ok")

    def test_apply_cannot_mask_loss_of_metrics_files_and_scope(self):
        put(self.design, self.original.replace('"price.js"', '"price.js","cost.js"')
            .replace('"baseline":{}', '"baseline":{"branches":90}'))
        self.submit(self.preview())
        name = Path(self.state()["next"]["begin"]).name
        put(self.task / ("draft-" + name), "started\nConfirmed scope")
        self.flow.publish(self.root, None, "begin", name, self.flow.timing(None))
        put(self.design, self.original.replace('"lines":95', ""))
        before = self.snapshot()
        result = self.update(before)
        self.assertEqual(result["status"], "changes", result)
        self.assertEqual(result["coverage_changes"], {
            "combined.files": [["cost.js", "price.js"], ["price.js"]],
            "combined.goals.lines": [95, None], "combined.baseline.branches": [90, None]})
        self.assertTrue(self.state()["needs_update"])
        row = lint.gate.read_policy(self.original)["combined"]
        split = {"unit": row, "integration": row}
        put(self.design, DESIGN.replace(POLICY, "coverage-policy: " + json.dumps(split) + "\n"))
        result = self.update(before)
        self.assertEqual(result["status"], "changes", result)
        self.assertEqual(result["coverage_changes"]["coverage-policy"][1], split)
        put(self.design, self.design.read_text() + self.decision(result["coverage_changes"]))
        result = self.update(before)
        self.assertEqual(result["status"], "ok", result)
        info = self.preview()
        self.assertEqual(info["mode"], "full")
        self.assertEqual(info["plan_check"]["coverage_decision"], result["coverage_decision"])
        self.submit(info, f"coverage checked | {result['coverage_decision']['id']} | checked owner CR 123")
        name = Path(self.state()["next"]["begin"]).name
        put(self.task / ("draft-" + name), "started\nNew split coverage approved")
        start = self.flow.publish(self.root, None, "begin", name, self.flow.timing(None))
        self.assertEqual(start["current"], ["plan", "begin"])
        put(self.design, self.design.read_text().replace('"lines": 95', '"lines": 1', 1))
        stale = self.update(self.snapshot())
        self.assertEqual(stale["status"], "changes")
        self.assertEqual(stale["coverage_changes"], {"unit.goals.lines": [95, 1]})

    def test_legacy_snapshot_only_blocks_when_design_changed_and_values_are_unknown(self):
        path = self.snapshot()
        data = json.loads(path.read_text())
        data.pop("coverage_policies")
        put(path, json.dumps(data))
        self.assertEqual(self.update(path)["status"], "ok")
        put(self.design, self.original.replace("95", "1"))
        result = self.update(path)
        self.assertEqual(result["status"], "changes", result)
        self.assertEqual(result["coverage_from"], "legacy")
        put(self.design, self.design.read_text() + self.decision(result["coverage_changes"]))
        self.assertEqual(self.update(path)["status"], "ok")
        self.assertIn("coverage_decision", self.preview()["plan_check"])

    def test_legacy_receipt_only_recovers_numbers_from_matching_design(self):
        path = Path(self.submit(self.preview())["report"])
        body = path.read_text().partition(self.review.MARK)[0]
        proof = self.review.receipt(path)
        proof.pop("coverage_policy")
        proof["hash"] = self.review.digest([path.name, body, proof])
        put(path, body + self.review.MARK + json.dumps(proof) + "\n")
        before = self.snapshot()
        put(self.design, self.original + "\n## Notes\nNo scope change")
        self.assertEqual(self.update(before)["status"], "ok")
        self.assertEqual(self.preview()["plan_check"]["status"], "ok")
        put(self.design, self.original.replace("95", "1"))
        self.assertEqual(self.update(before)["coverage_changes"], {"combined.goals.lines": [95, 1]})
        late = self.update(self.snapshot())
        self.assertEqual((late["status"], late["coverage_from"]), ("changes", "legacy"))
        self.assertEqual(self.preview()["plan_check"]["status"], "changes")

    def test_cli_and_review_cannot_accept_a_removed_policy(self):
        self.submit(self.preview())
        put(self.design, self.original.replace("95", "1"))
        run = subprocess.run([sys.executable, "-IB", str(SCRIPT), "--change", "price"],
                             cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(json.loads(run.stdout)["coverage_changes"], {"combined.goals.lines": [95, 1]})
        put(self.design, DESIGN.replace(POLICY, ""))
        info = self.preview()["plan_check"]
        self.assertEqual(info["status"], "changes")
        self.assertEqual(info["coverage_changes"]["coverage-policy"], [lint.gate.read_policy(self.original), None])


class PlanLint(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "module"
        self.folder = self.root / "openspec/changes/price"
        self.tasks = self.folder / "tasks.md"
        self.design = self.folder / "design.md"
        self.base = self.root / "openspec/specs/shop/price/spec.md"
        self.delta = self.folder / "specs/shop/price/spec.md"
        put(self.root / "price.js", "module.exports = x => x*2")
        put(self.design, DESIGN)
        put(self.folder / "proposal.md", "## Impact\nshop/price")
        put(self.tasks, HEADER + task("1.1", "one"))

    def check(self, expected):
        info = lint.check(self.root, "price")
        self.assertEqual(info["status"], expected, info)
        return info

    def test_runner_and_auxiliary_scope(self):
        put(self.delta, ADDED + requirement("Price", "one", "two"))
        put(self.tasks, HEADER + task("1.1", "one").replace("[ ]", "[X]")
            + "## 2. integration: `shop/price`\n" + task("2.1", "two", file="test/a.int.test.jsx")
            + "## 3. Окружение\n- [ ] 3.1 Подготовить Jest\n- [ ] 3.2 Перенести старые проверки\n")
        info = self.check("ok")
        self.assertEqual((info["scenarios"], info["tasks"], info["auxiliary"]), (2, 2, 2))
        self.assertEqual(set(lint.runner.task_map(self.tasks)), {"1.1", "2.1"})
        self.assertFalse((self.root / "src").exists())

    def test_all_67_shortcuts_are_reported_at_once(self):
        names = [f"case {i}" for i in range(1, 75)]
        put(self.delta, ADDED + requirement("Price", *names))
        put(self.tasks, HEADER + "".join(
            task(f"1.{i}", name).replace("`src/price.test.ts`", "тот же файл")
            if i > 7 else task(f"1.{i}", name) for i, name in enumerate(names, 1)))
        run = subprocess.run([sys.executable, "-IB", str(SCRIPT), "--change", "price"],
                             cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual((report["tasks"], report["scenarios"]), (7, 74))
        self.assertEqual([x.split(" - ")[0] for x in report["issues"]],
                         [f"tasks.md:{i}" for i in range(9, 76)])

    def test_paths_and_symlinks(self):
        (self.root / "linked").symlink_to(self.root.parent)
        files = ["../a.test.js", "./a.test.js", "/a.test.js", "C:\\a.test.js", "a//b.test.js",
                 "linked/a.test.js", "openspec/x.test.js", "node_modules/test.test.ts", "тот же файл", "../a.test.js"]
        put(self.delta, ADDED + requirement("Price", *map(str, range(len(files)))))
        put(self.tasks, HEADER + "".join(task(i, str(i), file=file) for i, file in enumerate(files)))
        issues = self.check("changes")["issues"]
        self.assertEqual(len([s for s in issues if "путь" in s]), len(files))

    def test_all_missing_extra_duplicates_levels_and_ids(self):
        put(self.delta, ADDED + requirement("Price", "one", "two", "three"))
        put(self.tasks, HEADER + task("1", "one") + task("2", "one") + task("3", "extra")
            + "## integration: shop/price\n" + task("4", "two")
            + "## Setup\n- [ ] 1 Сверить файлы\n" + task("5", "wrong heading"))
        issues = "\n".join(self.check("changes")["issues"])
        for expected in ["повтор номера", "повтор сценария", "нет сценария", "three",
                         "на двух уровнях", "укажи уровень"]:
            self.assertIn(expected, issues)

    def test_skip_only_selected_main_specs(self):
        put(self.folder / ".openspec.yaml", "skip_specs: true\n")
        put(self.base, MAIN + requirement("Price", "one"))
        another = self.root / "openspec/specs/other/spec.md"
        put(another, MAIN + requirement("Side", "next"))
        self.assertEqual(self.check("ok")["base_specs"], ["shop/price"])
        put(self.design, "base-spec: shop/price\nbase-spec: other\n" + DESIGN)
        self.assertIn("other / Side / next", "".join(self.check("changes")["issues"]))
        put(self.delta, ADDED + requirement("Side", "extra"))
        self.assertIn("skip_specs", "".join(self.check("changes")["issues"]))

    def test_mixed_replaces_only_changed_or_retired_requirements(self):
        put(self.base, MAIN + requirement("Price", "old") + requirement("Keep", "still")
            + requirement("Remove", "gone") + requirement("Before", "renamed"))
        put(self.delta, "## MODIFIED Requirements\n" + requirement("Price", "one")
            + requirement("After", "renamed")
            + "## REMOVED Requirements\n### Requirement: Remove\n"
            + "## RENAMED Requirements\n- FROM: `### Requirement: Before`\n- TO: `### Requirement: After`\n")
        body = HEADER + task("1", "one") + task("2", "renamed", "After")
        put(self.tasks, body + task("3", "still", "Keep"))
        self.assertEqual(self.check("ok")["scenarios"], 3)
        put(self.design, "base-spec: shop/price\n" + DESIGN)
        put(self.tasks, body + task("4", "old"))
        errors = " ".join(self.check("changes")["issues"])
        self.assertIn("Keep / still", errors)
        self.assertIn("Price / old", errors)

    def test_legacy_references_and_manual_review(self):
        put(self.delta, ADDED + requirement("Price", "one"))
        put(self.design, POLICY + "## Existing Tests\nOLD-001 -> 1.1\n")
        body = self.tasks.read_text(encoding="utf-8").rstrip()
        put(self.tasks, body + " OLD-002")
        errors = " ".join(self.check("changes")["issues"])
        self.assertIn("OLD-001", errors)
        self.assertIn("OLD-002", errors)
        put(self.tasks, body + " OLD-001")
        self.assertIn("вручную", self.check("ok")["legacy_review"])
        put(self.design, "## Existing Tests\n## Open Questions\n")
        self.assertIn("Existing Tests", " ".join(self.check("changes")["issues"]))

    def test_old_cases_require_each_mapping_exactly_once(self):
        put(self.delta, ADDED + requirement("Price", "one", "two"))
        text = HEADER + "".join(task(i, name).rstrip()+" OLD-001\n" for i,name in ((1,"one"), (2,"two")))
        put(self.tasks, text)
        put(self.design, DESIGN + "OLD-001 -> 1\nOLD-001 -> 1\n")
        issues = " ".join(self.check("changes")["issues"])
        self.assertIn("повтор связи", issues)
        self.assertIn("OLD-001 -> 2", issues)
        put(self.design, DESIGN + "OLD-001 -> 1\nOLD-001 -> 2\n")
        self.check("ok")
        put(self.tasks, text.rstrip()+" OLD-001")
        self.assertIn("повтор связи", " ".join(self.check("changes")["issues"]))

    def test_missing_invalid_or_duplicate_policy_never_reaches_apply(self):
        put(self.delta, ADDED + requirement("Price", "one"))
        (self.root / "linked.js").symlink_to(self.root / "price.js")
        put(self.root / "coverage/ignored.js", "module.exports = 1")
        for policy in ("", "coverage-policy: {badjson}\n", POLICY * 2, POLICY.replace("80", '"75-90"'),
                       POLICY.replace("80", "101"), POLICY.replace("80", "true"),
                       POLICY.replace("combined", "integration"), POLICY.replace("80", '80,"lines":50'),
                       POLICY.replace("price.js", "linked.js"), POLICY.replace("price.js", "absent.js"),
                       POLICY.replace("price.js", "coverage/ignored.js"),
                       POLICY.replace("price.js", "../price.js"), POLICY.replace("price.js", "./price.js")):
            with self.subTest(policy=policy):
                put(self.design, DESIGN.replace(POLICY, policy))
                self.assertIn("coverage-policy", " ".join(self.check("changes")["issues"]))
        put(self.design, DESIGN.replace('"lines":80', ''))
        info = self.check("ok")
        self.assertEqual(info["coverage"], "discussion")
        self.assertIn("combined", " ".join(info["warnings"]))

    def test_delta_length_and_purpose(self):
        body = ADDED + requirement("Price", "one")
        put(self.delta, body.replace("Система SHALL вернуть итог.", "SHALL "+"x"*495))
        warnings = self.check("changes")["issues"]
        self.assertIn("500", " ".join(warnings))
        put(self.delta, body.replace("Система SHALL вернуть итог.", "SHALL "+"x"*494))
        self.assertIn("Purpose", " ".join(self.check("ok")["warnings"]))
        put(self.delta, "## Purpose\nThe operation computes a price after applying the selected discount.\n\n"+body)
        self.assertFalse(self.check("ok")["warnings"])

    def test_unparseable_hidden_duplicate_and_missing_spec(self):
        put(self.delta, ADDED + requirement("Price", "one", "one"))
        self.assertIn("повтор", " ".join(self.check("changes")["issues"]))
        put(self.delta, ADDED + requirement("Price", "one"))
        put(self.tasks, "```\n" + HEADER + task("1", "one") + "```\n")
        self.assertIn("Hidden task", " ".join(self.check("changes")["issues"]))
        put(self.tasks, HEADER + task("1", "one").replace("1 «", "«"))
        self.assertIn("нужен номер", " ".join(self.check("changes")["issues"]))
        put(self.delta, "placeholder")
        self.assertIn("нет сценариев", " ".join(self.check("changes")["issues"]))

    def test_one_good_requirement_cannot_hide_omissions(self):
        body = ADDED + requirement("Price", "one")
        put(self.delta, body + requirement("Second") + "## RENAMED Requirements\n"
            + "- FROM: `### Requirement: Old`\n- TO: `### Requirement: Next`\n")
        errors = " ".join(self.check("changes")["issues"])
        self.assertIn("Second", errors)
        self.assertIn("Next", errors)

    def test_other_active_changes_are_out_of_scope(self):
        put(self.delta, ADDED + requirement("Price", "one"))
        put(self.folder.parent / "other/specs/x/spec.md", ADDED + requirement("Other", "not here"))
        put(self.base, MAIN + requirement("Keep", "other"))
        self.assertEqual(self.check("ok")["base_specs"], [])
        put(self.design, "base-spec: ../other\n" + DESIGN)
        self.assertIn("base-spec", " ".join(self.check("changes")["issues"]))
