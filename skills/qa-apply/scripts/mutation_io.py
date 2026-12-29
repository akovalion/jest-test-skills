"""Local files, interruption handling and guarded source restoration for one writer."""
import contextlib
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import stat
import subprocess
import sys
import time
import uuid


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def key(data):
    return sha(json.dumps(data, sort_keys=True, ensure_ascii=True, allow_nan=False).encode())


def local(path):
    require(not path.is_symlink() and path.resolve() == path, "Unexpected link: " + path.name)
    return path


def file(path):
    info = local(path).stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Expected ordinary file: " + path.name)
    return path


def unique(pairs):
    require(len(pairs) == len(dict(pairs)), "Duplicate JSON key")
    return dict(pairs)


def load(path):
    return json.loads(file(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def put(path, data):
    raw = data if isinstance(data, bytes) else json.dumps(
        data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    with local(path).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def child(root, name):
    require(isinstance(name, str) and name and name == Path(name).as_posix()
            and name.isprintable() and "|" not in name and "\\" not in name
            and not Path(name).is_absolute() and ".." not in Path(name).parts
            and not name.startswith("-"), "Invalid relative path")
    return file(root / name)


def folder(task, kind, identifier, create=False):
    require(re.fullmatch(r"[a-f0-9]{32}", identifier), "Invalid run ID")
    root = local(task / kind)
    path = local(root / identifier)
    if create:
        root.mkdir(exist_ok=True, mode=0o700)
        path.mkdir(mode=0o700)
    require(path.is_dir(), "Missing run directory")
    return path


def journal(task, text):
    log = local(task / "mutations.md")
    if log.exists():
        file(log)
    with log.open("ab") as out:
        out.write(("\n" + text + "\n").encode())
        out.flush()
        os.fsync(out.fileno())


def rename_atomic(path, slot, *, swap):
    """Exchange existing files or publish exclusively, never replace a concurrent writer."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    left, right = os.fsencode(path), os.fsencode(slot)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(left, right, 2 if swap else 4)  # RENAME_SWAP / RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, left, -100, right, 2 if swap else 1)  # EXCHANGE / NOREPLACE
    else:
        raise ValueError("Atomic file operations unavailable on this platform")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def exchange(path, slot):
    rename_atomic(path, slot, swap=True)


def promote(draft, path, body, suffix):
    """Keep the original draft and its receipt together as one numbered report."""
    require(draft.parent == path.parent and not local(path).exists(), "Report already exists")
    with file(draft).open("r+b") as stream:
        info = os.fstat(stream.fileno())
        raw = stream.read().decode("utf-8").replace("\r\n", "\n")
        require(raw == body and info.st_nlink == 1 and os.path.samestat(info, file(draft).stat()),
                "Draft changed during submission")
        line = "" if raw.endswith("\n") else "\n"
        stream.write((line + suffix).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
        require(os.path.samestat(info, file(draft).stat())
                and draft.read_text(encoding="utf-8") == raw + line + suffix, "Check the interrupted draft")
        rename_atomic(draft, path, swap=False)


def prepare_slot(path, slot, data):
    info = file(path).stat()
    require(info.st_uid == os.geteuid() and os.access(path, os.W_OK) and not local(slot).exists(),
            "Use a fresh destination and a writable file owned by the operator")
    require(info.st_dev == slot.parent.stat().st_dev, "M and T must be on the same local volume")
    put(slot, data)
    if sys.platform == "darwin":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.copyfile(os.fsencode(path), os.fsencode(slot), None, 7):  # COPYFILE_METADATA
            raise OSError(ctypes.get_errno(), "Cannot preserve metadata")
    else:
        shutil.copystat(path, slot, follow_symlinks=False)
    os.utime(slot, None)
    require(file(slot).read_bytes() == data, "Invalid exchange slot")


def replace(path, expected, new, slot):
    old_id, new_id = file(path).stat(), file(slot).stat()
    require(path.read_bytes() == expected and slot.read_bytes() == new, "File changed externally")
    exchange(path, slot)
    if not os.path.samestat(old_id, file(slot).stat()) or slot.read_bytes() != expected:
        # Never destroy the displaced version. Roll back only our own published bytes.
        if os.path.samestat(new_id, file(path).stat()) and path.read_bytes() == new:
            exchange(path, slot)
        raise ValueError("Concurrent save detected. Inspect source and exchange slot")
    require(os.path.samestat(new_id, file(path).stat()) and path.read_bytes() == new,
            "Concurrent edit during exchange. Inspect both files")


@contextlib.contextmanager
def locked(root):
    # A module-wide lock also covers different changes and different QM_WORK_ROOT settings.
    import fcntl
    fd = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another mutation or task update is active") from error
        yield
    finally:
        os.close(fd)


def interrupted(signum, frame):
    raise InterruptedError("Interrupted. Check mutations.md before continuing")


@contextlib.contextmanager
def critical():
    """Defer signals until restoration or an atomic update has finished."""
    signals = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def environment():
    # Keep application inputs. Ephemeral coordinator IDs are neither passed nor hashed.
    skip = ("_", "SHLVL", "OLDPWD", "MANPATH", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID", "GIGACODE_TOOL_CALL_ID",
            "TERM_SESSION_ID", "ITERM_SESSION_ID", "VSCODE_IPC_HOOK_CLI",
            "QWEN_CODE_SESSION_ID", "QWEN_CODE_PROMPT_ID")
    return {k: v for k, v in os.environ.items() if k not in skip}


def timed_process(argv, root, log, timeout, *, hook=None):
    start = time.monotonic()
    with local(log).open("xb") as output:
        child_process = None
        try:
            with critical():
                env = environment()
                if hook is not None:
                    require(not set(hook).intersection(env), "Clear reserved hook inputs before running")
                    env.update(hook)
                child_process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                                 stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            code = child_process.wait(timeout=timeout)
        except BaseException:
            if child_process is None:
                raise
            with critical():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child_process.pid, signal.SIGKILL)
                child_process.wait()
            raise
    return code, round(time.monotonic() - start, 4)


def backups(state, group):
    root, task = Path(state["module"]), Path(state["task"])
    path = child(root, group["source"])
    before = path.read_bytes()
    old, new = group["before"].encode(), group["after"].encode()
    require(old and old != new and before.count(old) == 1, "Patch is absent, ambiguous or equivalent")
    after = before.replace(old, new, 1)
    directory = folder(task, "mutation-backup", uuid.uuid4().hex, create=True)
    put(directory / "source.orig", before)
    put(directory / "targets.json", group["targets"])
    # While the mutant is live, the slot holds the displaced original inode.
    # The independent source.orig never moves. After restoration the slot IS the evidence.
    if group.get("hook"):
        put(directory / "source.mutant", after)
    else:
        prepare_slot(path, directory / "source.mutant", after)
    meta = dict(module=str(root), change=state["change"], plan=state["plan_id"], id=directory.name,
                source=group["source"], original=sha(before), mutant=sha(after), shared_slot=True)
    if group.get("hook"):
        meta.update(isolated=True, shared_slot=False)
    put(directory / "meta.json", meta)
    return directory, meta


def snapshot(state, meta, *, restoring=False):
    require(meta["module"] == state["module"] and meta["change"] == state["change"]
            and meta["plan"] == state["plan_id"], "Other module or plan")
    task = Path(state["task"])
    base = folder(task, "mutation-backup", meta["id"])
    path = child(Path(state["module"]), meta["source"])
    original = file(base / "source.orig").read_bytes()
    mutant = file(base / "source.mutant").read_bytes()
    if restoring and meta.get("shared_slot") and mutant == original:
        mutant = path.read_bytes()
        require(sha(mutant) == meta["mutant"], "Unexpected edit, refusing restoration. Preserve file and inspect the diff")
    require(sha(original) == meta["original"] and sha(mutant) == meta["mutant"] and original != mutant,
            "Damaged backup or mutant")
    return path, original, mutant


def marker(meta):
    return " | ".join(("M-" + meta["id"], meta["source"], key(meta)))


def slot_for(task, meta):
    # Interrupted runs created by earlier kits used a separate exchange file.
    return folder(task, "mutation-backup", meta["id"]) / ("source.mutant" if meta.get("shared_slot") else "exchange")


def restore(state, meta, recovery=False):
    task = Path(state["task"])
    path, original, mutant = snapshot(state, meta, restoring=True)
    now = path.read_bytes()
    require(now in (original, mutant), "Unexpected edit, refusing restoration. Preserve file and inspect the diff")
    if now == mutant:
        require(not meta.get("isolated"), "Unexpected external hook change. Preserve source.")
        slot = slot_for(task, meta)
        replace(path, mutant, original, slot)
    require(file(path).read_bytes() == original, "Restoration failed")
    journal(task, "СНЯТА | " + marker(meta) + (" | прерывание, без зачёта" if recovery else ""))


def recover(state, identifier):
    task = Path(state["task"])
    directory = folder(task, "mutation-backup", identifier)
    meta = load(directory / "meta.json")
    require(len(Path(meta["source"]).parts) and not Path(meta["source"]).is_absolute()
            and ".." not in Path(meta["source"]).parts, "Invalid source")
    rows = [s for s in file(task / "mutations.md").read_text(encoding="utf-8").splitlines() if s.strip()]
    require(identifier == meta["id"] and rows and rows[-1] == "АКТИВНА | " + marker(meta),
            "No matching active mutation. Check manually")
    with critical():
        restore(state, meta, True)
    return dict(status="restored_without_credit", id=identifier)


@contextlib.contextmanager
def mutated(state, meta):
    path, original, mutant = snapshot(state, meta)
    require(path.read_bytes() == original, "Unexpected changes before mutation")
    journal(Path(state["task"]), "АКТИВНА | " + marker(meta))
    try:
        if meta.get("isolated"):
            yield
            return
        with critical():
            slot = slot_for(Path(state["task"]), meta)
            replace(path, original, mutant, slot)
        require(file(path).read_bytes() == mutant, "Unexpected mutation diff")
        yield
        require(file(path).read_bytes() == mutant, "Source changed during mutation")
    finally:
        with critical():
            restore(state, meta)


def executable(root):
    search = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    node = shutil.which("node", path=search)
    require(node and not any(p.samefile(root) for p in Path(node).resolve().parents)
            and not os.getenv("NODE_OPTIONS"),
            "Use a trusted Node installation without injected options")
    binary = child(root, "node_modules/jest/bin/jest.js")
    return [str(Path(node).resolve(strict=True)), str(binary)]


def dependency_hash(root):
    """Hash installed content once per boundary, never just the version in package.json."""
    base = local(root / "node_modules")
    items = {}
    pending = [(base, "")]
    while pending:
        folder, prefix = pending.pop()
        # Reuse the directory entry's type within this walk. Hash every file again
        # at the next boundary, even when its size and timestamp are unchanged.
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                if entry.is_symlink():
                    require(base in Path(entry.path).resolve(strict=True).parents,
                            "External dependency. Use individual checks")
                    items[name] = "link:" + os.readlink(entry)
                elif entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, name + os.sep))
                else:
                    require(entry.is_file(follow_symlinks=False), "Unexpected dependency file")
                    items[name] = digest_file(entry)
    return key(items)


def digest_file(path):
    result = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(524288), b""):
            result.update(chunk)
    return result.hexdigest()


class RuntimeMismatch(ValueError):
    """Diagnostics must never turn a failed equality check into approval."""

    def __init__(self, saved, current):
        # No separate hash of environment variables is stored. Infer an environment
        # change only when every other component is known and identical.
        self.components = ["unknown"]
        if isinstance(saved, dict) and saved.keys() == current.keys() and current and all(
                isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in saved.values()):
            self.components = [k for k in current if current[k] != saved[k]] or ["process"]
        super().__init__("Node, environment or dependencies changed (" + ", ".join(self.components) + ")")


class RuntimeUnavailable(ValueError):
    def __init__(self, component):
        self.components = [component]
        super().__init__("Cannot verify runtime: " + component)


def verified_runtime(root, parts=None):
    """Distinguish unavailable environment from a failed assertion or journal check."""
    try:
        return runtime(root, parts)
    except (OSError, ValueError, RuntimeError) as error:
        if os.getenv("NODE_OPTIONS"):
            component = "process"
        elif not (root / "node_modules/jest/bin/jest.js").is_file():
            component = "dependencies"
        elif not shutil.which("node"):
            component = "launcher"
        else:
            component = "unknown"
        raise RuntimeUnavailable(component) from error


_delivery_dependencies = ContextVar("delivery_dependencies", default=None)


@contextlib.contextmanager
def delivery_dependencies():
    """One read-only, locked delivery may compare the previous and proposed reports.

    Never span a test launch, a mutation, or the next command.
    """
    token = _delivery_dependencies.set({})
    try:
        yield
    finally:
        _delivery_dependencies.reset(token)


def runtime(root, parts=None, timings=None):
    start = time.monotonic()
    command = executable(root)
    here = Path(__file__).resolve()
    helpers = (here, here.with_name("mutation_runner.py"), here.parents[2]/"unit-tests/scripts/mutation_check.py",
               here.with_name("circus27.py"), here.with_name("circus27.cjs"), here.with_name("assertions27.cjs"),
               here.with_name("hook_probe.cjs"), here.parents[2]/"unit-tests/scripts/spec_coverage.py",
               here.parents[2]/"unit-tests/scripts/coverage_gate.py", here.parents[2]/"unit-tests/scripts/verify_evidence.py",
               here.parents[2]/"test-review/scripts/review_scope.py", here.parents[2]/"test-review/scripts/property_review.py",
               *(here.parents[2]/"qa-explore/scripts"/(name + ".py") for name in
                 ("handoff", "plan_check", "plan_lint", "layout", "delivery", "workflow", "evidence", "questions")))
    binary = digest_file(Path(command[0]))
    ready = time.monotonic()
    sample = _delivery_dependencies.get()
    if sample is not None and root in sample:
        dependencies = sample[root]
    else:
        dependencies = dependency_hash(root)
        if sample is not None:
            sample[root] = dependencies
    measured = time.monotonic()
    checks = [digest_file(file(p)) for p in helpers]
    if timings is not None:
        timings.update(dependencies=round(measured-ready, 6),
                       runtime_files=round(ready-start+time.monotonic()-measured, 6))
    if parts is not None:
        parts.update(launcher=key(command), node=binary, dependencies=dependencies, helpers=key(checks))
    return key([command, binary, environment(), dependencies, checks])


def read_journal(task):
    log = local(task / "mutations.md")
    return file(log).read_text(encoding="utf-8").splitlines() if log.exists() else []


def batch_scope(task, begin, *, journal_lines=None):
    """Include interrupted attempts. A retry must cover the whole approved series."""
    if journal_lines is None:
        journal_lines = read_journal(task)
    ids, started, completed = set(), None, None
    known = set()
    for line in journal_lines:
        if line.startswith("QM-START | "):
            fields = line.split(" | ")
            require(len(fields) in (3, 4) and re.fullmatch(r"[a-f0-9]{32}", fields[2])
                    and fields[2] not in known, "Invalid or duplicate batch start")
            known.add(fields[2])
        if line.startswith("QM-SCOPE | " + begin + " | "):
            ids.update(line.split(" | ")[-1].split(","))
        elif line.startswith("QM-START | " + begin + " | "):
            started, completed = fields[2], None
            if len(fields) == 4:
                ids.update(fields[3].split(","))
            else:
                # Legacy starts have no target list. Read the stored plan, never the editable draft.
                spec = load(folder(task, "mutation-runs", started) / "plan.json")
                targets = {t["task"] for group in spec["groups"] for t in group["targets"]}
                require(targets, "Missing original batch targets")
                ids.update(targets)
        elif line.startswith("QM-RUN | "):
            _, identifier, digest = line.split(" | ")
            require(identifier in known, "Orphan batch result. Inspect mutations.md")
            if started == identifier:
                require(completed is None, "Duplicate batch completion")
                completed = digest
    require(all(re.fullmatch(r"\d+(?:\.\d+)*(?:@[1-9]\d*)?", target) for target in ids), "Invalid batch targets")
    return ids, started, completed


def required_tasks(task, begin):
    return batch_scope(task, begin)[0]


def latest_result(task, begin, *, manual=(), journal_lines=None):
    ids, started, completed = batch_scope(task, begin, journal_lines=journal_lines)
    if not started:
        require(not ids, "Missing batch start for accepted targets")
        return None
    if not completed and ids and ids <= set(manual):
        return None  # The failed series itself receives no credit.
    require(completed, "Latest batch did not complete. Check mutations.md and restoration, then "
            "preview all targets again or verify these tasks individually: " + ", ".join(sorted(ids - set(manual))))
    result = load(folder(task, "mutation-runs", started) / "result.json")
    require(key(result) == completed and result["id"] == started and result["begin"] == begin,
            "Damaged batch result")
    require(ids <= set(result["lines"]) | set(result.get("individual", [])), "Incomplete batch scope")
    return result


def latest_run(task, begin):
    result = latest_result(task, begin)
    return result["id"] if result else None


def proof_chain(lines):
    """Build the journal index once, including attempts recorded at batch start."""
    tries, opened, closed, proofs = {}, {}, {}, {}
    sequence, identity, completed, accepted = -1, None, False, False
    for pos, line in enumerate(lines):
        if line.startswith("QM-START | "):
            fields = line.split(" | ")
            require(len(fields) in (3, 4), "Bad QM-START")
            sequence, identity, completed, accepted = pos, fields[2], False, False
            scope = "QM-SCOPE | " + fields[1] + " | " + fields[3] if len(fields) == 4 else None
        elif line.startswith("QM-TRY | "):
            require(identity and not completed and (sequence, line) not in tries, "Duplicate or misplaced QM-TRY")
            tries[sequence, line] = pos
        elif line.startswith("QM-RUN | "):
            require(identity and line.split(" | ")[1] == identity and not completed,
                    "Unordered or duplicate QM-RUN")
            completed = True
        elif line.startswith("QM-ACCEPT | "):
            require(completed and line.split(" | ")[1] == identity and not accepted,
                    "Unordered or duplicate QM-ACCEPT")
            previous = pos - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            require(scope is None or (previous >= 0 and lines[previous] == scope),
                    "Missing or inconsistent QM-SCOPE before QM-ACCEPT")
            accepted = True
        elif line.startswith("АКТИВНА | M-"):
            key = line.partition(" | ")[2]
            require(key not in opened, "Duplicate mutation opening")
            opened[key] = (pos, sequence)
        elif line.startswith("СНЯТА | M-"):
            key = line.partition(" | ")[2]
            require(key not in closed, "Duplicate mutation close")
            closed[key] = (pos, sequence)
        elif line.startswith("QM-PROOF | "):
            require(identity and not completed and line not in proofs, "Duplicate or misplaced QM-PROOF")
            proofs[line] = (pos, sequence)
    return opened, closed, proofs, tries


def check_chain(chain, meta, item, targets):
    opened, closed, proofs, tries = chain
    key = marker(meta)
    receipt = "QM-PROOF | " + item["id"] + " | " + item["checksum"]
    start, group = opened.get(key, (-1, -1))
    end, other = closed.get(key, (-1, -1))
    proof, last = proofs.get(receipt, (-1, -1))
    attempt = "QM-TRY | " + item["key"] + " | " + ",".join(t["task"] for t in targets)
    require(group == other == last and 0 <= group < tries.get((group, attempt), -1) < start < end < proof,
            "Missing or unordered QM-TRY, mutation pair or QM-PROOF for " + item["id"])


def hook_outputs(directory):
    """Preserve post-run fixture files too. The phase snapshots alone describe the initial state."""
    allowed = {"meta.json", "targets.json", "source.orig", "source.mutant", "proof.json", "checkpoint.json"}
    phases = {"hook-" + name for name in ("before", "during", "after")}
    allowed.update(name + suffix for name in ("before", "during", "after")
                   for suffix in (".json", ".log", ".hook.json", ".json.circus", ".json.assertions"))
    result, todo = {}, []
    for path in directory.iterdir():
        if path.name in phases:
            require(stat.S_ISDIR(path.lstat().st_mode), "Invalid hook phase directory")
            todo.append(path)
        else:
            require(path.name in allowed and stat.S_ISREG(path.lstat().st_mode),
                    "Unexpected file outside isolated hook phase: " + path.name)
    while todo:
        for path in todo.pop().iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                todo.append(path)
            else:
                result[path.relative_to(directory).as_posix()] = digest_file(file(path))
    return result


def delivery(state, checked_packaging_files=None, *, manual=(), assess=None, journal_lines=None, body=None,
             on_failure=None, draft_fields=None):
    """Recheck journal bindings and raw evidence without invoking Jest or writing to T."""
    task = Path(state["task"])
    reports = state["reports"]
    log = read_journal(task) if journal_lines is None else journal_lines
    result = latest_result(task, Path(reports["begin"]["path"]).name, manual=manual, journal_lines=log)
    latest = result["id"] if result else None
    if body is None:
        body = file(Path(reports["apply"]["path"])).read_text(encoding="utf-8")
    rows = [line for line in body.splitlines() if line.startswith("qa-batch:")]
    # Only the author may assemble missing fields. Readers never infer a binding.
    if latest and not rows and draft_fields is not None:
        require(not any(line.strip().lower().startswith("qa-batch") for line in body.splitlines()),
                "Malformed qa-batch. Remove the invalid entry or supply the accepted ID")
        rows = ["qa-batch: " + latest]
        draft_fields.extend(rows)
    if latest is None and not rows:
        return  # v3 handoff or a fully manual mutation review
    require(latest and rows == ["qa-batch: " + latest], "Current Apply needs its latest qa-batch")
    run = folder(task, "mutation-runs", latest)
    notes = load(run / "assessment.json")
    missing = set(result.get("individual", [])) - set(manual)
    require(not missing, "Missing individual evidence: " + ", ".join(sorted(missing)))
    parts = {}
    measured = verified_runtime(Path(state["module"]), parts)
    if measured != result["runtime"]:
        raise RuntimeMismatch(result.get("runtime_parts"), parts)
    if "runtime_parts" in result:
        require(parts == result["runtime_parts"], "Invalid runtime diagnostics")
    require((result["files"] == state["files_id"] or
             (checked_packaging_files is not None and result["files"] == checked_packaging_files)),
            "Files changed since the mutation batch")
    require(result["contract"] == state["plan_id"], "Plan changed since the mutation batch")
    tasks = file(Path(state["directory"]) / "tasks.md").read_text(encoding="utf-8").splitlines()
    for label, index in result["lines"].items():
        require(0 <= index < len(tasks) and re.match(r"^\s*[-+*]\s+\[[xX]\]\s+" +
                re.escape(label.partition("@")[0]) + r"[.)]?\s", tasks[index]), "Unverified checkbox: " + label)
    require("QM-ACCEPT | " + latest + " | " + key([result, notes]) in log, "Unconfirmed assessment")
    if assess is not None:
        # The strict semantic check also reads the original reports and stored metadata.
        require(set(assess(run, result, measured)["tasks"]) == set(result["lines"]), "Accepted tasks differ")
        return result
    require(key(load(run / "plan.json")) == result["plan"], "Batch plan changed")
    trace = proof_chain(log)
    for entry in result["evidence"]:
        directory = folder(task, "mutation-backup", entry["id"])
        meta, selected = load(directory / "meta.json"), load(directory / "targets.json")
        check_chain(trace, meta, entry, selected)
        receipt = load(directory / "proof.json")
        require(key(receipt) == entry["checksum"], "Altered mutation receipt")
        require(key(meta) == receipt["meta"] and key(selected) == receipt["targets"], "Altered mutation metadata")
        facts = receipt["proof"]
        if "isolated" in facts:
            require(hook_outputs(directory).keys() == {name for name in facts["isolated"] if name.startswith("hook-")},
                    "Hook fixture files changed")
            for name, checksum in facts["isolated"].items():
                require(digest_file(child(directory, name)) == checksum, "Isolated hook inputs changed")
        if "circus27" in facts:
            for phase in ("before", "during", "after"):
                for suffix in (".circus", ".assertions"):
                    name = phase + ".json" + suffix
                    require(digest_file(file(directory / name)) == facts["circus27"][name],
                            "Changed Jest 27 evidence")
        for phase, digest in zip(("before", "during", "after"), facts["reports"]):
            raw = file(directory / (phase + ".json")).read_bytes()
            require(sha(raw) == digest, "Changed Jest evidence")
            if phase == "during" and on_failure and any("contract" in t for t in selected):
                on_failure(directory, selected, json.loads(raw, object_pairs_hook=unique))
        for name, field in (("source.orig", "original_sha256"), ("source.mutant", "mutant_sha256")):
            require(sha(file(directory / name).read_bytes()) == facts[field], "Changed mutation source")
    return result
