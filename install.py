"""Install the nine GigaCode skills on macOS. Preview by default, no network."""
import argparse
from datetime import datetime
import hashlib
from pathlib import Path
import sys
import tempfile


NAMES = (
    "unit-tests", "integration-tests", "test-review", "qa-explore", "qa-propose",
    "qa-apply", "qa-update", "qa-verify", "qa-archive",
)
PROFILE = Path("references/local.md")
SOURCE = Path(__file__).resolve().parent / "skills"
HOME = Path.home().resolve()
TARGET = HOME / ".gigacode" / "skills"
BACKUPS = HOME / "gigacode-skills-backups"
REFERENCES = {
    "qa-explore": "flow quality",
    "integration-tests": "assessment backend frontend implementation network postgres quick-routes recon review setup",
    "unit-tests": ("assessment audit design examples implementation module mutation new-setup "
                   "openspec openspec-checks patterns quick-routes recon review standard"),
}
SCRIPTS = {
    "qa-explore": "handoff plan_check questions selftest",
    "unit-tests": "mutation_check selftest spec_coverage",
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
        required = {Path("SKILL.md")}
        required.update(Path("references", f"{f}.md") for f in REFERENCES.get(name, "").split())
        required.update(Path("scripts", f"{f}.py") for f in SCRIPTS.get(name, "").split())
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


def main():
    parser = argparse.ArgumentParser(description="Скиллы Jest и OpenSpec для GigaCode. По умолчанию только просмотр.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="сверить файлы с комплектом")
    mode.add_argument("--apply", action="store_true", help="установить с резервной копией")
    args = parser.parse_args()
    require(sys.version_info >= (3, 9), "Нужен Python 3.9 или новее")
    expected, previous = plan()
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
    print("9/9. Файлы совпадают с комплектом. Проверь /skills в новой сессии GigaCode.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(f"Проверь установку: {error}")
