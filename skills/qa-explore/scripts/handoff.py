"""Read local OpenSpec and external reports. Never runs project code or writes files."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True
source = Path(__file__).resolve().with_name('plan_check.py')
_modules = {}
_self = sys.modules.get(__name__) if __name__ == '__main__' else None
KIT_VERSION = "2026.12.29.2"
RECEIPT_VERSION = 4
ROLES = ('plan', 'begin', 'apply', 'tests', 'verify')
PATTERN = re.compile(r'(\d{4,})-(plan|begin|apply|tests|verify)-([a-f0-9]{16})-([a-f0-9]{16})-([a-f0-9]{16})\.md')
VERDICTS = {'plan': {'ok', 'changes', 'limited'}, 'begin': {'started'},
            'apply': {'done', 'partial'}, 'tests': {'ok', 'changes', 'limited'},
            'verify': {'final', 'discussion', 'blocked', 'review-plan', 'review-tests'}}


def timing(started, wait=None):
    """Keep unknown waits unknown. All stages and reviews use the same second boundaries."""
    now = int(time.time())
    if started is not None and not (type(started) is int and 0 < started <= now):
        raise ValueError("Check the actual start time")
    seconds = now - started if started else None
    if wait is not None and not (type(wait) is int and seconds is not None and 0 <= wait <= seconds):
        raise ValueError("Check measured wait time")
    return dict(started=started, ended=now, seconds=seconds, wait=wait,
                work=seconds - wait if wait is not None else None)


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def local(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Check path without symlinks: ' + str(path))
    return path


def _identity(script):
    stat = local(script).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def helper(name):
    """Share only installed Python code within this command. Never retain module evidence."""
    root = source.parents[2]
    script = root / name
    if root not in script.parents or script.suffix != '.py' or script.parent.name != 'scripts':
        raise ValueError('Expected an installed helper')
    identity = _identity(script)
    if script in _modules:
        previous, module = _modules[script]
        if previous != identity:
            raise ValueError('Installed helper changed during command: ' + script.name)
        return module
    entry = sys.modules.get("__main__")
    if (_self is not None and getattr(entry, "handoff", None) is _self
            and getattr(entry, "__file__", None) == str(script)):
        _modules[script] = identity, entry
        return entry
    spec = importlib.util.spec_from_file_location(script.stem, script)
    module = importlib.util.module_from_spec(spec)
    if _self is not None:
        module.handoff = _self
    spec.loader.exec_module(module)
    if _identity(script) != identity:
        raise ValueError('Installed helper changed while loading: ' + script.name)
    _modules[script] = identity, module
    return module


pc = helper('qa-explore/scripts/plan_check.py')
oq = helper('qa-explore/scripts/questions.py')
audit = helper('qa-explore/scripts/preflight.py')


def show_path(state, name):
    """Only offer simple relative paths inside T. Other names still work with fresh Verify."""
    rel = Path(name)
    if (not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./ -]*\.json", name)
            or rel.as_posix() != name or any(p in pc.SKIP_DIRS or p == '..' or pc.hidden_file(p) for p in rel.parts)):
        return None
    return local(Path(state['task']) / rel)


def show_token(state, name, checksum):
    binding = [state["module"], state["change"], state["state_id"], name, checksum]
    return hashlib.sha256(json.dumps(binding).encode()).hexdigest() + ":" + name


def show_reference(body):
    lines = [line[9:] for line in body.splitlines() if line.startswith('qa-show: ')]
    if len(lines) == 1:
        checksum, _, name = lines[0].partition(':')
        if re.fullmatch('[a-f0-9]{64}', checksum) and name:
            return name, checksum
    return None, None


def show_candidate(state, inventory, reference):
    """A hint for Verify only. A missing or stale hint never revokes a review."""
    if (state.get("route", {}).get("action") not in ("qa-verify", "inspect-verify")
            or "tests" not in state["current"] or state["reports"]["tests"]["result"] != "ok"
            or state["reports"]["apply"]["result"] != "done" or state["questions"]["block_archive"]):
        return None
    try:
        name, checksum = reference
        path = show_path(state, name)
        if not path or not path.is_file() or not 0 < path.stat().st_size <= 64 * 1024**2:
            return None
        stamp = path.stat().st_mtime_ns
        root, prefix = Path(state["module"]), pc.scope(state["change"])
        if any((root / p).stat().st_mtime_ns > stamp for p in inventory if spec_input(p, prefix)):
            return None
        if pc.digest(path) == checksum:
            return name
    except (OSError, ValueError, RuntimeError):
        return None


def spec_input(path, prefix):
    return path != prefix + "tasks.md" and (path.startswith((prefix, "openspec/specs/"))
            or path in ("openspec/config.yaml", "openspec/config.yml"))


def start_proof(path, body, plan_digest, snapshot):
    """Bind the recorded consent, its plan and exact pre-edit snapshot to this start."""
    return fingerprint([path.name, body.rstrip("\n"), plan_digest, pc.digest(local(snapshot))])


def discussion_proof(path, body, chain, clock):
    """Bind the discussion text to the exact independent review and its preceding delivery."""
    data = [KIT_VERSION, path.name, body.rstrip("\n"), clock,
            [chain.get(role, {}).get("digest") for role in ROLES[:-1]]]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def reports(task, history=None, *, context=None):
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
            if history is not None:
                history.setdefault(role, []).append((seq, p))
            for key in ROLES[ROLES.index(role):]:
                chain.pop(key, None)
            chain[role] = dict(path=str(p), plan=m[3], files=m[4], state=m[5])
        for role, row in chain.items():
            raw = Path(row['path']).read_bytes()
            body = raw.decode('utf-8').replace('\r\n', '\n')
            verdict, _, details = body.partition('\n')
            if verdict.strip() not in VERDICTS[role] or not details.strip():
                raise ValueError('Incomplete report: ' + row['path'])
            row.update(result=verdict.strip(), digest=hashlib.sha256(raw).hexdigest())
            if role == 'verify' and row["result"] == "discussion":
                note, marker, record = body.rstrip("\n").rpartition("\nqa-time: ")
                try:
                    clock = json.loads(record) if marker else {}
                    token = clock.pop("discussion_proof", None) if isinstance(clock, dict) else None
                    row["verified_discussion"] = bool(token and
                        token == discussion_proof(Path(row["path"]), note, chain, clock))
                except (TypeError, ValueError):
                    row["verified_discussion"] = False
            if role == 'apply' and context is not None:
                context['reference'] = show_reference(body)
            if role == 'begin':
                snapshot = task / ('before-' + Path(row['path']).stem + '.json')
                body_text, marker, token = body.rstrip('\n').rpartition('\nbegin-proof: ')
                approved = chain.get('plan', {})
                try:
                    row['verified_start'] = bool(marker and 'review_inputs' in approved
                        and body_text.endswith('\nsnapshot: ' + snapshot.name)
                        and token == start_proof(Path(row['path']), body_text, approved['digest'], snapshot))
                except (OSError, ValueError, RuntimeError):
                    row['verified_start'] = False
            if role in ('plan', 'tests') and 'qa-proof: ' in body:
                proof = helper('test-review/scripts/review_scope.py').receipt(Path(row['path']), body)
                if not proof or proof['result'] != row['result']:
                    raise ValueError('Damaged review receipt')
                if role == 'tests' and context is not None and proof.get('verified'):
                    mutation = proof.get('mutations') or {}
                    context["targets"] = mutation.get("scenarios", mutation.get("targets", []))
                if proof.get("schema") != RECEIPT_VERSION or proof.get("kit") != KIT_VERSION:
                    row["incompatible"] = True
                if 'categories' in proof:
                    row['categories'] = proof['categories']
                if role == 'tests' and (proof.get('observations') or {}).get('package', {}).get('status') == 'mismatch':
                    row['package_mismatch'] = True
                anchor = proof.get('baseline')
                if proof.get('mode') == 'focus' and anchor:
                    name = anchor.get('name')
                    parent = next((p for _, p, m in entries if p.name == name and m[2] == role), None)
                    if not parent or pc.digest(local(parent)) != anchor.get('digest'):
                        row['baseline_lost'] = True
                        continue
                if role == 'plan' and 'fixed' in proof:
                    row['review_inputs'] = {k[3:]: v for k, v in proof['fixed'].items() if k.startswith('/T/')}
                row['confirmed'] = bool(not proof.get('open') and (
                    (role == 'plan' and 'review_inputs' in row and proof.get('plan_valid')
                     and proof.get('coverage') in ('defined', 'discussion')) or
                    (role == 'tests' and proof.get('verified') and proof.get('mutations')
                     and proof.get('delivery') == chain.get('apply', {}).get('digest'))))
    return last, chain


def blocking_fixes(report):
    categories = report.get("categories", {})
    return any(categories.get(k) for k in ("test_fixes", "plan_fixes", "unclassified"))


def recheck(state, diagnostics=None, *, prepared=None, reuse=None):
    """Is the reviewed input unchanged? Keeping a limitation does not mean approving it."""
    if "tests" not in state["current"] or state["questions"].get("pending") or state["questions"].get("issues"):
        return None
    if "categories" not in state["reports"]["tests"]:
        return False
    if "verify" in state["current"] and state["reports"]["verify"]["result"] == "final":
        return True
    try:
        info, data = helper("test-review/scripts/review_scope.py").prepare(
            Path(state["module"]), state["change"], expect="tests", prepared=prepared)
        if diagnostics is not None:
            diagnostics.update(info.get("diagnostic") or {})
            if (info.get("observations") or {}).get("package", {}).get("status") == "mismatch":
                diagnostics["package_mismatch"] = True
        same = (info["mode"] == "existing" and info["report"] == state["reports"]["tests"]["path"]
                and (info["result"] != "ok" or info.get("evidence_ok") is True))
        if same and reuse is not None and info.get("evidence_ok") and not blocking_fixes(state["reports"]["tests"]):
            helper("qa-explore/scripts/evidence.py").recommend(state, data, helper, reuse, prepared[1])
        return same
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


def reviewed_limit(state, diagnostic):
    """Only a fresh, explicit limitation can carry a disclosed loss into discussion."""
    damaged = [v for v in diagnostic.get("integrity", {}).values() if v != "intact"]
    tests = state["reports"].get("tests", {})
    if (tests.get("package_mismatch") or diagnostic.get("package_mismatch")
            or diagnostic.get("integrity", {}).get("package", "intact") != "intact"):
        return False
    return not damaged or (tests.get("result") == "limited" and "unavailable" not in damaged
                           and bool(tests.get("categories", {}).get("evidence")))


def resolved(state, unchanged, diagnostic, active=False):
    """Same priority at handoff, review, Verify and audit. Never infer approval from a route."""
    route = state["route"]
    if active:
        return dict(action="recover-mutation", reason="Сначала восстановите исходник по журналу.")
    if route["action"] in ("qa-update", "check-apply", "inspect-findings", "review-plan", "qa-apply"):
        return route
    broken = [k for k, v in diagnostic.get("integrity", {}).items() if v != "intact"]
    if broken:
        # An obsolete published opinion must be revisited before it can guide another delivery.
        recall = unchanged is False and ("verify" in state["current"] or
                                        state["reports"].get("tests", {}).get("result") == "ok")
        return dict(action="review-tests" if recall else "collect-evidence",
                    reason="Сначала сверьте исходные файлы Apply. Проблема в " +
                    ", ".join(sorted(broken)) + ". Не сдавайте прежний Verify.")
    if unchanged is False:
        return dict(action="review-tests", reason="Прежнее заключение неактуально. Сверьте данные в независимом test-review до Verify.")
    if diagnostic.get("package_mismatch"):
        return dict(action="collect-evidence", reason="Сверьте новую копию и состав поставки до передачи в CR.")
    if diagnostic.get("failed") == "runtime" and route["action"] == "collect-evidence":
        return dict(action="collect-evidence", reason="Сверьте среду автора и рецензента без Jest. Не повторяйте Apply без новых фактов.")
    return route


def cr_decision(state, unchanged, diagnostic, active=False):
    """Only the live Verify may authorize discussion. A team answer comes after handoff."""
    reports = state["reports"]
    q = state["questions"]
    if "verify" in state["current"] and reports["verify"]["result"] == "blocked" and not active:
        return "blocked"
    if (active or unchanged is not True or "verify" not in state["current"] or
            state.get("needs_update") or q.get("pending") or q.get("issues") or q.get("incoming_answer") or
            blocking_fixes(reports.get("tests", {})) or not reviewed_limit(state, diagnostic)):
        return "unconfirmed"
    verdict = reports["verify"]["result"]
    return verdict if verdict in ("discussion", "final", "blocked") else "unconfirmed"


def cr_message(decision, questions):
    if decision == "discussion":
        return ("Можно открыть CR на Хабе для обсуждения. " +
                ("Передайте в этом CR открытые вопросы из design.md. Ответы нужны после передачи. "
                 if questions else "") + "Укажите технические ограничения. Архив пока недоступен.")
    if decision == "final":
        return "Техническая проверка пройдена. Можно подготовить CR. Для архива нужно отдельное решение."
    if decision == "blocked":
        return "Передача в CR заблокирована. Разберите причину Verify."
    return "Готовность к CR не подтверждена."


def route(chain, current, questions, pid):
    """Advice only. Never promote a report or make an outdated version current."""
    def step(action, reason):
        return dict(action=action, reason=reason)

    plan = chain.get('plan', {})
    verify = chain.get('verify', {})
    if questions.get('incoming_answer'):
        return step('qa-update', 'Сверьте T/answers.md с решением в design.md. Проверьте и отсутствие прежнего ответа.')
    if questions.get('issues') or questions.get('pending'):
        return step('qa-update', 'До ревью разберите новые вопросы или ошибки их оформления.')
    if 'plan' not in current:
        if plan and plan['plan'] != pid:
            return step('review-plan', 'Версия плана изменилась. Сверить изменения и решения до ревью плана.')
        if 'apply' in chain and 'begin' not in chain:
            return step('check-apply', 'Есть отчёт Apply без начала для этой версии. Сверить снимок и согласование.')
        if plan:
            return step('review-plan', 'Изменились файлы до начала работ или Verify запросил проверку плана.')
        return step('review-plan', 'Для этой версии нет независимого ревью плана.')
    if plan['result'] != 'ok':
        groups = plan.get('categories', {})
        if groups.get('unclassified'):
            return step('inspect-findings', 'По старому отчёту определи адресата каждого замечания до правок.')
        if groups.get('team_decision') and not any(groups.get(k) for k in ('plan_fixes', 'evidence', 'unclassified')):
            return step('team-decision', 'Собрать решения команды до изменения плана.')
        return step('qa-update', 'План не принят. Разобрать открытые замечания и ограничения.')
    if 'begin' not in current:
        if 'apply' in chain or 'begin' in chain:
            return step('check-apply', 'Нет связанного начала Apply. Проверить объём и согласование, не восстанавливать согласие задним числом.')
        return step('qa-apply', 'План принят. До записи согласовать объём и зафиксировать начало.')
    if 'apply' not in current:
        if 'tests' in chain and 'apply' not in chain:
            return step('check-apply', 'Есть ревью без сдачи Apply. Сверьте цепочку и восстановите исходный отчёт.')
        # A file edit does not resolve a plan defect or supply an outstanding team decision.
        prior = chain.get('tests', {})
        groups = prior.get('categories', {})
        if prior.get('plan') == pid and prior.get('result') in ('changes', 'limited'):
            if groups.get('plan_fixes'):
                return step('qa-update', 'Есть незакрытые замечания к контракту. Сверьте план до реализации.')
            if groups.get('team_decision') and not any(groups.get(name) for name in
                    ('test_fixes', 'evidence', 'unclassified')):
                return step('team-decision', 'Сверьте изменения и получите недостающие решения команды.')
        if 'apply' in chain:
            return step('qa-apply', 'После сдачи изменились файлы или отметки. Сверить с исходным снимком.')
        return step('qa-apply', 'Начало есть, отчёт Apply ещё не сдан. Продолжить по журналу.')
    if 'tests' not in current:
        return step('review-tests', 'Есть актуальный Apply. Требуется независимая проверка тестов.')
    tests = chain['tests']
    if 'verify' in current and verify['result'] == 'blocked' and not blocking_fixes(tests):
        return step('inspect-verify', 'Передача в CR заблокирована. Сверьте причину Verify.')
    owner = 'Вопросы передаются владельцу в самом CR на Хабе. После ответов перейдите к qa-update.'
    if tests.get("package_mismatch") and not blocking_fixes(tests):
        return step('collect-evidence', 'Состав расходится с модулем. Сверьте новую копию до передачи в CR.')
    if tests['result'] != 'ok':
        groups = tests.get('categories', {})
        if not any(groups.values()) or groups.get('unclassified'):
            return step('inspect-findings', 'По отчёту нужно определить, кому адресованы замечания.')
        if groups.get('plan_fixes'):
            return step('qa-update', 'Нужны исправления контракта.')
        if groups.get('test_fixes'):
            return step('qa-apply', 'Исправить замечания к тестам в согласованном объёме.')
        if groups.get('evidence'):
            if 'verify' in current and verify['result'] == 'discussion':
                return step('collect-evidence', 'Ограничения учтены в Verify для обсуждения. Дополните Apply при появлении новых данных.')
            return step('collect-evidence', 'Дополните только недостающие данные после сверки разрешений. Если они недоступны, можно оценить готовность к обсуждению через qa-verify.')
        if 'verify' not in current:
            return step('qa-verify', 'Правок тестов нет. Оценить возможность обсуждения с ограничениями.')
        return step('team-decision', owner)
    if 'verify' not in current and chain['apply']['result'] == 'partial':
        return step('collect-evidence', 'При наличии новых данных дополните частичную сдачу. Для обсуждения ограничений доступен qa-verify.')
    if 'verify' not in current:
        return step('qa-verify', 'Сверить актуальные результаты и готовность к обсуждению.')
    if verify['result'] == 'final':
        return step('complete', 'Проверка завершена. Архив только по отдельному запросу.')
    if questions['open'] and verify['result'] == 'discussion':
        return step('team-decision', owner)
    if chain['apply']['result'] == 'partial' and verify['result'] == 'discussion':
        return step('collect-evidence', 'При наличии новых доказательств дополнить частичную сдачу. Не повторять принятые проверки без оснований.')
    return step('inspect-verify', 'Разобрать ограничения Verify до следующего этапа.')


def chat_for(action):
    if action in ("review-plan", "review-tests", "inspect-findings"):
        return "independent-review"
    if action == "qa-update":
        return "plan-author"
    if action in ("qa-apply", "collect-evidence", "check-apply", "recover-mutation", "qa-verify", "inspect-verify"):
        return "implementation-author"
    return "team"


def drafts(task, key=None):
    names = sorted(p.name for p in task.glob("apply-draft-*.md")
                   if re.fullmatch(r"apply-draft-[a-f0-9]{16}\.md", p.name)
                   and not p.is_symlink() and p.is_file())
    current = "apply-draft-" + key + ".md" if key else None
    return dict(current=current if current in names else None, previous=[n for n in names if n != current])


def delivery_key(state):
    return fingerprint([state['next']['apply'], state['reports'], state['questions']])


def locate(root, change=None):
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
    return base


def update_path(task, sid, start):
    return local(task / 'stage-times' / ('update-' + sid + '-' + start['digest'][:16] + '.json'))


def checked_update(task, pid, start, sid):
    path = update_path(task, sid, start)
    if not path.is_file():
        return False
    data = json.loads(path.read_text(encoding='utf-8'))
    return (data.get('stage') == 'update' and data.get('plan') == pid
            and data.get('begin') == start['digest'] and data.get('state') == sid)


def inspect(root, change=None, *, capture_files=None, capture_snapshot=None, history=None, for_chat=False,
            task_status=False, refresh=True):
    base = locate(root, change)
    if "review_mode" in base:
        return base
    change = base["change"]
    prefix = pc.scope(change)
    folder, task = Path(base["directory"]), Path(base["task"])
    snapshot = pc.inventory(root, contracts=capture_snapshot is not None)
    inventory = snapshot['files']
    if capture_snapshot is not None:
        capture_snapshot.update(snapshot)
    if capture_files is not None:
        capture_files.update(inventory)
    pid = pc.plan_id(root, change, inventory)
    base['questions'] = oq.inspect_questions(folder, task)
    fid = fingerprint([str(root), {p: d for p, d in inventory.items() if not p.startswith(prefix)}])
    sid = fingerprint([pid, fid, inventory[prefix + 'tasks.md']])
    if (refresh or for_chat) and history is None:
        history = {}
    context = {} if for_chat else None
    last, chain = reports(task, history, context=context)
    plan = chain.get('plan', {})
    start = chain.get('begin', {})
    approved = plan.get('review_inputs', {}) if plan.get('plan') == pid else {}
    answer = local(task / 'answers.md')
    if (pc.digest(answer) if answer.is_file() else None) != approved.get('answers.md'):
        base['questions'].update(pending=True, incoming_answer=True, block_archive=True)
    if answer.exists() and not answer.is_file():
        raise ValueError('Expected an ordinary answers.md')
    inputs = local(task / 'inputs.md')
    source_drift = (plan.get('plan') == pid and 'review_inputs' in plan and
                    (pc.digest(inputs) if inputs.exists() else None) != approved.get('inputs.md'))
    if start and start['plan'] != pid and not checked_update(task, pid, start, sid):
        base['needs_update'] = True
    paths = {r: str(task / f'{last+1:04d}-{r}-{pid}-{fid}-{sid}.md') for r in ROLES}
    current = []
    for role in ROLES:
        row = chain.get(role)
        if not row or row['plan'] != pid:
            break
        if role in ('apply', 'tests', 'verify') and row['state'] != sid:
            break
        if row.get("incompatible"):
            base["version_issue"] = role
            break
        if row.get('baseline_lost'):
            break
        if role in ('plan', 'tests') and row['result'] == 'ok' and not row.get('confirmed'):
            break
        if role == 'plan' and row['files'] != fid and (
                'begin' not in chain or chain['begin']['files'] != row['files']
                or chain['begin']['plan'] != pid):
            break
        if role == 'plan' and source_drift:
            break
        if role == 'plan' and not start and row['state'] != sid:
            break
        if role == 'begin' and (row['files'] != chain['plan']['files']
                                or chain['plan']['result'] != 'ok'
                                or not row.get('verified_start')):
            break
        if role == 'verify' and row['result'] == 'discussion':
            if blocking_fixes(chain.get("tests", {})) or chain.get("tests", {}).get("package_mismatch"):
                break
            if not row.get("verified_discussion"):
                base["stale_verdict"] = "discussion"
                break
        if role == 'verify' and row['result'] == 'final':
            if (base['questions']['block_archive'] or chain['apply']['result'] != 'done'
                    or chain['tests']['result'] != 'ok'):
                break
            try:
                evidence = helper('unit-tests/scripts/verify_evidence.py')
                check = dict(base, reports=chain, files_id=fid, plan_id=pid, state_id=sid, current=current)
                report = local(Path(row['path']))
                body = report.read_text(encoding='utf-8')
                issue = evidence.final_issue(check, body, inventory=inventory)
                if issue:
                    base.update(issue)
                    break
                if local(report).read_text(encoding='utf-8') != body:
                    base['evidence'] = 'stale'
                    break
            except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError, RuntimeError, OverflowError):
                base['evidence'] = 'unverified'
                break
        current.append(role)
    # A previous review may have been readable but not demonstrably independent.
    # A request to recheck only narrows the work allowed by existing evidence.
    verify = chain.get('verify', {})
    # reports() evicts a recall when its replacement review is published.
    # A test edit is not a new independent review of the plan.
    if verify.get('result') == 'review-plan':
        current = []
    elif verify.get('result') == 'review-tests':
        current = [role for role in current if role not in ('tests', 'verify')]
    mode = 'tests' if 'apply' in current else 'resume-apply' if 'begin' in current else 'plan'
    state = dict(base, plan_id=pid, files_id=fid, state_id=sid, review_mode=mode,
                 current=current, reports=chain, next=paths, route=route(chain, current, base['questions'], pid))
    if base.get('needs_update'):
        state['route'] = dict(action='qa-update', reason='После начала Apply изменился план. Сверьте diff и сдайте Update со снимком до нового ревью.')
    elif base.get('stale_verdict') and state["route"]["action"] not in ("qa-update", "qa-apply", "inspect-findings"):
        state["route"] = dict(action="qa-verify", reason="Сохранённое discussion не подтверждено. Заново сверьте Verify с актуальным ревью.")
    elif (plan.get('plan') == pid and plan.get('result') == 'ok' and not plan.get('confirmed')
          and not base['questions']['pending'] and not base['questions']['issues']):
        state['route'] = dict(action='check-apply' if start or chain.get('apply') else 'review-plan',
                              reason='Заключение по плану не подтверждено. Восстановите оригинал или проведите полное независимое ревью плана.')
    elif source_drift and not base['questions']['pending']:
        state['route'] = dict(action='review-plan', reason='Изменились источники в T/inputs.md. Восстановите их или проверьте актуальную версию плана.')
    elif state['route']['action'] == 'check-apply' and start and not start.get('verified_start'):
        state['route']['reason'] = 'Начало или снимок не подтверждены. Восстановите исходные файлы или проверьте план заново.'
    if 'begin' in current:
        key = delivery_key(state)
        state['delivery'] = dict(key=key, draft=str(task / ('apply-draft-' + key + '.md')))
    if refresh and ("begin" in current or for_chat):
        diag = {}
        active = helper("qa-apply/scripts/mutation_runner.py").unfinished(task)
        reuse = {} if for_chat else None
        unchanged = False if active else recheck(state, diag, prepared=(state, inventory, history), reuse=reuse)
        state["route"] = resolved(state, unchanged, diag, active)
        if for_chat:
            state["cr"] = cr_decision(state, unchanged, diag, active)
            state["cr_message"] = cr_message(state["cr"], state["questions"]["open"])
            state["active_mutation"] = active
            if unchanged is False and "verify" in current and chain["verify"]["result"] == "discussion":
                state["current"] = [role for role in current if role != "verify"]
                state["stale_verdict"] = "discussion"
            state["reuse"] = reuse or dict(status="inspect", reason=(
                "recover-mutation" if active else diag.get("failed") or
                ("review-changed" if unchanged is False else "no-eligible-delivery")))
            state["lockfiles"] = [f for f in ("package-lock.json", "npm-shrinkwrap.json") if f in inventory]
            state["chat"] = chat_for(state["route"]["action"])
            state["review_status"] = dict(unchanged=unchanged, diagnostic=diag,
                discussion_allowed=bool(unchanged and not active and not state["questions"].get("incoming_answer")
                                        and not state.get("needs_update") and state["cr"] != "blocked"
                                        and reviewed_limit(state, diag) and
                                        not blocking_fixes(chain["tests"])))
    if for_chat:
        state['kit'] = KIT_VERSION
        key = state.get("delivery", {}).get("key")
        saved = drafts(task, key)
        if saved["previous"] or saved["current"]:
            state["drafts"] = saved
            state["resume_hint"] = ("Сверьте route и текущий delivery.draft. Не переименовывайте старые "
                                    "черновики. После сжатия перечитайте файл до правки.")
        if key and not state["active_mutation"]:
            state["copy_destination"] = helper("qa-explore/scripts/delivery.py").new_copy(task, key)
        if state.get("version_issue"):
            state["compatibility"] = "Read history only. Use one kit version. Renew " + state["version_issue"] + " review."
        try:
            runner = helper('qa-apply/scripts/mutation_runner.py')
            accepted = task_status and state["review_status"]["unchanged"] and chain['tests']['result'] == 'ok'
            rows = runner.task_map(folder / "tasks.md")
            state['progress'] = helper('qa-explore/scripts/layout.py').progress(
                folder, runner, detail=task_status, rows=rows,
                reviewed=context.get("targets") if accepted else None, version=sid)
            if "begin" in current and "apply" not in current and not state["active_mutation"]:
                mutation = local(task / "mutation-plan.json")
                draft = runner.io.load(mutation) if mutation.is_file() else None
                if draft is None:
                    state["next_check"] = ("mutation_runner.py --template" if any("contract" in r for r in rows.values())
                                           else "Choose applicable batch or individual checks before preview.")
                else:
                    differences = runner.target_issues(draft, runner.targets(rows))
                    if draft.get("plan_id") != pid or differences:
                        state["mutation_plan"] = "stale"
                        state["target_issues"] = differences
                        state["next_check"] = "Preserve the draft, compare targets and rebuild with mutation_runner.py --template."
                    else:
                        flags = " --individual" if draft.get("individual") else ""
                        state["next_check"] = "coverage_gate.py --lists INT UNIT --preview" + flags
                        state["direct_preview"] = "mutation_runner.py (when both list checks already passed)"
        except (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError) as error:
            state['progress_error'] = str(error)
    if for_chat and 'tests' not in chain and history.get('tests'):
        # A new plan supersedes readiness, but cannot close the old reviewer's IDs.
        review = helper('test-review/scripts/review_scope.py')
        previous = history['tests'][-1][1]
        proof = review.receipt(previous)
        if not proof:
            proof = dict(open=review.unresolved(history['tests']))
        if proof.get('open'):
            state['pending_tests'] = dict(path=str(previous), categories=review.groups(proof))
    if context and context.get("reference") and context["reference"][0]:
        candidate = show_candidate(state, inventory, context["reference"])
        if candidate:
            state["show_candidate"] = candidate
    return state


def checkpoint(state, role, metrics, *, proof=None, view=None):
    """After successful publication only. A statistics error must never invite another submission."""
    try:
        io = helper("qa-apply/scripts/mutation_io.py")
        filename = Path(state["reports"][role]["path"]).name
        number = int(PATTERN.fullmatch(filename)[1])
        facts = helper("qa-explore/scripts/delivery.py").compact(view) if view else None
        data = helper("qa-explore/scripts/summary.py").snapshot(
            state, role, number, metrics, io, proof=proof, observations=facts)
        folder = io.local(Path(state["task"]) / "status")
        folder.mkdir(mode=0o700, exist_ok=True)
        target = io.local(folder / f"{number:04d}.json")
        io.put(target, dict(data, kit=KIT_VERSION, schema=RECEIPT_VERSION))
        return str(target)
    except (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError, RuntimeError, OverflowError):
        return None


def expect(state, expected, plan_id=None):
    if plan_id and state.get('plan_id') != plan_id:
        raise ValueError('Версия плана изменилась. Проверьте diff до продолжения Apply.')
    if not expected:
        return
    if state.get('needs_update') or state.get('questions', {}).get('pending') or state.get('questions', {}).get('issues'):
        raise ValueError('qa-update. ' + state['route']['reason'])
    ready = ('begin' in state.get('current', ()) if expected == 'begin' else
             state['review_mode'] == expected)
    if not ready:
        reason = state.get('route', {}).get('reason', 'Проверьте модуль и активное изменение.')
        raise ValueError(f"Expected {expected}, got {state['review_mode']}. {reason}")
    if expected == 'begin':
        lint = helper('qa-explore/scripts/plan_lint.py').check(Path(state['module']), state['change'])
        if lint['status'] != 'ok':
            raise ValueError('Проверьте план до Apply. ' + ' | '.join(lint['issues']))


def preflight(module, workspace=None):
    roots = [module]
    if workspace:
        workspace = workspace.resolve(strict=True)
        if workspace != module and workspace not in module.parents:
            raise ValueError('Workspace does not contain the module')
        roots.append(workspace)
    managed = Path.home().resolve() / '.gigacode' / 'skills'
    return audit.Audit().inspect(managed, roots, personal=source.parents[2] == managed)


def main():
    started = int(time.time())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--module', type=Path, default=Path.cwd())
    parser.add_argument('--change')
    parser.add_argument('--expect', choices=('begin', 'plan', 'tests'))
    parser.add_argument('--plan-id', help='Expected plan_id from the approved version')
    parser.add_argument('--task-status', action='store_true', help='Include scenario IDs and reviewed state')
    parser.add_argument('--workspace', type=Path, help='Explicitly permitted workspace containing the module')
    args = parser.parse_args()
    module = args.module.resolve(strict=True)
    state = inspect(module, args.change, for_chat=True, task_status=args.task_status)
    expect(state, args.expect, args.plan_id)
    state['started'] = started
    if not args.expect or args.workspace:
        state['preflight'] = preflight(module, args.workspace)
    print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as err:
        sys.exit('Check unavailable: ' + str(err))
