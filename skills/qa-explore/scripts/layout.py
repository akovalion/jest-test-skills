"""One placement contract in design.md. Static preview, never executes project code or moves files."""
import json
from pathlib import Path
import posixpath
import re


def declaration(text, io):
    rows = [s.split(":", 1)[1] for s in text.splitlines() if s.strip().startswith("test-layout:")]
    if not rows:
        return None  # pre-layout plans remain readable
    io.require(len(rows) == 1, "Duplicate test-layout")
    value = json.loads(rows[0], object_pairs_hook=io.unique)
    io.require(isinstance(value, dict) and set(value) <=
               {"root", "configs", "moves", "retire", "adjust", "accept_after"}, "Invalid test-layout fields")
    return value


def location(root, name, pc, io, directory=False):
    io.require(isinstance(name, str) and name and name != "." and name.isprintable()
               and name == name.strip() and not name.startswith(("-", "/"))
               and not re.search(r"[\\:*?<>|]", name), "Invalid layout path")
    path = Path(name)
    io.require(path.as_posix() == name and not any(
        p in {"..", "~", "..."} or p.casefold() in pc.SKIP_DIRS | {"openspec"} or pc.hidden_file(p)
        for p in path.parts), "Outside layout boundary: " + name)
    target = io.local(root / path)
    io.require(all(p.is_dir() or not p.exists() for p in target.parents if root in p.parents)
               and (not target.exists() or (target.is_dir() if directory else target.is_file())),
               "Wrong layout path type: " + name)
    return target


LITERAL = re.compile(r"""(?:\b(?:require(?:\.resolve)?|jest\.(?:mock|doMock|unmock|requireActual|requireMock))\s*\(\s*|\bfrom\s+|\bimport\s*(?:\(\s*)?)(['"\x60])(\.{1,2}/[^'"\x60\n]+)\1""")
JOIN = re.compile(r"""\b(?:join|resolve)\s*\(\s*__dirname\s*,\s*((?:['"\x60][^'"\x60\n]+['"\x60]\s*,?\s*)+)\)""")
SKIP = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|(['"\x60])(?:\\[\s\S]|(?!\1)[^\\])*\1""")


def references(text):
    """Only direct literal calls outside strings/comments. Execution still decides dynamic imports."""
    masked = bytearray(len(text))
    for skip in SKIP.finditer(text):
        masked[skip.start():skip.end()] = b"\1" * len(skip[0])
    for match in LITERAL.finditer(text):
        if not masked[match.start()] and "${" not in match[2]:
            yield match[2]
    for match in JOIN.finditer(text):
        if not masked[match.start()] and "${" not in match[1]:
            yield "/".join(re.findall(r"""['"\x60]([^'"\x60\n]+)['"\x60]""", match[1]))


def moved_links(root, old, dest, moves, io):
    """Report changed resolution, even if another file happens to exist at the old depth."""
    source = io.file(root / old)
    if source.suffix.lower() not in {".js", ".cjs", ".mjs", ".ts", ".cts", ".mts", ".tsx", ".jsx"}:
        return []
    def relative(name, ref):
        return posixpath.normpath(posixpath.join(posixpath.dirname(name), ref))
    return sorted({ref for ref in references(source.read_text(encoding="utf-8"))
                   if relative(dest, ref) != moves.get(relative(old, ref), relative(old, ref))})


def final_links(root, name, io, issues, warnings):
    source = io.file(root / name)
    if source.suffix.lower() not in {".js", ".cjs", ".mjs", ".ts", ".cts", ".mts", ".tsx", ".jsx"}:
        return
    for ref in sorted(set(references(source.read_text(encoding="utf-8")))):
        path = posixpath.normpath(posixpath.join(posixpath.dirname(name), ref))
        if path.startswith(("../", "/")) or path == "..":
            warnings.append(f"Check external path from {name}: {ref}")
            continue
        if Path(path).name == "package.json" and path != "package.json" and (root / path).exists():
            # Nested packages can be legitimate. Require an explicit human check of the destination.
            warnings.append(f"Verify nested package manifest from {name}: {ref} -> {path}")
        if not (root / path).exists():
            if Path(path).name == "package.json":
                # A manifest is a literal file, not a module resolved through extensions.
                issues.append(f"Missing package manifest from {name}: {ref}")
            elif not any((root / (path + ext)).is_file() for ext in (".js", ".ts", ".jsx", ".tsx", ".json")):
                warnings.append(f"Check import resolution from {name}: {ref}")


def check(root, folder, design, runner, issues, warnings, *, applied=False):
    pc, io = runner.pc, runner.io
    layout = declaration(design, io)
    if layout is None:
        return None
    base = location(root, layout.get("root"), pc, io, True)
    moves = layout.get("moves", {})
    io.require(isinstance(moves, dict) and all(isinstance(v, str) for v in moves.values()),
               "moves must map old files to final paths")
    for key in ("configs", "adjust", "retire"):
        values = layout.get(key, [])
        io.require(isinstance(values, list) and all(isinstance(v, str) for v in values)
                   and len(values) == len(set(values)), "Invalid layout " + key)
    configs, adjust = layout.get("configs", []), layout.get("adjust", [])
    sources = {old: location(root, old, pc, io) for old in moves}
    io.require(set(adjust) <= moves.keys(), "adjust must name moved source files")
    io.require(not moves.keys() & set(moves.values()) and len(set(moves.values())) == len(moves),
               "Plan direct moves to distinct final paths")
    text = io.file(folder / "tasks.md").read_text(encoding="utf-8")
    rows = runner.task_map(folder / "tasks.md")
    final = set(configs) | set(moves.values())
    targets = final | {r["file"] for r in rows.values()}
    for name in sorted(targets):
        dest = location(root, name, pc, io)
        if base not in dest.parents:
            issues.append("Outside test-layout root: " + name)
        if applied and not dest.is_file():
            issues.append("Missing final file: " + name)
        elif dest.is_file() and (applied or name in final):
            final_links(root, name, io, issues, warnings)
    if moves:
        boundary = layout.get("accept_after")
        actions = {match[1]: i for i, line in enumerate(text.splitlines())
                   if (match := re.match(r"^\s*[-+*]\s+\[[ xX]\]\s+(\d+(?:\.\d+)*)[.)]?\s+", line))}
        if not isinstance(boundary, str) or boundary not in actions or boundary in rows:
            issues.append("accept_after must identify the joint acceptance task after all moves")
        else:
            lines = text.splitlines()
            accepted = bool(re.search(r"\[[xX]\]", lines[actions[boundary]]))
            for old in moves:
                before, after = chr(96)+old+chr(96), chr(96)+moves[old]+chr(96)
                mentions = [i for label, i in actions.items() if label not in rows and before in lines[i]]
                refs = [i for i in mentions if after in lines[i] and lines[i].index(before) < lines[i].index(after)]
                if not refs or max(mentions) >= actions[boundary] or any(
                        after in lines[i] and i not in refs for i in mentions):
                    issues.append(f"Describe the move before joint acceptance {boundary}: {old} -> {moves[old]}")
                if accepted and (any("[ ]" in lines[i] for i in refs)
                                 or (root / old).exists() or not (root / moves[old]).is_file()):
                    issues.append(f"Premature joint acceptance {boundary}: {old}")
    links = {}
    for old, new in moves.items():
        src = sources[old]
        dest = root / new
        if src.exists() and dest.exists():
            issues.append("Move collision: " + new)
        if not src.exists() and not dest.exists():
            issues.append("Missing both paths: " + old)
        if src.exists():
            if applied:
                issues.append("Move not complete: " + old)
            refs = moved_links(root, old, new, moves, io)
            if refs:
                links[old] = refs
                if old not in adjust:
                    issues.append("Plan path repairs in adjust: " + old + " / " + ", ".join(refs))
        for i, line in enumerate(text.splitlines(), 1):
            if chr(96)+old+chr(96) in line and runner.TASK.match(line):
                status = "open" if "[ ]" in line else "already marked"
                issues.append(f"tasks.md:{i} - old path in an {status} scenario: {old}")
    for name in layout.get("retire", []):
        path = location(root, name, pc, io, True)
        if path == base or path in base.parents or any(path in (root / t).parents for t in targets):
            issues.append("Retired directory still needed: " + name)
        elif path.exists():
            status = "not empty" if any(path.iterdir()) else "empty"
            (issues if applied else warnings).append(f"Check retired directory ({status}): {name}")
    return dict(root=layout["root"], configs=configs, moves=len(moves), path_repairs=links,
                check_manually=bool(moves), retire=layout.get("retire", []))


def progress(folder, runner, *, detail=False, reviewed=None, version=None, rows=None):
    if rows is None:
        rows = runner.task_map(folder / "tasks.md")
    groups, tasks = {}, {}
    reviewed = set(reviewed or ())
    cases = 0
    for label, row in rows.items():
        key = (row["ancestors"][0], row["level"], row["file"])
        item = groups.setdefault(key, dict(capability=key[0], level=key[1], file=key[2],
                                           total=0, marked=0, cases=0, deferred=0, next=None))
        count = len(row.get("contract", {}).get("variants", [row["title"]]))
        cases += count
        item["total"] += 1
        item["cases"] += count
        item["deferred"] += int(bool(row.get("deferred")))
        item["marked"] += int(row["done"])
        if detail:
            tasks[label] = dict(level=key[1], file=key[2], marked=row["done"],
                                cases=count, limitation=row.get("deferred"),
                                reviewed_state=version if label in reviewed and row["done"] else None,
                                source=row.get("contract", {}).get("source"),
                                next="verify-current" if label in reviewed and row["done"] else
                                     "check-evidence" if row["done"] else
                                     "review-limitation" if row.get("deferred") else "resolve-open-task")
        if not row["done"] and not row.get("deferred") and item["next"] is None:
            item["next"] = label
    return dict(total=len(rows), marked=sum(row["done"] for row in rows.values()), cases=cases,
                deferred=sum("deferred" in row for row in rows.values()),
                groups=list(groups.values()), **({"tasks": tasks} if detail else {}))
