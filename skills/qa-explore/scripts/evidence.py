"""Checks on already collected inputs. These observations cannot approve a review."""
import json
from pathlib import Path
import stat


def environment_groups(io):
    # Diagnostic signals only. Do not retain names/values of arbitrary application variables.
    env = io.environment()
    families = {"settings": ("NODE_ENV", "CI", "TZ", "BABEL_ENV", "JEST_WORKER_ID"),
                "locale": ("LANG", "LC_ALL", "LC_CTYPE"),
                "paths": ("PATH", "PWD", "TMPDIR", "NODE_PATH"),
                "terminal": ("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION")}
    return {group: io.key([env.get(k) for k in keys]) for group, keys in families.items()}


def capture(task, bindings, runs, body, facts, checked, view, scope, io):
    """Build the fallback index once at Apply. Reuse run hashes from the normal validation."""
    groups = {}
    paths = scope.run_paths(body) if runs else {}
    for name, value in (runs or {}).items():
        kind = ("lists" if name in paths["lists"] or name.startswith("list-proofs/") else
                "coverage" if name.startswith(paths["coverage_dir"] + "/") else "runs")
        groups.setdefault(kind, {})[name] = value
        if name.startswith("suite-runs/") and name.endswith("/measurements.json"):
            marker = io.child(task, name)
            raw = marker.read_bytes()
            io.require(io.sha(raw) == value, "Jest observations changed during submission")
            for entry, checksum in json.loads(raw, object_pairs_hook=io.unique)["artifacts"].items():
                io.require(Path(entry).name == entry, "Invalid Jest observation name")
                groups[kind][(Path(name).parent / entry).as_posix()] = checksum
    journal = io.local(task / "mutations.md")
    if journal.exists():
        groups.setdefault("mutations", {})[journal.name] = io.digest_file(io.file(journal))
    for folder in set(bindings.get("proof_dirs", [])):
        pending = [io.local(task / folder)]
        while pending:
            for path in pending.pop().iterdir():
                mode = path.lstat().st_mode
                if stat.S_ISDIR(mode):
                    pending.append(path)
                elif path.suffix != ".log" or any(part.startswith("hook-") for part in path.relative_to(task).parts):
                    groups.setdefault("mutations", {})[path.relative_to(task).as_posix()] = io.digest_file(io.file(path))
    identity = dict(mutations=checked.get("evidence_id", checked["proof"]),
                    reports=io.key(facts) if runs else None, package=view["package"]["status"])
    return dict(groups=groups, identity=identity, environment=environment_groups(io))


def read(body, io):
    rows = [s.partition(":")[2] for s in body.splitlines() if s.startswith("qa-submission:")]
    if not rows:
        return None
    io.require(len(rows) == 1, "Duplicate Apply binding")
    seal = json.loads(rows[0], object_pairs_hook=io.unique)
    if "index" not in seal:
        return None
    checksum = seal.pop("index_hash", None)
    io.require(io.key(seal) == checksum, "Apply inventory changed")
    return seal


def inspect(state, files, handoff, diagnostic):
    """Check all recorded classes after a failed validation, even if runtime failed first."""
    runner = handoff.helper("qa-apply/scripts/mutation_runner.py")
    io, task = runner.io, Path(state["task"])
    try:
        body = io.file(Path(state["reports"]["apply"]["path"])).read_text(encoding="utf-8")
        saved = read(body, io)
        if not saved:
            diagnostic["integrity"] = {"index":"unavailable"}
            return "unavailable"
        index = saved["index"]
        if "process" in diagnostic.get("components", []):
            now = environment_groups(io)
            diagnostic["environment"] = [k for k in now if index["environment"].get(k) != now[k]] or ["other"]
        state_by_group, observed = {}, {}
        for group, rows in index["groups"].items():
            io.require(group in ("lists", "runs", "coverage", "mutations") and rows, "Invalid evidence class")
            current = {}
            for name in rows:
                try:
                    current[name] = io.digest_file(io.child(task, name))
                except (OSError, ValueError, RuntimeError):
                    current[name] = None
            observed[group] = current
            state_by_group[group] = ("missing" if None in current.values() else
                                     "changed" if current != rows else "intact")
        if "package" in saved:
            if index["identity"]["package"] == "mismatch":
                diagnostic["package_mismatch"] = True
            try:
                package = handoff.helper("qa-explore/scripts/delivery.py").package(state, body, files, runner)
                observed["package"] = io.key(package)
                state_by_group["package"] = "intact" if observed["package"] == saved["package"] else "changed"
            except (OSError, KeyError, TypeError, ValueError, RuntimeError):
                state_by_group["package"] = "missing"
        diagnostic["integrity"] = state_by_group
        # Same group does not mean the same process. Only the aggregate fingerprint is stored locally.
        return io.key([observed, io.environment() if "process" in diagnostic.get("components", []) else None])
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RuntimeError):
        diagnostic["integrity"] = {"index": "unavailable"}
        return "unavailable"


def changed(old, new, *, completing=False):
    # Dropping an observation or downgrading package evidence is not progress.
    a, b = old["identity"], new["identity"]
    rank = {"unknown":0, "mismatch":0, "copy-only":1, "verified":2}
    if (a["reports"] and not b["reports"]) or rank[b["package"]] < rank[a["package"]]:
        return False
    return (completing or a["mutations"] != b["mutations"] or
            bool(b["reports"] and a["reports"] != b["reports"]) or
            (b["package"] == "verified" and a["package"] != "verified") or
            (b["package"] == "copy-only" and a["package"] in ("unknown", "mismatch")))


def recommend(state, data, helper, result, inventory):
    """Offer original references only after full read-only validation. No cached approval."""
    if state["route"]["action"] != "collect-evidence":
        return
    io = helper("qa-apply/scripts/mutation_io.py")
    raw = io.file(Path(state["reports"]["apply"]["path"])).read_bytes()
    if io.sha(raw) != data.get("delivery"):
        return
    body = raw.decode("utf-8")
    saved = read(body, io)
    if not saved or not saved["runtime"] or saved["state"] != state["state_id"]:
        return
    observations = data.get("observations") or {}
    package = observations.get("package", {}).get("status", "unknown")
    if package == "mismatch":
        return
    reasons = {"mutations":"bound", "package":package}
    for kind in ("lists", "runs", "coverage"):
        reasons[kind] = "bound" if data.get("runs") else "not-recorded"
    allowed = ["qa-batch:", "qa-individual:"]
    if data.get("runs"):
        scope = helper("test-review/scripts/review_scope.py")
        gate = helper("unit-tests/scripts/coverage_gate.py")
        pair = [Path(state["task"]) / name for name in scope.run_paths(body)["lists"]]
        try:
            selection = gate.lists(Path(state["module"]), inventory, pair, state, membership_only=True)
            if selection["status"] != "ok":
                result.update(status="inspect", reason="incomplete-suites")
                return
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            result.update(status="inspect", reason="check-membership")
            return
        allowed.append("qa-runs:")
    if package in ("verified", "copy-only"):
        allowed.append("qa-package:")
    result.update(status="bound", checks=reasons,
                  references=[s for s in body.splitlines() if s.startswith(tuple(allowed))],
                  reason="same-reviewed-inputs")
