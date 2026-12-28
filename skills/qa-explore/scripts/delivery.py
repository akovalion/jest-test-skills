"""Local read-only packaging comparison. An unpacked package is distinct from a worktree copy."""
from pathlib import Path
import json
import stat


PRIVATE_DIRS = {".idea", ".vscode", ".gigacode", "mutation-backup", "mutation-runs", "suite-runs"}


def declaration(text, io):
    policy = [line.partition(":")[2] for line in text.splitlines() if line.strip().startswith("qa-delivery:")]
    if not policy:
        return None
    io.require(len(policy) == 1, "Duplicate qa-delivery")
    data = json.loads(policy[0], object_pairs_hook=io.unique)
    io.require(isinstance(data, dict) and set(data) == {"method", "include"} and
               isinstance(data["method"], str) and data["method"].strip() and
               isinstance(data["include"], list) and all(
                    isinstance(k, str) and k and not Path(k).is_absolute() and ".." not in Path(k).parts
                    and k == Path(k).as_posix() and k != "." and not set(Path(k).parts) & PRIVATE_DIRS
                    for k in data["include"]),
               "Use qa-delivery with method and relative include paths")
    return data


def package(state, body, inventory, runner):
    """Compare exact bytes. Never read arbitrary paths selected by the report."""
    io, pc = runner.io, runner.pc
    folder, task = Path(state["directory"]), Path(state["task"])
    design = io.file(folder / "design.md").read_text(encoding="utf-8")
    policy = declaration(design, io)
    rows = runner.task_map(folder / "tasks.md")
    if not policy:
        io.require(not any("contract" in row or "deferred" in row for row in rows.values()) and
                   not any(s.strip().startswith("qa-files:") for s in design.splitlines()),
                   "Missing qa-delivery for structured plan")
    entries = [line.partition(":")[2].strip() for line in body.splitlines() if line.startswith("qa-package:")]
    if not entries:
        return dict(status="unknown", required=bool(policy))
    io.require(len(entries) == 1, "Duplicate qa-package")
    source = json.loads(entries[0], object_pairs_hook=io.unique)
    io.require(isinstance(source, dict) and set(source) == {"kind", "root"}
               and source["kind"] in ("package", "copy") and isinstance(source["root"], str),
               "Expected qa-package kind and root")
    rel = Path(source["root"])
    io.require(rel.as_posix() == source["root"] and len(rel.parts) == 2 and rel.parts[0] == "tmp"
               and rel.name not in (".", "..") and rel.name.isprintable(), "Use a fresh T/tmp subfolder")
    base = io.local(task / rel)
    io.require(base.is_dir(), "Supply the local unpacked package before installing dependencies")
    expected = {p for p in inventory if not p.startswith("openspec/changes/archive/")
                and not PRIVATE_DIRS.intersection(Path(p).parts)}
    expected.add("package.json")
    expected.update((policy or {}).get("include", []))
    expected.update(row["file"] for row in rows.values())
    seen, mismatch, extra, forbidden, todo = set(), [], [], [], [base]
    while todo:
        for path in todo.pop().iterdir():
            mode = path.lstat().st_mode
            name = path.relative_to(base).as_posix()
            if (path.name in pc.SKIP_DIRS or pc.hidden_file(path.name) or path.name in PRIVATE_DIRS
                    or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode))):
                forbidden.append(name)
            elif stat.S_ISDIR(mode):
                todo.append(path)
            elif name not in inventory:
                extra.append(name)
            else:
                seen.add(name)
                if pc.digest(io.file(path)) != inventory[name]:
                    mismatch.append(name)
    missing = sorted(expected-seen)
    status = ("mismatch" if missing or extra or mismatch or forbidden else
              "verified" if source["kind"] == "package" else "copy-only")
    return dict(status=status, kind=source["kind"], required=bool(policy), checked=len(seen), missing=missing,
                extra=sorted(extra), changed=sorted(mismatch), forbidden=sorted(forbidden))


def check(state, body, inventory, runner, complete=False, final=False):
    facts = package(state, body, inventory, runner)
    runner.io.require(not complete or facts["status"] != "mismatch",
                      "Delivery file mismatch. Check qa-package: " + str(facts))
    runner.io.require(not (complete or final) or not facts["required"] or facts["status"] == "verified",
                      "Done and final require a verified package under qa-delivery. Use partial until it is available.")
    return facts


def compact(data):
    """Only numeric fields and fixed categories may leave the local audit."""
    facts = {}
    status = data.get("package", {}).get("status")
    facts["package"] = status if status in ("verified", "copy-only", "mismatch") else "unknown"
    facts["coverage"] = {}
    for key in ("scenarios", "cases", "deferred"):
        if type(data.get(key)) is int and data[key] >= 0:
            facts[key] = data[key]
    facts["unmatched"] = len(data.get("unmatched", []))
    for scope in ("unit", "integration", "combined"):
        value = data.get("coverage", {}).get(scope)
        if not value:
            continue
        row = dict(missing=len(value["missing"]), extra=len(value["extra"]))
        for kind in ("jest", "product"):
            row[kind] = {}
            for key in ("lines", "statements", "functions", "branches"):
                metrics = value[kind][key]
                n, hit = metrics["total"], metrics["covered"]
                if type(n) is int and type(hit) is int and 0 <= hit <= n:
                    row[kind][key] = [hit, n]
        facts["coverage"][scope] = row
    facts["coverage_unavailable"] = bool(data.get("coverage_unavailable"))
    return facts


def render(data):
    status = compact(data)["package"]
    lines = ["", "## Поставка и область покрытия", "", "Состав поставки - " +
             {"verified":"проверен по пакету", "copy-only":"проверена только копия",
              "mismatch":"расхождения", "unknown":"не проверен"}[status] + "."]
    if "scenarios" in data:
        lines.append(f"- Сценариев {data['scenarios']}, запланировано кейсов {data['cases']}, "
                     f"отложено задач {data['deferred']}.")
        if data.get("unmatched"):
            lines.append("- Без однозначного результата " + ", ".join(data["unmatched"]))
    if data.get("coverage_unavailable"):
        lines.append("Часть измерений недоступна или требует сверки с исходными JSON.")
    for scope, value in data.get("coverage", {}).items():
        lines += ["", f"### {scope}", "", f"Измерено файлов из плана {value['measured']}/{value['expected']}.",
                  "", "| Метрика | Весь отчёт Jest | Измеренная часть плана |", "|---|---:|---:|"]
        def display(metric):
            n, hit = metric["total"], metric["covered"]
            if not n:
                return "нет наблюдений"
            pct = format((10000*hit//n)/100, ".2f").replace(".", ",")
            return f"{hit}/{n} ({pct}%)"
        for key, name in (("lines", "Строки"), ("statements", "Инструкции"), ("functions", "Функции"),
                          ("branches", "Ветви")):
            lines.append(f"| {name} | {display(value['jest'][key])} | {display(value['product'][key])} |")
        for key, label in (("missing", "Отсутствуют"), ("extra", "Вне области")):
            if value[key]:
                lines.append(f"- {label} ({len(value[key])}) " + ", ".join(map(repr, value[key][:8])))
        lines.append("- Файлов с непокрытыми ветвями " + str(len(value["gaps"]["branches"])))
    return lines
