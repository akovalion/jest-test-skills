"""Inspect a standalone module before/after planning. Python 3.9+, no Git required."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata


SKIP_DIRS = {'.git', 'node_modules', 'coverage', '.test-work', '.nyc_output',
             '__pycache__', '.cache', '.pytest_cache', '.jest-cache', '.turbo'}
SKIP_FILES = {'.npmrc', '.netrc', '.DS_Store', 'GIGACODE.local.md'}
TICK = re.compile(rb'(?m)^([ \t]*[-*+][ \t]+)\[([ xX])\]([^\r\n]*)')
CHANGE = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
FOLDER = 'openspec/changes/'
KEEP = {'openspec/specs/.gitkeep', 'openspec/changes/archive/.gitkeep'}


def hidden_file(name):
    key = name.lower()
    return (name in SKIP_FILES or key.startswith('.env')
            or key.endswith(('.log', '.pem', '.key', '.p12', '.pfx', '.crt'))
            or key in {'credentials.json', 'secrets.json', 'id_rsa', 'id_ed25519'})


def digest(path):
    hashed = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 512), b''):
            hashed.update(chunk)
    return hashed.hexdigest()


def norm(value):
    return ' '.join(unicodedata.normalize("NFC", value).split())


def parse_source(text, main):
    """Read the supported OpenSpec headings, retaining bodies as well as names."""
    records, renames = {}, []
    section = req = scenario = fence = None
    for line in text.splitlines():
        fenced = bool(fence)
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
        elif opening := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
            fence = opening[1]
            fenced = True
        if not fenced and line.startswith("## "):
            heading = line[3:].strip()
            section = "MAIN" if main and heading == "Requirements" else None
            match = re.fullmatch(r"(ADDED|MODIFIED|REMOVED|RENAMED) Requirements", heading)
            if not main and match:
                section = match[1]
            req = scenario = None
        elif not fenced and section == "RENAMED":
            match = re.fullmatch(r"\s*[-*+]?\s*(?:\*\*)?(FROM|TO):(?:\*\*)?\s*`?(?:### Requirement: )?([^`]+)`?\s*", line)
            if match:
                renames.append((match[1], norm(match[2])))
        elif not fenced and section and line.startswith("### Requirement: "):
            key = section, norm(line[17:])
            if key in records:
                raise ValueError("Duplicate requirement in source")
            req = records[key] = ([], {})
            scenario = None
        elif not fenced and req and line.startswith("#### Scenario: "):
            name = norm(line[15:])
            if name in req[1]:
                raise ValueError("Duplicate scenario in source")
            scenario = req[1][name] = []
        elif scenario is not None:
            scenario.append(line)
        elif req and not fenced and line.strip():
            req[0].append(line.strip())
    return records, renames


def normalize_explanation(row):
    """Ignore repeated spaces in plain prose only. Paths, quoted literals and expressions stay exact."""
    match = re.fullmatch(r"(.+?«[^»]+» / «[^»]+» - `[^`]+`,)([ A-Za-zА-Яа-яЁё]+\.?)[ ]*", row)
    return match[1] + re.sub(r" {2,}", " ", match[2]) if match else row


def task_hash(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def task_fingerprints(body, change, specs, confirmations):
    """Bind each task to its case, not sibling cases or the checkbox status."""
    heading, cap = "", None
    checked, contracts = [], {}
    for line in body.splitlines():
        if line.startswith("## "):
            heading = line.strip()
            title = re.fullmatch(r'##\s+(?:\d+[.)]?\s+)?(?:Модульные тесты|Интеграционные тесты|unit|integration):\s+(.+?)', heading, re.I)
            cap = title[1].strip(chr(96)) if title else None
        match = re.match(r'^\s*[-+*]\s+\[([ xX])\]\s*(.*)$', line)
        if not match:
            continue
        row = match[2].strip()
        number = re.match(r'(\d+(?:\.\d+)*)', row)
        label = number[1] if number else "?"
        key = re.match(r'\d+(?:\.\d+)*[.)]?\s+«([^»]+)» / «([^»]+)» - `([^`]+)`', row)
        facts = []
        if key and cap:
            row = normalize_explanation(row)
            # Changes to a single period in the explanation do not mark a new task.
            if row.endswith(".") and not row.endswith(".."):
                row = row[:-1]
            requirement, case = norm(key[1]), norm(key[2])
            for prefix in (change + "specs/", "openspec/specs/"):
                path = prefix + cap + "/spec.md"
                if path not in specs:
                    continue
                if isinstance(specs[path], bytes):
                    raw = specs[path]
                    try:
                        specs[path] = parse_source(raw.decode("utf-8-sig"), prefix == "openspec/specs/")[0]
                    except ValueError:
                        # Allow a broken plan to be captured for repair. Lint still rejects it.
                        specs[path] = hashlib.sha256(raw).hexdigest()
                if isinstance(specs[path], str):
                    facts.append(("invalid", specs[path]))
                    break
                for operation in ("MAIN", "ADDED", "MODIFIED", "REMOVED"):
                    requirement_data = specs[path].get((operation, requirement))
                    if requirement_data:
                        description, scenarios = requirement_data
                        block = scenarios.get(case)
                        facts.append((operation, description, "\n".join(block).strip() if block else None))
                if facts:
                    break
            links = re.findall(r"\b(?:OLD|OQ)-\d+\b|`[^`]+`", row[key.end():])
            # A different fault, property, variant list or deferral changes the approved task.
            for field in ("qa-target:", "qa-defer:"):
                if field in row[key.end():]:
                    links.append(field + row[key.end():].partition(field)[2].strip())
            contracts[label] = task_hash([heading, key[0], links, facts])
            # Only the two documented provisional prefixes may disappear on a confirmed OQ.
            if len(facts) == 1 and facts[0][0] in ("ADDED", "MODIFIED"):
                op, description, case_body = facts[0]
                marker = description and re.fullmatch(
                    r"(?:Предварительная гипотеза по коду|Предварительно по факту), (OQ-[0-9]{3,})\. (.+)",
                    description[0])
                if marker and case_body:
                    accepted = [(op, [marker[2], *description[1:]], case_body)]
                    confirmations[label] = dict(question=marker[1],
                        contract=task_hash([heading, key[0], links, accepted]),
                        marked=task_hash([heading, row, accepted]) if match[1] != " " else None)
        if match[1] != " ":
            checked.append([label, task_hash([heading, row, facts])])
    return checked, contracts


def confirmed_snapshot(snapshot, prefix, questions):
    """Compare without a resolved label only. Keep the actual plan ID and evidence unchanged."""
    path = prefix + "tasks.md"
    if questions.get("issues") or questions.get("pending"):
        return snapshot
    labels = {n: item for n, item in snapshot.get("confirmations", {}).get(path, {}).items()
              if item["question"] in questions.get("closed", [])}
    if not labels:
        return snapshot
    contracts = dict(snapshot["contracts"][path])
    contracts.update({n: item["contract"] for n, item in labels.items()})
    marked = [[n, labels.get(n, {}).get("marked") or h] for n, h in snapshot["marked"][path]]
    return dict(snapshot, contracts={**snapshot["contracts"], path: contracts},
                marked={**snapshot["marked"], path: marked})


def changed_contracts(approved, snapshot, prefix):
    """During Apply, new ticks are normal. A new or changed checked contract needs new evidence."""
    path = prefix + "tasks.md"
    if approved["root"] != snapshot["root"] or path not in snapshot.get("contracts", {}):
        raise ValueError("Missing or unrelated task contract snapshot")
    before = approved.get("contracts", {}).get(path, {})
    after = snapshot["contracts"][path]
    return sorted(label for label, _ in snapshot["marked"][path]
                  if label in after and before.get(label) != after[label])


SCRATCH = {"tmp", "var", ".qa-module"}
RUN_FILE = re.compile(r"^(?:tmp|var|\.qa-module)/(?:logs?/|reports?/|runs?/|metrics/|cache/)*"
                      r"(?:record|run|status|progress|timing|metrics|trace)(?:[-_.]\d+)*\.json$", re.I)
RUN_FIELDS = {"run", "runId", "id", "pid", "job", "tool", "status", "event", "phase", "step",
              "attempt", "started", "ended", "timestamp", "time", "startTime", "endTime",
              "createdAt", "updatedAt", "startedAt", "endedAt", "elapsed", "duration", "durationMs"}
# A literal scratch path, a reference to a record, a dynamic module load or a
# filesystem reader makes automatic exclusion unsafe. Never run project code.
RUN_INPUT = re.compile(
    rb"""(?:^|[/\\'"`\s=:])(?:tmp|var|\.qa-module)(?:[/\\'"`])"""
    rb"""|(?:^|[/\\'"`\s])(?:record|run|status|progress|timing|metrics|trace)(?:[-_.]\d+)*\.json"""
    rb"""|['"](?:node:)?fs(?:/|['"])|\b(?:readFile\w*|readdir\w*|createReadStream|require\.context)\b"""
    rb"""|\bglob(?:by|Stream|Iterate)?(?:Sync)?\b"""
    rb"""|\b(?:require(?:\.resolve)?|import)\s*\((?!\s*['"][^'"\r\n]+['"]\s*\))|\*[^*\r\n'"]*\.json""", re.I)
TEXT_INPUTS = {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts',
               '.json', '.yaml', '.yml', '.sh', '.vue', '.svelte', '.md', '.py'}


def run_record(raw):
    """Only flat, well-formed diagnostic records, never arbitrary JSON or fixture trees."""
    def reject_constant(value):
        raise ValueError(value)

    try:
        pairs = json.loads(raw, object_pairs_hook=lambda rows: rows, parse_constant=reject_constant)
        if not isinstance(pairs, list) or not pairs or not all(isinstance(p, tuple) for p in pairs):
            return False
        fields = dict(pairs)
        return (len(fields) == len(pairs) and fields.keys() <= RUN_FIELDS
                and bool(fields.keys() & {"run", "runId", "pid", "timestamp", "startTime", "startedAt", "elapsed"})
                and all(isinstance(v, (str, int, float, bool, type(None))) for v in fields.values()))
    except (ValueError, RecursionError):
        return False


def inventory(root, *, contracts=True):
    files, marked, specs, policies = {}, {}, {}, {}
    records, text_inputs, scan_inputs = {}, [], False
    pending = [root]
    while pending:
        parent = pending.pop()
        entries = sorted(parent.iterdir())
        if parent == root:
            scan_inputs = any(p.name in SCRATCH for p in entries)
        for path in entries:
            rel = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                if rel == 'openspec' or rel.startswith('openspec/'):
                    raise ValueError('Symlink under OpenSpec: ' + rel)
                if path.name not in SKIP_DIRS and not hidden_file(path.name):
                    files[rel] = 'link:' + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
                continue
            if stat.S_ISDIR(mode):
                if path.name not in SKIP_DIRS:
                    pending.append(path)
                continue
            if not stat.S_ISREG(mode):
                raise ValueError('Unsupported file: ' + rel)
            if hidden_file(path.name):
                continue
            active = rel.startswith(FOLDER) and not rel.startswith(FOLDER + 'archive/')
            contract = contracts and (active and path.name in ('tasks.md', 'spec.md', 'design.md')
                                      or rel.startswith('openspec/specs/') and path.name == 'spec.md')
            if scan_inputs and RUN_FILE.fullmatch(rel):
                raw = path.read_bytes()
                if RUN_INPUT.search(raw):
                    scan_inputs = False
                dest = records if scan_inputs and run_record(raw) else files
                dest[rel] = hashlib.sha256(raw).hexdigest()
            elif contract:
                raw = path.read_bytes()
                files[rel] = hashlib.sha256(raw).hexdigest()
                if scan_inputs and RUN_INPUT.search(raw):
                    scan_inputs = False
                if path.name == 'tasks.md':
                    marked[rel] = raw.decode("utf-8")
                elif path.name == 'design.md':
                    # Preserve only the policy, even for an incomplete plan awaiting repair.
                    policies[rel] = "\n".join(line for line in raw.decode("utf-8").splitlines()
                                              if line.strip().startswith("coverage-policy:"))
                else:
                    specs[rel] = raw
            elif (scan_inputs and path.suffix.casefold() in TEXT_INPUTS
                  and path.name not in ('package-lock.json', 'npm-shrinkwrap.json')):
                text_inputs.append((rel, path))
            else:
                files[rel] = digest(path)
    # One walk and one read per file. Only scan contents when a candidate was found.
    for rel, path in text_inputs:
        if records and scan_inputs:
            raw = path.read_bytes()
            files[rel] = hashlib.sha256(raw).hexdigest()
            if RUN_INPUT.search(raw):
                scan_inputs = False
        else:
            files[rel] = digest(path)
    if not scan_inputs:
        files.update(records)
    fingerprints, confirmations = {}, {}
    for path, body in marked.items():
        alternatives = {}
        marked[path], fingerprints[path] = task_fingerprints(body, path[:-len("tasks.md")], specs, alternatives)
        if alternatives:
            confirmations[path] = alternatives
    result = {'version': 2, 'root': str(root), 'files': files, 'marked': marked,
              'contracts': fingerprints, 'coverage_policies': policies}
    if confirmations:
        result['confirmations'] = confirmations
    return result


def scope(name):
    if not CHANGE.fullmatch(name) or name == 'archive':
        raise ValueError('Expected one active kebab-case change id')
    return FOLDER + name + '/'


def planned(rel, prefix):
    if not rel.startswith(prefix):
        return False
    local = rel[len(prefix):]
    return (local in {'.openspec.yaml', 'proposal.md', 'design.md', 'tasks.md'}
            or bool(re.fullmatch(r'specs/(?:[^/]+/)+spec\.md', local)))


def skip_specs(folder):
    """Only recognize the explicit top-level marker. The CLI validates the YAML."""
    meta = folder / '.openspec.yaml'
    if meta.is_symlink():
        raise ValueError('Unexpected metadata symlink')
    if not meta.is_file():
        return False
    fields = re.findall(r'(?m)^skip_specs[ \t]*:[ \t]*([^#\r\n]*)', meta.read_text(encoding='utf-8'))
    if len(fields) > 1:
        raise ValueError('Duplicate skip_specs')
    return bool(fields and fields[0].strip() == 'true')


def plan_id(root, change, snapshot=None):
    """Derive the same id from one fresh module inventory or a direct plan-only check."""
    prefix = scope(change)
    folder = root / prefix
    for part in (root / 'openspec', root / FOLDER, folder):
        if part.is_symlink() or not part.is_dir():
            raise ValueError('Expected a local change folder: ' + str(part))
    def subtree(path, start):
        if snapshot is None:
            return inventory(path, contracts=False)['files']
        return {p[len(start):]: d for p, d in snapshot.items() if p.startswith(start)}

    items = subtree(folder, prefix)
    missing = {'proposal.md', 'design.md', 'tasks.md'} - set(items)
    skip = skip_specs(folder)
    has_delta = any(p.startswith('specs/') and planned(prefix+p, prefix) for p in items)
    if skip and any(p.startswith('specs/') for p in items):
        raise ValueError('skip_specs and delta files conflict')
    if missing or not (skip or has_delta):
        raise ValueError('Incomplete proposal, design, tasks or specs')
    base = root / 'openspec' / 'specs'
    if base.is_symlink():
        raise ValueError('Unexpected main specs symlink')
    sources = subtree(base, 'openspec/specs/') if base.is_dir() else {}
    if skip and not any(p.endswith('/spec.md') for p in sources):
        raise ValueError('Test-only change requires existing main specs')
    items.update({'../specs/'+p: d for p, d in sources.items() if p.endswith('/spec.md')})
    for rel, value in items.items():
        if value.startswith('link:'):
            raise ValueError('Unexpected symlink in change: ' + rel)
    body = (folder / 'tasks.md').read_bytes()
    if hashlib.sha256(body).hexdigest() != items['tasks.md']:
        raise ValueError('Tasks changed during inventory')
    # Applying a task changes its checkbox, not the scope reviewed by a human.
    normalized = TICK.sub(lambda m: m[1]+b'[ ]'+m[3], body)
    items['tasks.md'] = hashlib.sha256(normalized).hexdigest()
    for name in ('config.yaml', 'config.yml'):
        path = root / 'openspec' / name
        if path.is_symlink():
            raise ValueError('Unexpected config symlink')
        if snapshot is None:
            if path.is_file():
                items['../'+name] = digest(path)
        elif 'openspec/' + name in snapshot:
            items['../'+name] = snapshot['openspec/' + name]
    raw = json.dumps([change, items], sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def resumed_skip(base, now, prefix):
    """Only allow appending skip_specs to the original, otherwise empty CLI skeleton."""
    meta = prefix + ".openspec.yaml"
    if (any(p.startswith(prefix) and p != meta for p in base["files"])
            or any(p.startswith(prefix + "specs/") for p in now["files"])):
        return False
    path = Path(now["root"]) / meta
    if path.resolve() != path or path.stat().st_size > 128:
        return False
    raw = path.read_bytes()
    match = re.fullmatch(rb"(schema: spec-driven\r?\ncreated: \d{4}-\d{2}-\d{2}\r?\n)skip_specs: true(?:\r?\n)?", raw)
    return bool(match and hashlib.sha256(match[1]).hexdigest() == base["files"][meta]
                and hashlib.sha256(raw).hexdigest() == now["files"][meta])


def changes(base, now, prefix, init, *, resume_proposal=False):
    if base['version'] not in (1, 2) or base['root'] != now['root'] or now['version'] != 2:
        raise ValueError('Snapshot and module do not match')
    before, after = base['files'], now['files']
    for snapshot in (base, now):
        if prefix + "tasks.md" in snapshot["files"] and prefix + "tasks.md" not in snapshot["marked"]:
            raise ValueError("Missing task snapshot. Capture the full snapshot before editing.")
    result = {'plan': [], 'outside': [], 'removed': [], 'new_checked': []}
    for path in sorted(before.keys() | after.keys()):
        if path not in after:
            result['removed'].append(path)
        elif before.get(path) != after[path]:
            ok = planned(path, prefix)
            if init and path == 'openspec/config.yaml' and path not in before:
                ok = True
            if init and path in KEEP and path not in before:
                ok = after[path] == hashlib.sha256(b'').hexdigest()
            if path == prefix+'.openspec.yaml' and path in before:
                ok = resume_proposal and resumed_skip(base, now, prefix)
            result['plan' if ok else 'outside'].append(path)
    for path, hashes in now['marked'].items():
        if path != prefix + "tasks.md":
            continue
        if base["version"] == 1 and hashes:
            if before.get(path) == after[path] and not any(p.endswith("/spec.md") for p in result['plan']):
                continue
            raise ValueError("Старый снимок без связей сценариев. Сверьте выполненные задачи до Update.")
        extra = (collections.Counter(map(tuple, hashes))
                 - collections.Counter(map(tuple, base['marked'].get(path, []))))
        if extra:
            result['new_checked'].append({'file': path, 'count': sum(extra.values()),
                                          'tasks': sorted(label for label, _ in extra)})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for mode in ('start', 'check', 'id'):
        sub = commands.add_parser(mode)
        sub.add_argument('module', type=Path)
        if mode != 'start':
            sub.add_argument('change')
        if mode != 'id':
            sub.add_argument('snapshot', type=Path)
        if mode == 'check':
            sub.add_argument('--init', action='store_true', help='Allow a new config and empty init markers')
    args = parser.parse_args()
    root = args.module.resolve(strict=True)
    if not root.is_dir() or root == root.parent:
        raise ValueError('Select a module directory')
    if args.action == 'id':
        print(json.dumps({'change': args.change, 'plan_id': plan_id(root, args.change)}))
        return 0
    file = args.snapshot.resolve()
    if args.snapshot.is_symlink() or file == root or root in file.parents:
        raise ValueError('Keep snapshots outside the module and avoid symlinks')
    if args.action == 'start':
        state = inventory(root)
        with file.open('x', encoding='utf-8') as stream:
            json.dump(state, stream, sort_keys=True)
        print(json.dumps({'files': len(state['files']), 'snapshot': str(file)}))
        return 0
    prefix = scope(args.change)
    base = json.loads(file.read_text(encoding='utf-8'))
    now = inventory(root)
    result = changes(base, now, prefix, args.init)
    blocked = any(result[k] for k in ('outside', 'removed', 'new_checked'))
    result['plan_id'] = plan_id(root, args.change, now['files'])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(blocked)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        print('Check unavailable: ' + str(err), file=sys.stderr)
        sys.exit(2)
