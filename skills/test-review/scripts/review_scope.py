"""Plan an independent manual review, then publish only a complete draft for that snapshot."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import time

source = Path(__file__).resolve().parents[2] / "qa-explore/scripts/handoff.py"
if source.resolve() != source:
    raise ValueError("Unexpected handoff link")
spec = importlib.util.spec_from_file_location("handoff", source)
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)
AXES = {
    "plan": ("sources", "operations", "boundaries", "links", "legacy", "mutations"),
    "tests": ("coverage", "assertions", "isolation", "mutations", "legacy", "runs"),
}

MARK = "qa-proof: "


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read(path):
    return handoff.local(path).read_text(encoding="utf-8")


def task_outline(path):
    """Keep local edits local only while the same scenarios target the same suites."""
    rows = []
    for line in read(path).splitlines():
        match = re.match(r"^\s*[-*+]\s+\[[ xX]\]\s+(\S+)\s+(.*)", line)
        if not match or not re.fullmatch(r"\d+(?:\.\d+)*[.)]?", match[1]):
            rows.append(line)
            continue
        text = match[2]
        identity = re.match(r"^«([^»]+)» / «([^»]+)» (?:-|в) `([^`]+)`", text)
        if identity:
            rows.append([match[1], *identity.groups()])
        elif any(token in text for token in ("«", "»", "`", " / ", ".test.", ".spec.")):
            rows.append(line)
        else:
            rows.append([match[1]])
    return digest(rows)


def previous(task, role):
    if not task.exists():
        return []
    found = []
    for path in task.iterdir():
        match = handoff.PATTERN.fullmatch(path.name)
        if match and match[2] == role:
            found.append((int(match[1]), path))
    return sorted(found)


def receipt(path):
    body = read(path)
    tail = body.splitlines()[-1]
    if MARK not in body:
        return None
    require(body.count(MARK) == 1 and tail.startswith(MARK) and body.endswith(tail + "\n"),
            "Damaged review receipt")
    data = json.loads(tail[len(MARK):])
    require(data.pop("hash") == digest([path.name, body[:body.rindex(MARK)], data]),
            "Review receipt changed")
    return data


def prepare(root, change, force=False):
    state = handoff.inspect(root, change)
    role = state["review_mode"]
    require(role in AXES, "Finish the plan or Apply before review")
    task = Path(state["task"])
    files = handoff.pc.inventory(root)["files"]
    local, fixed = {}, {}
    tasks = handoff.pc.scope(state["change"]) + "tasks.md"
    for path, value in files.items():
        mutable = (path == tasks if role == "plan" else
                   re.search(r"\.(?:test|spec)\.[mc]?[jt]sx?$", path) and not path.startswith("openspec/"))
        if mutable and not value.startswith("link:"):
            local[path] = value
        else:
            fixed[path] = value
    if role == "plan":
        fixed[tasks] = task_outline(root / tasks)
    for name in ("inputs.md", "answers.md", "oq-pending.md"):
        path = handoff.local(task / name)
        if path.exists():
            fixed["T/" + name] = handoff.pc.digest(path)
    base = digest([str(root), state["change"], role, fixed])
    history = previous(task, role)
    old = receipt(history[-1][1]) if history else None
    changed = sorted(k for k in local if old and old["files"].get(k) != local[k])
    pending = sorted(old["open"]) if old else []
    mode = "full"
    journals, verified = {}, True
    if role == "tests":
        for name in ("progress.md", "mutations.md", "mutation-plan.json"):
            path = handoff.local(task / name)
            if path.exists():
                journals[name] = handoff.pc.digest(path)
        # Revalidate the actual series, including raw JSON and assessment, at
        # preview and at submission. Manual-only Apply may have no batch.
        try:
            handoff.helper("qa-apply/scripts/mutation_io.py").delivery(state)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            verified = False
    later = previous(task, "verify")
    if role == "plan":
        later += previous(task, "tests")
    if (not force and verified and old and old.get("verified") and set(old.get("journals", {})) <= journals.keys()
            and old["mode"] == "full" and pending and old["result"] == "changes"
            and old["base"] == base and old["files"].keys() == local.keys() and 0 < len(changed) <= 3
            and not any(seq > history[-1][0] for seq, _ in later)):
        mode = "focus"
    reports = {k: handoff.pc.digest(handoff.local(Path(v["path"]))) for k,v in state["reports"].items()}
    stamp = [state["next"][role], base, local, reports, pending, mode, state["questions"]]
    stamp.extend((journals, verified))
    if history:
        stamp.append(handoff.pc.digest(handoff.local(history[-1][1])))
    key = digest(stamp)
    info = dict(key=key, mode=mode, evidence_ok=verified, role=role, axes=AXES[role], pending=pending,
                changed=changed if mode == "focus" else [], report=state["next"][role],
                prior=str(history[-1][1]) if history else None, draft=str(task / ("review-" + key + ".md")))
    return info, dict(files=local, base=base, mode=mode, journals=journals, verified=verified)


def submit(root, change, force, key, started):
    info, data = prepare(root, change, force)
    require(key == info["key"], "Review snapshot changed")
    path = Path(info["report"])
    body = read(Path(info["draft"])).rstrip() + "\n"
    lines = body.splitlines()
    require(lines and lines[0] in ("ok", "changes", "limited") and "independent: yes" in lines
            and MARK not in body, "Expected independent review")
    require(info["evidence_ok"] or lines[0] != "ok", "Unverified mutation evidence")
    axes, opened, closed = set(), {}, set()
    for line in lines[1:]:
        if not line.startswith(("axis ", "open ", "closed ")):
            continue
        left, _, fact = line.partition(" | ")
        require(len(fact.strip()) >= 8, "Missing evidence")
        kind, name, *reason = left.split()
        require(re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name), "Bad review ID")
        if kind == "axis":
            require(name not in axes and not reason, "Repeated axis")
            axes.add(name)
        elif kind == "closed":
            require(name not in closed and not reason, "Repeated closure")
            closed.add(name)
        else:
            allowed = ("repeat",) if name in info["pending"] else (
                ("missed", "new-fact", "regression") if info["prior"] else ("initial",))
            require(name not in opened and len(reason) == 1 and reason[0] in allowed, "Invalid finding origin")
            opened[name] = reason[0]
    require(axes == set(info["axes"]) and closed == set(info["pending"]) - opened.keys()
            and (lines[0] == "ok") == (not opened), "Missing axes or unresolved findings")
    data.update(result=lines[0], open=opened, closed=sorted(closed),
                seconds=int(time.time()) - started if started and 0 < started <= time.time() else None)
    data["hash"] = digest([path.name, body, data])
    require(prepare(root, change, force)[0] == info, "Review data changed")
    with handoff.local(path).open("x", encoding="utf-8") as out:
        out.write(body + MARK + json.dumps(data, sort_keys=True) + "\n")
    receipt(path)
    return dict(result=lines[0], report=str(path), mode=info["mode"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--started", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit")
    mode.add_argument("--history", action="store_true")
    args = parser.parse_args()
    root = Path.cwd().resolve()
    if args.history:
        task = Path(handoff.inspect(root, args.change)["task"])
        rows = []
        for role in AXES:
            for seq,path in previous(task, role):
                data = receipt(path) or {}
                rows.append(dict(number=seq, role=role, **{k:data.get(k) for k in
                                 ("mode", "result", "open", "closed", "seconds")}))
        return sorted(rows, key=lambda x:x["number"])
    if args.submit:
        return submit(root, args.change, args.full, args.submit, args.started)
    return dict(prepare(root, args.change, args.full)[0], started=int(time.time()))


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
