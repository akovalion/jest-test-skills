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


def inventory(root):
    files, marked = {}, {}
    pending = [root]
    while pending:
        parent = pending.pop()
        for path in sorted(parent.iterdir()):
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
            files[rel] = digest(path)
            if rel.startswith(FOLDER) and path.name == 'tasks.md':
                marked[rel] = sorted(
                    hashlib.sha256(m[3].strip()).hexdigest()
                    for m in TICK.finditer(path.read_bytes()) if m[2] != b' ')
    return {'version': 1, 'root': str(root), 'files': files, 'marked': marked}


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


def plan_id(root, change):
    prefix = scope(change)
    folder = root / prefix
    for part in (root / 'openspec', root / FOLDER, folder):
        if part.is_symlink() or not part.is_dir():
            raise ValueError('Expected a local change folder: ' + str(part))
    items = inventory(folder)['files']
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
    sources = inventory(base)['files'] if base.is_dir() else {}
    if skip and not any(p.endswith('/spec.md') for p in sources):
        raise ValueError('Test-only change requires existing main specs')
    items.update({'../specs/'+p: d for p, d in sources.items() if p.endswith('/spec.md')})
    for rel, value in items.items():
        if value.startswith('link:'):
            raise ValueError('Unexpected symlink in change: ' + rel)
    body = (folder / 'tasks.md').read_bytes()
    # Applying a task changes its checkbox, not the scope reviewed by a human.
    normalized = TICK.sub(lambda m: m[1]+b'[ ]'+m[3], body)
    items['tasks.md'] = hashlib.sha256(normalized).hexdigest()
    for name in ('config.yaml', 'config.yml'):
        path = root / 'openspec' / name
        if path.is_symlink():
            raise ValueError('Unexpected config symlink')
        if path.is_file():
            items['../'+name] = digest(path)
    raw = json.dumps([change, items], sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def changes(base, now, prefix, init):
    if base['version'] != 1 or base['root'] != now['root']:
        raise ValueError('Snapshot and module do not match')
    before, after = base['files'], now['files']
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
                ok = False
            result['plan' if ok else 'outside'].append(path)
    for path, hashes in now['marked'].items():
        extra = (collections.Counter(hashes)
                 - collections.Counter(base['marked'].get(path, [])))
        if extra:
            result['new_checked'].append({'file': path, 'count': sum(extra.values())})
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
    result = changes(base, inventory(root), prefix, args.init)
    blocked = any(result[k] for k in ('outside', 'removed', 'new_checked'))
    result['plan_id'] = plan_id(root, args.change)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(blocked)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        print('Check unavailable: ' + str(err), file=sys.stderr)
        sys.exit(2)
