"""Install the nine GigaCode skills on macOS. Preview by default, no network."""
import argparse
from datetime import datetime
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile


PROFILE = Path("references/local.md")
SOURCE = Path(__file__).resolve().parent / "skills"
HOME = Path.home().resolve()
TARGET = HOME / ".gigacode" / "skills"
BACKUPS = HOME / "gigacode-skills-backups"
sys.dont_write_bytecode = True
audit_path = SOURCE / "qa-explore/scripts/preflight.py"
if audit_path.resolve() != audit_path or not audit_path.is_file():
    sys.exit("В комплекте недоступна проверка preflight.py. Замена не начата.")
spec = importlib.util.spec_from_file_location("preflight", audit_path)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
NAMES = preflight.NAMES
REFERENCES = {
    "test-review": "implementation",
    "qa-explore": "flow quality targets",
    "qa-apply": "batch",
    "integration-tests": "assessment backend frontend implementation network postgres quick-routes recon review setup",
    "unit-tests": ("assessment audit design examples implementation module mutation new-setup "
                   "openspec openspec-checks patterns quick-routes recon review standard"),
}
SCRIPTS = {
    "qa-explore": "handoff plan_check plan_lint preflight questions workflow layout summary delivery evidence",
    "unit-tests": "mutation_check spec_coverage coverage_gate verify_evidence",
    "qa-apply": "mutation_runner mutation_io circus27",
    "test-review": "review_scope property_review",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def directory(path):
    require(not path.is_symlink() and (not path.exists() or path.is_dir()),
            f"Проверь каталог или ссылку {path}")


def files(folder):
    """Include obsolete files when comparing. Never follow links."""
    directory(folder)
    result = {}
    if folder.exists():
        for path in folder.rglob("*"):
            require(not path.is_symlink(), f"Обнаружена ссылка {path}")
            if path.is_dir():
                continue
            require(path.is_file(), f"Нестандартный файл {path}")
            rel = path.relative_to(folder)
            if path.name == ".DS_Store" or "__pycache__" in rel.parts:
                continue
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
            result[rel] = digest.digest()
    return result


def plan():
    for path in (SOURCE, TARGET.parent, TARGET, BACKUPS):
        directory(path)
    require(SOURCE != TARGET and TARGET not in SOURCE.parents and SOURCE not in TARGET.parents,
            "Распакуй комплект вне каталога установленных скиллов.")
    expected, previous = {}, {}
    for name in NAMES:
        src, dst = SOURCE / name, TARGET / name
        expected[name] = files(src)
        previous[name] = files(dst) if dst.exists() or dst.is_symlink() else None
        require(Path("SKILL.md") in expected[name], f"Нет {src / 'SKILL.md'}")
        header = (src / "SKILL.md").read_text(encoding="utf-8").split("---\n", 2)
        require(len(header) == 3 and f"name: {name}" in header[1].splitlines(),
                f"Проверь имя скилла в {src}")
        values = header[1].splitlines()
        require([v for v in values if v.startswith("disable-model-invocation:")] ==
                ["disable-model-invocation: true"] and
                not any(v.startswith("user-invocable:") for v in values) and
                any(v.startswith("description: ") and v.split(":", 1)[1].strip() for v in values),
                f"Проверь описание и явный вызов через /skills в {src}")
        required = {Path("SKILL.md")}
        required.update(Path("references", f"{f}.md") for f in REFERENCES.get(name, "").split())
        required.update(Path("scripts", f"{f}.py") for f in SCRIPTS.get(name, "").split())
        if name == "qa-apply":
            required.update(Path("scripts", f) for f in ("assertions27.cjs", "circus27.cjs", "hook_probe.cjs"))
        if name == "qa-explore" and PROFILE in expected[name]:
            required.add(PROFILE)
        mismatch = required.symmetric_difference(expected[name])
        require(not mismatch, f"Неверный состав {src}. Проверь {', '.join(map(str, sorted(mismatch)))}")
        for rel in required:
            require((src / rel).stat().st_size, f"Пустой файл {src / rel}")
    old = (previous["qa-explore"] or {}).get(PROFILE)
    if old is not None:
        require(expected["qa-explore"].get(PROFILE, old) == old,
                "В комплекте и установке разные local.md. Сравни их перед заменой.")
        expected["qa-explore"][PROFILE] = old
        print("В установке есть local.md. При обновлении он сохранится.")
    return expected, previous


def install(expected, previous, changed):
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=BACKUPS))
    saved, staged = job / "previous", job / "new"
    saved.mkdir()
    staged.mkdir()
    print(f"Папка операции: {job}")
    (job / "changed.txt").write_text("\n".join(changed) + "\n", encoding="utf-8")
    for name in changed:
        for rel in expected[name]:
            src = SOURCE / name / rel
            if name == "qa-explore" and rel == PROFILE and not src.exists():
                src = TARGET / name / rel
            dest = staged / name / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
            if rel == PROFILE:
                dest.chmod(0o600)
        require(files(staged / name) == expected[name], f"Проверка копии не прошла: {name}")
    TARGET.mkdir(parents=True, exist_ok=True)
    moved, installed = [], []
    try:
        for name in changed:
            dst = TARGET / name
            directory(dst)
            actual = files(dst) if dst.exists() else None
            require(actual == previous[name], f"Каталог изменился во время установки: {dst}")
            if actual is not None:
                dst.rename(saved / name)
                moved.append(name)
            (staged / name).rename(dst)
            installed.append(name)
        for name in NAMES:
            require(files(TARGET / name) == expected[name], f"Проверка установки не прошла: {name}")
    except BaseException:
        for name in reversed(installed):
            (TARGET / name).rename(staged / name)
        for name in reversed(moved):
            (saved / name).rename(TARGET / name)
        raise
    print(f"Прежние папки: {saved}")


def tool_version(name):
    # Ignore relative PATH entries and run version checks outside the selected project.
    search = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    tool = shutil.which(name, path=search)
    if not tool:
        return None
    env = dict(PATH=search, HOME=str(HOME), LANG="C", DO_NOT_TRACK="1",
               OPENSPEC_TELEMETRY="0", OPENSPEC_NO_UPDATE_CHECK="1",
               npm_config_offline="true", npm_config_update_notifier="false",
               npm_config_logs_max="0", NO_COLOR="1")
    try:
        version = subprocess.run([tool, "--version"], env=env, cwd=HOME,
                                 stdin=subprocess.DEVNULL, capture_output=True,
                                 timeout=5, check=True).stdout
        found = re.search(rb"(?<!\d)(\d+\.\d+\.\d+)", version)
        if found:
            return found[1].decode("ascii")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def show_tools():
    print("Python", sys.version.split()[0])
    versions = {name: tool_version(name) for name in ("node", "npm", "openspec")}
    for name, value in versions.items():
        print(f"{name}: {value or 'версия недоступна в этой оболочке'}")
    if versions["node"] and tuple(map(int, versions["node"].split("."))) < (22, 20, 0):
        print("Для npm-версии OpenSpec 2.2.0 нужен Node.js 22.20.0+. Версию проекта не меняю.")
    if not versions["openspec"]:
        print("Explore доступен. Для полного цикла нужен доступный OpenSpec CLI.")
    elif versions["openspec"] != "2.2.0":
        print("Установлен другой OpenSpec. Скиллы сверят команды с этой версией.")
    if not versions["node"] or not versions["npm"]:
        print("Для прогонов Jest должны быть доступны Node.js и npm.")


def report(projects):
    result = preflight.Audit().inspect(TARGET, projects)
    print(f"Локальная проверка. Файлов просмотрено {result['files']}.")
    for item in result["findings"]:
        where = item["file"]
        if item.get("line"):
            where += ":" + str(item["line"])
        detail = " " + item["skill"] if item.get("skill") else ""
        print(f"• {item['message']}{detail} ({preflight.safe_path(where)})")
    if result["extra"]:
        print(f"Дополнительно замечаний: {result['extra']}")
    if result["total"]:
        print("Есть замечания. Содержимое памяти и сторонние файлы сохранены.")
        print("При обычном запуске qa-explore агент уточнит их влияние.")
    else:
        print("В доступных файлах совпадений с известными конфликтами нет.")


def main():
    parser = argparse.ArgumentParser(description="Скиллы Jest и OpenSpec для GigaCode. По умолчанию только просмотр.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="сверить файлы с комплектом")
    mode.add_argument("--apply", action="store_true", help="установить с резервной копией")
    parser.add_argument("--project", type=Path, action="append", default=[],
                        help="дополнительно проверить корень конкретного проекта")
    parser.add_argument("--tools", action="store_true", help="показать версии Node.js, npm и OpenSpec")
    args = parser.parse_args()
    require(sys.version_info >= (3, 9), "Нужен Python 3.9 или новее")
    projects = [p.resolve(strict=True) for p in args.project]
    require(all(p.is_dir() for p in projects), "Нужна папка проекта")
    expected, previous = plan()
    if args.tools:
        show_tools()
    report(projects)
    changed = [name for name in NAMES if expected[name] != previous[name]]
    print(f"Каталог: {TARGET}")
    for name in NAMES:
        action = "совпадает" if name not in changed else (
            "установка" if previous[name] is None else "замена")
        print(f"{name}: {action}")
    if changed:
        if args.check:
            return 1
        if not args.apply:
            print("Предпросмотр. Для установки закрой GigaCode и запусти с --apply.")
            return 0
        install(expected, previous, changed)
    print("9/9. Файлы проверены на диске.")
    print("В новой сессии GigaCode открой модуль и работай как обычно с /skills qa-explore.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(f"Проверь установку: {error}")
