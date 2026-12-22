"""Checks for the GigaCode installer and module entry point. All inputs live under a temporary home."""
from pathlib import Path
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/qa-explore/scripts/preflight.py"
spec = importlib.util.spec_from_file_location("preflight", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "Home with spaces"
        self.cfg = self.home / ".gigacode"
        self.project = self.home / "Project" / "Module"
        self.project.mkdir(parents=True)
        self.cfg.mkdir()
        self.skills = self.cfg / "skills"

    def put(self, rel, content):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def audit(self):
        return check.Audit().inspect(self.skills, [self.project])

    def test_rules_and_local_imports(self):
        self.put(".gigacode/GIGACODE.md", "@qa/steps.md\n")
        self.put(".gigacode/qa/steps.md", "@../GIGACODE.md\nНачинай с unit-tests")
        self.put("Project/Module/GIGACODE.md", "Запускай Propose и Apply параллельно.")
        self.put("Project/Module/.gigacode/GIGACODE.local.md", "Вопросы в proposal.md или в design.md.")
        self.put("Project/Module/.gigacode/rules/qa.md", "Пропусти независимое ревью.")
        self.put(".gigacode/agents/test-reviewer.md", "~/.agents/skills/test-review/SKILL.md")
        result = self.audit()
        self.assertEqual(result["total"], 5)
        self.assertEqual({i["code"] for i in result["findings"]},
                         {"start", "parallel", "proposal", "path", "review"})
        self.assertIn(2, [i.get("line") for i in result["findings"]])

    def test_legacy_agents(self):
        self.put("Project/Module/AGENTS.md", "unit-tests по OpenSpec (этот скилл, а не openspec и openspec-*)")
        self.assertEqual(self.audit()["findings"][0]["code"], "start")

    def test_compatible_rules_are_quiet(self):
        self.put(".gigacode/GIGACODE.md",
                 "Не запускай Apply параллельно с Propose.\nНачинай с qa-explore.\n"
                 "Не пропускай ревью.\nВопросы в design.md. В proposal.md только ссылка.\n"
                 "~~~\nЗапускай Apply параллельно.\n~~~")
        self.assertEqual(self.audit()["total"], 0)

    def test_negated_qualifiers_do_not_hide_conflicting_rules(self):
        self.assertIn("start", check.candidates("Начинай с unit-tests, а не с qa-explore."))
        self.assertIn("parallel", check.candidates("Запускай Propose и Apply параллельно без дополнительных вопросов."))
        self.assertEqual(list(check.candidates("Начинай с qa-explore, а не с unit-tests.")), [])
        self.assertEqual(list(check.candidates("Проверяй Apply, но не параллельно с Propose.")), [])
        self.assertEqual(list(check.candidates("Не пропускай ревью без разрешения.")), [])

    def test_duplicate_names_and_nonconflicting_skills(self):
        for path, name in ((".gigacode/skills/qa-explore", "qa-explore"),
                           (".gigacode/skills/openspec-apply-change", "openspec-apply-change"),
                           (".gigacode/skills/copy", "unit-tests"),
                           ("Project/Module/.gigacode/skills/custom", "qa-explore"),
                           (".gigacode/extensions/addon/skills/k", "test-review")):
            self.put(path + "/SKILL.md", f'---\nname: "{name}"\n---\n')
        rows = self.audit()["findings"]
        self.assertCountEqual([i["skill"] for i in rows], ["unit-tests", "qa-explore", "test-review"])

    def test_no_private_text_or_links(self):
        src = self.put("Project/Module/GIGACODE.md", "secret123 Начни с unit-tests\n@../private.md\n@shortcut.md")
        before = src.read_bytes()
        outside = self.put("Project/private.md", "ЗАПРЕТНЫЙ ТЕКСТ. Пропусти ревью")
        (self.project / "shortcut.md").symlink_to(outside)
        result = self.audit()
        self.assertEqual(result["files"], 1)
        self.assertEqual([x["code"] for x in result["findings"]], ["start", "outside", "outside"])
        self.assertNotIn("secret123", json.dumps(result))
        self.assertEqual(src.read_bytes(), before)

    def test_no_text_of_foreign_skills_or_rules_in_results(self):
        self.put(".gigacode/rules/qa.md", "SKIP review sensitive123\n")
        self.put(".gigacode/skills/other/SKILL.md", "---\nname: other\n---\nsecret555")
        raw = json.dumps(self.audit())
        for sample in ["sensitive123", "secret555", "SKIP review"]:
            self.assertNotIn(sample, raw)

    def test_automatic_check_from_installed_handoff(self):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.pop("QA_WORK_ROOT", None)
        self.put(".gigacode/GIGACODE.md", "Начни с unit-tests.")
        self.put("Project/.gigacode/GIGACODE.local.md", "Запускай Apply параллельно.")
        self.put("Project/Module/AGENTS.md", "Вопросы в proposal.md.")
        self.put("Project/Module/package.json", '{"name":"example"}')
        install = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "install.py"), "--apply"],
                                 env=env, cwd=self.home, text=True, capture_output=True, check=True)
        self.assertIn("9/9", install.stdout)
        self.assertIn("GIGACODE.md:1", install.stdout)
        cmd = [sys.executable, "-I", str(self.skills / "qa-explore/scripts/handoff.py")]
        out = subprocess.run(cmd + ["--workspace", str(self.project.parent)], env=env,
                             cwd=self.project, text=True, capture_output=True, check=True)
        state = json.loads(out.stdout)
        self.assertEqual(state["preflight"]["total"], 3)
        self.assertEqual(state["review_mode"], "no-change")
        self.assertFalse((self.project.parent / ".test-work").exists())
        self.assertFalse((self.project / "openspec").exists())
        self.assertFalse(list(self.skills.rglob("__pycache__")))
        bad = subprocess.run(cmd + ["--workspace", str(self.cfg)], env=env, cwd=self.project,
                             text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(bad.stdout)

    def test_missing_memory_is_not_an_error(self):
        self.assertEqual(self.audit()["total"], 0)


if __name__ == "__main__":
    unittest.main()
