"""Temporary offline checks for the handoff script, without Git or OpenSpec CLI."""
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import os

SCRIPT = Path(__file__).resolve().with_name('handoff.py')
count = 0


def check(condition, title):
    global count
    if not condition:
        raise AssertionError(title)
    count += 1
    print('OK', title)


def state(*args, fail=False, work_root=None):
    env = dict(os.environ)
    env.pop('QA_WORK_ROOT', None)
    if work_root:
        env['QA_WORK_ROOT'] = str(work_root)
    run = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], cwd=module, env=env,
                         text=True, capture_output=True)
    if fail:
        return run.returncode != 0 and not run.stdout
    if run.returncode:
        raise RuntimeError(run.stderr)
    return json.loads(run.stdout)


def record(role, result):
    path = Path(state()['next'][role])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        stream.write(result + '\n\nSynthetic test record.\n')
    return state()


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    module = base / 'Пример с пробелами'
    module.mkdir()
    (module / 'package.json').write_text('{"name":"@qa/demo"}', encoding='utf-8')
    source = module / 'index.js'
    source.write_text('v1', encoding='utf-8')
    fresh = state()
    check(fresh['review_mode'] == 'no-change' and fresh['change'] == 'qa-demo-spec', 'new module')
    check(not Path(fresh['task']).exists(), 'lookup is read-only')
    check(state(fail=True, work_root=module / 'tmp'), 'no internal reports')
    change = module / 'openspec' / 'changes' / 'parcel'
    change.mkdir(parents=True)
    check(state()['review_mode'] == 'incomplete', 'incomplete plan')
    for file in ('proposal.md', 'design.md'):
        (change / file).write_text(file, encoding='utf-8')
    (change / 'design.md').write_text('coverage-policy: {"combined":{"files":["index.js"],"goals":{"lines":90},"baseline":{}}}\n')
    tasks = change / 'tasks.md'
    raw = '- **WHEN** package sent\n- **THEN** success'
    scenarios = [dict(name=n, rawText=raw) for n in ('Old', 'New')]
    contract = dict(name='Ship', text='SHALL ship.', scenarios=scenarios)
    draft = ('## unit: parcel\n- [ ] 1.1 «Ship» / «Old» - `old.test.js`, verify result\n'
             '## integration: parcel\n- [ ] 2.1 «Ship» / «New» - `new.test.js`, verify result\n')
    (module / 'new.test.js').write_text('second test')
    tasks.write_text(draft, encoding='utf-8')
    (change / 'specs' / 'parcel').mkdir(parents=True)
    (change / 'specs' / 'parcel' / 'spec.md').write_text(
        '## ADDED Requirements\n### Requirement: Ship\nSHALL ship.\n' +
        ''.join('#### Scenario: ' + item['name'] + '\n' + raw + '\n' for item in scenarios))
    test = module / 'old.test.js'
    test.write_text('legacy', encoding='utf-8')
    plan = state()
    check(plan['review_mode'] == 'plan' and not plan['current'], 'existing tests do not imply Apply')
    check(Path(plan['task']) == base / '.test-work' / module.name / 'parcel', 'external task folder')
    check(record('plan', 'changes')['reports']['plan']['result'] == 'changes', 'review with findings')
    check('begin' not in record('begin', 'started')['current'], 'no start after rejected plan')
    check(record('plan', 'ok')['current'] == ['plan'], 'new review resets later stages')
    source.write_text('v2', encoding='utf-8')
    check(not state()['current'], 'pre-Apply source drift')
    source.write_text('v1', encoding='utf-8')
    check(record('begin', 'started')['review_mode'] == 'resume-apply', 'interrupted Apply')
    test.write_text('updated', encoding='utf-8')
    tasks.write_text(draft.replace('[ ]','[x]'), encoding='utf-8')
    applied = record('apply', 'partial')
    check(applied['plan_id'] == plan['plan_id'] and applied['files_id'] != plan['files_id'], 'checkbox and tests')
    check(applied['review_mode'] == 'tests' and applied['reports']['apply']['result'] == 'partial', 'partial Apply')
    record('tests', 'changes')
    check(record('apply', 'done')['current'] == ['plan', 'begin', 'apply'], 'fix needs review')
    record('tests', 'ok')
    checked = record('verify', 'final')
    check('verify' not in checked['current'], 'unproven coverage blocks final')
    folder = Path(plan['task']) / 'coverage-proof/combined'
    folder.mkdir(parents=True)
    config = dict(rootDir=str(module))
    (folder / 'config.json').write_text(json.dumps(dict(globalConfig=config,configs=[config])))
    totals = {k:dict(total=1, covered=1, pct=100) for k in ('statements','lines','functions','branches')}
    (folder / 'coverage-summary.json').write_text(json.dumps({'total':totals, str(source):totals}))
    helper = SCRIPT.parents[2] / 'unit-tests/scripts/coverage_gate.py'
    result = subprocess.check_output([sys.executable, '-IB', str(helper)], cwd=module,
                                     env=dict(os.environ, QA_WORK_ROOT=str(base / '.test-work')))
    with Path(checked['reports']['verify']['path']).open('a') as stream:
        stream.write('coverage-receipt: ' + json.loads(result)['receipt'] + '\n')
    check('verify' not in state()['current'], 'coverage without original reports is insufficient')
    task = Path(plan['task'])
    (task / 'show.json').write_text(json.dumps(dict(id='parcel', deltas=[
        dict(spec='parcel',operation='ADDED',requirement=contract)])))
    (task / 'strict.json').write_text(json.dumps(dict(items=[dict(id='parcel',type='change',valid=True)])))
    for level, title in [('unit', 'Old'), ('integration', 'New')]:
        case = dict(ancestorTitles=['parcel', 'Ship'], title=title, status='passed',
                    numPassingAsserts=1, retryReasons=[], invocations=1, failing=False)
        suite = dict(name=str(module / (title.lower()+'.test.js')), status='passed', assertionResults=[case])
        (task / (level + '.json')).write_text(json.dumps(dict(success=True, wasInterrupted=False,
            numTotalTests=1, numPassedTests=1, numTotalTestSuites=1, numPassedTestSuites=1, testResults=[suite])))
    claim = subprocess.check_output([sys.executable, '-IB', str(helper.with_name('verify_evidence.py')),
                                     '--openspec','show.json','--validation','strict.json',
                                     '--unit','unit.json','--integration','integration.json'],
                                     cwd=module, env=dict(os.environ, QA_WORK_ROOT=str(base / '.test-work')))
    with Path(checked['reports']['verify']['path']).open('a') as stream:
        stream.write(claim.decode())
    verified = state()
    check(verified['current'] == ['plan', 'begin', 'apply', 'tests', 'verify'], 'all reports present')
    for name in ('show.json','strict.json','unit.json','integration.json'):
        path = task / name
        prior = path.read_bytes()
        path.write_bytes(prior + b'\n')
        check('verify' not in state()['current'], 'changed evidence revokes final ' + name)
        path.write_bytes(prior)
    check('verify' in state()['current'], 'restored original measurements')
    pending = Path(plan['task']) / 'oq-pending.md'
    pending.write_text('new question', encoding='utf-8')
    check('verify' not in state()['current'], 'pending question prevents use of final verification')
    pending.rename(pending.with_name('reviewed.md'))
    tasks.write_text(draft, encoding='utf-8')
    check('verify' not in state()['current'], 'changed checkbox invalidates final')
    tasks.write_text(draft.replace('[ ]','[x]'), encoding='utf-8')
    test.write_text('drift', encoding='utf-8')
    check(state()['review_mode'] == 'resume-apply' and 'tests' not in state()['current'], 'changed tests')
    test.write_text('updated', encoding='utf-8')
    again = record('verify', 'review-tests')
    check(again['review_mode'] == 'tests' and 'tests' not in again['current'], 'Verify requests test review')
    record('tests', 'ok')
    again = record('verify', 'review-plan')
    check(again['review_mode'] == 'plan' and not again['current'], 'Verify reopens plan review')
    check(record('plan', 'ok')['current'] == ['plan'], 'new review awaits approval')
    (change / 'design.md').write_text('new answer', encoding='utf-8')
    check(state()['review_mode'] == 'plan' and not state()['current'], 'answer changes plan')
    question = """## Open Questions

### OQ-001
- Статус - открыт
- Вопрос - Сохранять пустой список?
- Факт - Возвращается []
- Связь - Сценарий 1
- До ответа - Характеризация
"""
    design = change / 'design.md'
    design.write_text(question, encoding='utf-8')
    oq = state()['questions']
    check(oq['open'] == ['OQ-001'] and oq['block_archive'] and not oq['issues'], 'open OQ blocks archive')
    design.write_text(question.replace('открыт', 'закрыт'), encoding='utf-8')
    check(state()['questions']['block_archive'], 'closed OQ lacks evidence')
    closed = question.replace('открыт', 'закрыт') + '- Решение - Сохранять\n- Источник - CR 1\n- Дата - 2026-01-02\n'
    design.write_text(closed, encoding='utf-8')
    check(not state()['questions']['block_archive'], 'answered OQ with date and source')
    design.write_text(closed.replace('2026-01-02', '20260102'), encoding='utf-8')
    check(state()['questions']['block_archive'], 'closed OQ requires ISO date')
    design.write_text(closed.replace('Сценарий 1', '...'), encoding='utf-8')
    check(state()['questions']['block_archive'], 'missing scenario reference')
    design.write_text(closed, encoding='utf-8')
    (change / 'proposal.md').write_text('## Открытые вопросы\nЧто вернуть?', encoding='utf-8')
    check(state()['questions']['block_archive'], 'legacy question in proposal')
    (change / 'proposal.md').write_text('proposal.md', encoding='utf-8')
    design.write_text(closed + question, encoding='utf-8')
    check(state()['questions']['block_archive'], 'duplicated OQ')
    design.write_text('## Open Questions\nКаков результат?', encoding='utf-8')
    check(state()['questions']['block_archive'], 'legacy question detected')
    design.write_text(closed, encoding='utf-8')
    delta = change / 'specs' / 'parcel' / 'spec.md'
    delta.write_text('Предварительно по факту, OQ-001', encoding='utf-8')
    check(state()['questions']['block_archive'], 'unresolved draft')
    delta.write_text('Предварительная гипотеза по коду, OQ-001. Ответ SHALL быть пустым.', encoding='utf-8')
    design.write_text(closed + '\n' + question.split('\n', 1)[1].replace('OQ-001', 'OQ-002'), encoding='utf-8')
    check(state()['questions']['issues'], 'unrelated open question does not cover closed hypothesis')
    design.write_text(question, encoding='utf-8')
    check(not state()['questions']['issues'] and state()['questions']['block_archive'],
          'explicit preliminary OQ allows discussion only')
    design.write_text(closed, encoding='utf-8')
    delta.write_text('OQ-002', encoding='utf-8')
    check(state()['questions']['block_archive'], 'missing referenced OQ')
    delta.write_text('contract', encoding='utf-8')
    pending = Path(plan['task']) / 'oq-pending.md'
    pending.write_text('question to transfer', encoding='utf-8')
    check(state()['questions']['block_archive'], 'pending input')
    pending.rename(pending.with_name('processed.md'))
    check(not state()['questions']['block_archive'], 'no more incoming questions')
    other = change.parent / 'other'
    other.mkdir()
    check(state()['review_mode'] == 'choose-change', 'never guess among two changes')
    check(state('--change', 'parcel')['change'] == 'parcel', 'explicit selection')
    check(state('--change', '../other', fail=True), 'unsafe change id')
    (change.parent / 'archive').mkdir()
    change.rename(change.parent / 'archive' / '2026-01-01-parcel')
    check(state('--change', 'parcel')['review_mode'] == 'archived', 'already archived')
    check(state()['active'] == ['other'], 'archive omitted from active changes')
    main = module / 'openspec' / 'specs' / 'parcel'
    main.mkdir(parents=True)
    for name in ('proposal.md', 'design.md', 'tasks.md'):
        (other / name).write_text('sample', encoding='utf-8')
    (other / '.openspec.yaml').write_text('schema: spec-driven\nskip_specs: true\n', encoding='utf-8')
    check(state(fail=True), 'test-only mode requires a real primary specification')
    (main / 'spec.md').write_text('original', encoding='utf-8')
    before = state()
    check(before['spec_source'] == 'main' and before['review_mode'] == 'plan', 'test-only plan')
    (main / 'spec.md').write_text('changed', encoding='utf-8')
    check(state()['plan_id'] != before['plan_id'], 'changed primary contract invalidates review')
    (other / 'specs').mkdir()
    (other / 'specs' / 'spec.md').write_text('conflict', encoding='utf-8')
    check(state(fail=True), 'no delta allowed with skip_specs')
    (other / 'specs').rename(base / 'previous-specs')
    if os.name == 'posix':
        (other / 'proposal.md').rename(base / 'previous-proposal.md')
        (other / 'proposal.md').symlink_to(source)
        check(state(fail=True), 'no symlinked planning artifacts')
        link = base / 'link'
        link.symlink_to(module, target_is_directory=True)
        check(state(fail=True, work_root=link), 'no symlinked report roots')

print('Checks passed:', count)
