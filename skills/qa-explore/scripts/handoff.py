"""Read local OpenSpec and external reports. Never runs project code or writes files."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
source = Path(__file__).resolve().with_name('plan_check.py')
spec = importlib.util.spec_from_file_location('plan_check', source)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)
oq_spec = importlib.util.spec_from_file_location('questions', source.with_name('questions.py'))
oq = importlib.util.module_from_spec(oq_spec)
oq_spec.loader.exec_module(oq)
audit_spec = importlib.util.spec_from_file_location('preflight', source.with_name('preflight.py'))
audit = importlib.util.module_from_spec(audit_spec)
audit_spec.loader.exec_module(audit)
ROLES = ('plan', 'begin', 'apply', 'tests', 'verify')
PATTERN = re.compile(r'(\d{4,})-(plan|begin|apply|tests|verify)-([a-f0-9]{16})-([a-f0-9]{16})-([a-f0-9]{16})\.md')
VERDICTS = {'plan': {'ok', 'changes', 'limited'}, 'begin': {'started'},
            'apply': {'done', 'partial'}, 'tests': {'ok', 'changes', 'limited'},
            'verify': {'final', 'discussion', 'blocked', 'review-plan', 'review-tests'}}


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def local(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Check path without symlinks: ' + str(path))
    return path


def helper(name):
    script = local(source.parents[2] / name)
    spec = importlib.util.spec_from_file_location(script.stem, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reports(task):
    last, chain = 0, {}
    if task.exists():
        entries = []
        for p in task.iterdir():
            match = PATTERN.fullmatch(p.name)
            if match:
                entries.append((int(match[1]), p, match))
            elif re.match(r'\d+-(plan|begin|apply|tests|verify)\b', p.name):
                raise ValueError('Unexpected report name: ' + str(p))
        for seq, p, m in sorted(entries):
            if seq <= last or not local(p).is_file():
                raise ValueError('Conflicting report number or path: ' + str(p))
            last, role = seq, m[2]
            for key in ROLES[ROLES.index(role):]:
                chain.pop(key, None)
            chain[role] = dict(path=str(p), plan=m[3], files=m[4], state=m[5])
        for role, row in chain.items():
            with Path(row['path']).open(encoding='utf-8') as f:
                verdict = f.readline(128).strip()
                if verdict not in VERDICTS[role] or not any(line.strip() for line in f):
                    raise ValueError('Incomplete report: ' + row['path'])
                row['result'] = verdict
            if role in ('plan', 'tests') and 'qa-proof: ' in Path(row['path']).read_text(encoding='utf-8'):
                proof = helper('test-review/scripts/review_scope.py').receipt(Path(row['path']))
                if not proof or proof['result'] != verdict:
                    raise ValueError('Damaged review receipt')
    return last, chain


def inspect(root, change=None):
    if root == root.parent or not root.is_dir():
        raise ValueError('Specify one module directory')
    package = local(root / 'package.json')
    name = json.loads(package.read_text(encoding='utf-8')).get('name') if package.exists() else None
    changes = local(root / pc.FOLDER)
    active = []
    if changes.exists():
        for item in sorted(changes.iterdir()):
            if item.name != 'archive' and not item.name.startswith('.') and local(item).is_dir():
                pc.scope(item.name)
                active.append(item.name)
    base = dict(module=str(root), package=name, active=active)
    if change is None:
        if len(active) > 1:
            return dict(base, review_mode='choose-change')
        if active:
            change = active[0]
        else:
            stem = re.sub('[^a-z0-9]+', '-', (name or root.name).lower()).strip('-')
            if not stem:
                return dict(base, review_mode='choose-name')
            change = stem + '-spec'
    prefix = pc.scope(change)
    folder = local(root / prefix)
    work = Path(os.environ.get('QA_WORK_ROOT', str(root.parent / '.test-work')))
    if not work.is_absolute() or work == root or root in work.parents:
        raise ValueError('Choose an absolute work root outside the module')
    task = local(work / root.name / change)
    base.update(change=change, directory=str(folder), task=str(task))
    if change not in active:
        archive = local(changes / 'archive')
        archived = archive.is_dir() and any(archive.glob('????-??-??-' + change))
        return dict(base, review_mode='archived' if archived else 'no-change')
    required = ('proposal.md', 'design.md', 'tasks.md')
    skip = pc.skip_specs(folder)
    base['spec_source'] = 'main' if skip else 'delta'
    if not all(local(folder / f).is_file() for f in required) or not (
            skip or any(local(folder / 'specs').glob('**/spec.md'))):
        return dict(base, review_mode='incomplete')
    inventory = pc.inventory(root)['files']
    pid = pc.plan_id(root, change)
    base['questions'] = oq.inspect_questions(folder, task)
    fid = fingerprint([str(root), {p: d for p, d in inventory.items() if not p.startswith(prefix)}])
    sid = fingerprint([pid, fid, inventory[prefix + 'tasks.md']])
    last, chain = reports(task)
    paths = {r: str(task / f'{last+1:04d}-{r}-{pid}-{fid}-{sid}.md') for r in ROLES}
    current = []
    for role in ROLES:
        row = chain.get(role)
        if not row or row['plan'] != pid:
            break
        if role in ('apply', 'tests', 'verify') and row['state'] != sid:
            break
        if role == 'plan' and row['files'] != fid and (
                'begin' not in chain or chain['begin']['files'] != row['files']
                or chain['begin']['plan'] != pid):
            break
        if role == 'begin' and (row['files'] != chain['plan']['files']
                                or chain['plan']['result'] != 'ok'):
            break
        if role == 'verify' and row['result'] == 'final':
            if (base['questions']['block_archive'] or chain['apply']['result'] != 'done'
                    or chain['tests']['result'] != 'ok'):
                break
            gate = helper('unit-tests/scripts/coverage_gate.py').check(base, inventory)
            claims = [line for line in Path(row['path']).read_text(encoding='utf-8').splitlines()
                      if line.startswith('coverage-receipt:')]
            if gate['status'] != 'ok' or claims != ['coverage-receipt: ' + gate['receipt']]:
                base['coverage'] = gate['status'] if gate['status'] != 'ok' else 'stale-receipt'
                break
            try:
                evidence = helper('unit-tests/scripts/verify_evidence.py')
                check = dict(base, reports=chain, files_id=fid, plan_id=pid, state_id=sid, current=current)
                if not evidence.current(check, Path(row['path']).read_text(encoding='utf-8')):
                    base['evidence'] = 'stale'
                    break
            except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError, RuntimeError, OverflowError):
                base['evidence'] = 'unverified'
                break
        current.append(role)
    # A previous review may have been readable but not demonstrably independent.
    # A request to recheck only narrows the work allowed by existing evidence.
    verify = chain.get('verify', {})
    if verify.get('state') == sid and verify.get('result') == 'review-plan':
        current = []
    elif verify.get('state') == sid and verify.get('result') == 'review-tests':
        current = [role for role in current if role not in ('tests', 'verify')]
    mode = 'tests' if 'apply' in current else 'resume-apply' if 'begin' in current else 'plan'
    return dict(base, plan_id=pid, files_id=fid, state_id=sid, review_mode=mode,
                current=current, reports=chain, next=paths)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--module', type=Path, default=Path.cwd())
    parser.add_argument('--change')
    parser.add_argument('--workspace', type=Path, help='Explicitly permitted workspace containing the module')
    args = parser.parse_args()
    module = args.module.resolve(strict=True)
    roots = [module]
    if args.workspace:
        workspace = args.workspace.resolve(strict=True)
        if workspace != module and workspace not in module.parents:
            raise ValueError('Workspace does not contain the module')
        roots.append(workspace)
    state = inspect(module, args.change)
    managed = Path.home().resolve() / '.gigacode' / 'skills'
    personal = source.parents[2] == managed
    state['preflight'] = audit.Audit().inspect(managed, roots, personal=personal)
    print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as err:
        sys.exit('Check unavailable: ' + str(err))
