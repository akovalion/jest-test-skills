"""Read local GigaCode files. Report locations and rule categories, never line contents."""
import os
from pathlib import Path
import re
import stat


NAMES = (
    "unit-tests", "integration-tests", "test-review", "qa-explore", "qa-propose",
    "qa-apply", "qa-update", "qa-verify", "qa-archive",
)
NOTICE = {
    "duplicate": "Ещё одна копия скилла",
    "parallel": "Возможен запуск Apply одновременно с планированием",
    "start": "Возможно, работа начинается с Jest вместо qa-explore",
    "proposal": "Вопросы предлагается хранить в proposal.md вместо design.md",
    "path": "Ссылка на старый каталог скиллов",
    "review": "Возможен пропуск независимого ревью",
    "unread": "Часть проверки недоступна",
    "outside": "Ссылка на документ за пределами проверяемой папки",
    "limit": "Достигнут предел проверки файлов",
}
REF = re.compile(r"(?<![\w@])@([^\s<>\"'()\x60]+?\.md)(?=$|[\s\x60.,;:)\]])", re.I)
NAME = re.compile(r"""(?mi)^name:\s*["']?([a-z0-9_-]+)["']?[ \t]*(?:#.*)?$""")
SKILL_PATH = re.compile(r"(?:\.agents/skills|\.claude/skills|jest-test-skills|jest-skills)/"
                        r"(?:unit-tests|integration-tests|test-review|qa-[a-z-]+)(?:/|$|\s)")
START = re.compile(r"(?:нач(?:ни|инать|инай|ина[ею]м|ало)|старт\w*|сначала|перв\w*|start with|first)"
                   r".{0,55}\b(?:unit-tests|integration-tests)\b")
OLD_FIRST = re.compile(r"\b(?:unit-tests|integration-tests)\b.{0,45}(?:первым|вначале|сначала|first\b)")
NEG = re.compile(r"(?:^|[\s(])(?:не|нельзя|запрещ\w*|никогда|без|no|never|don't|do not)\s")


def safe_path(value):
    return "".join(ch if ch.isprintable() else "?" for ch in str(value))


def candidates(raw):
    line = raw.casefold().replace("\x60", "").replace("\\", "/").replace("ё", "е")
    if "unit-tests" in line and "openspec" in line and re.search(
            r"(?:этот скилл|unit-tests)\s*,?\s*а не\s+openspec|вместо\s+openspec(?:-\S+)?\s+используй\s+unit-tests", line):
        yield "start"
    if SKILL_PATH.search(line):
        yield "path"
    for part in re.split(r"[;!?]|\.\s+|,\s*(?:а|но|but)\s+", line):
        # A qualifier such as "без дополнительных вопросов" after a positive
        # directive must not turn it into a prohibition.
        part = NEG.split(part, maxsplit=1)[0].strip()
        if not part:
            continue
        if START.search(part) or OLD_FIRST.search(part):
            if "qa-explore" not in part and "qa-apply" not in part and "внутри apply" not in part:
                yield "start"
        if re.search(r"\bapply\b|apply-change", part) and re.search(
                r"параллел|одновремен|в фоне|parallel|concurrent", part):
            yield "parallel"
        if "proposal" in part and re.search(r"вопрос|\boq\b|question", part) and (
                "design" not in part or "или" in part or " or " in part):
            yield "proposal"
        if re.search(r"пропуст\w*|пропуск\w*|skip|отключ\w*", part) and re.search(
                r"ревью|test-review|review", part):
            yield "review"


class Audit:
    def __init__(self):
        self.seen = set()
        self.checked = 0
        self.entries = 0
        self.warnings = []
        self.total = 0

    def note(self, kind, path, number=None, skill=None):
        self.total += 1
        if len(self.warnings) >= 30:
            return
        row = dict(code=kind, file=safe_path(path), message=NOTICE[kind])
        if number:
            row["line"] = number
        if skill:
            row["skill"] = skill
        self.warnings.append(row)

    def exists(self, path, directory=False):
        try:
            info = path.lstat()
            if (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            pass
        self.note("unread", path)
        return False

    def entries_in(self, folder):
        if not self.exists(folder, directory=True):
            return
        try:
            with os.scandir(folder) as children:
                for entry in children:
                    if self.entries >= 3000:
                        if self.entries == 3000:
                            self.note("limit", folder)
                            self.entries += 1
                        return
                    self.entries += 1
                    if entry.name in (".git", "node_modules", "__pycache__", ".DS_Store"):
                        continue
                    if entry.is_symlink():
                        self.note("unread", Path(entry.path))
                    else:
                        yield Path(entry.path), entry.is_dir(follow_symlinks=False)
        except OSError:
            self.note("unread", folder)

    def text(self, path, header=False):
        if not self.exists(path):
            return None
        try:
            with path.open("rb") as stream:
                raw = stream.read(16384 if header else 1048577)
            if not header and len(raw) > 1048576:
                self.note("limit", path)
                return None
            self.checked += 1
            return raw.decode("utf-8-sig", errors="replace" if header else "strict")
        except (OSError, UnicodeError):
            self.note("unread", path)
            return None

    def rules(self, path, root, depth=0):
        if path in self.seen:
            return
        if depth > 8 or len(self.seen) >= 300:
            self.note("limit", path)
            return
        self.seen.add(path)
        doc = self.text(path)
        if doc is None:
            return
        fenced = False
        for line_no, line in enumerate(doc.splitlines(), 1):
            if line.lstrip().startswith(("\x60\x60\x60", "~~~")):
                fenced = not fenced
                continue
            if fenced:
                continue
            for key in sorted(set(candidates(line))):
                self.note(key, path, line_no)
            for ref in REF.findall(line):
                target = Path(os.path.abspath(path.parent / ref))
                try:
                    rel = target.relative_to(root)
                    if ref.startswith(("~", "/")) or any(x in (".git", "node_modules") for x in rel.parts):
                        raise ValueError
                    if target.resolve() != target:
                        raise ValueError
                except (ValueError, RuntimeError, OSError):
                    self.note("outside", path, line_no)
                    continue
                try:
                    target.lstat()
                except OSError:
                    self.note("unread", path, line_no)
                    continue
                self.rules(target, root, depth + 1)

    def tree(self, folder, root, skills=False, depth=0):
        if depth > 6:
            self.note("limit", folder)
            return
        for path, is_dir in self.entries_in(folder):
            if is_dir:
                self.tree(path, root, skills, depth + 1)
            elif skills and path.name == "SKILL.md":
                data = self.text(path, header=True)
                if data is None:
                    continue
                parts = data.splitlines()
                meta = "\n".join(parts[1:]) if parts and parts[0].strip() == "---" else ""
                match = NAME.search(meta.split("\n---", 1)[0])
                declared = match[1].casefold() if match else path.parent.name.casefold()
                if declared in NAMES and path != self.managed / declared / "SKILL.md":
                    self.note("duplicate", path, skill=declared)
            elif not skills and path.suffix.casefold() == ".md":
                self.rules(path, root)

    def location(self, root, personal=False):
        config = root if personal else root / ".gigacode"
        if not personal:
            for name in ("GIGACODE.md", "AGENTS.md"):
                self.rules(root / name, root)
        if not self.exists(config, directory=True):
            return
        for name in ("GIGACODE.local.md", "GIGACODE.md", "AGENTS.md"):
            self.rules(config / name, root)
        for folder in ("rules", "agents"):
            self.tree(config / folder, root)
        self.tree(config / "skills", root, skills=True)
        for ext, is_dir in self.entries_in(config / "extensions"):
            if is_dir:
                self.tree(ext / "skills", root, skills=True)

    def inspect(self, managed, projects=(), personal=True):
        self.managed = managed
        if personal:
            self.location(managed.parent, personal=True)
        for root in dict.fromkeys(projects):
            self.location(root)
        return dict(files=self.checked, findings=self.warnings, total=self.total,
                    extra=self.total - len(self.warnings))
