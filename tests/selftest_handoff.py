"""Temporary offline checks for the handoff script, without Git or OpenSpec CLI."""
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import os

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mutation_proof import coverage_map, manual_evidence
SCRIPT = Path(__file__).resolve().parents[1] / 'skills/qa-explore/scripts/handoff.py'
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
    if (base / '.test-work').exists():
        env['QA_WORK_ROOT'] = str(base / '.test-work')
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


def fixture_review(role, *, limited=False):
    """Submit a synthetic isolated fixture through the real review parser."""
    command = [sys.executable, '-I', str(SCRIPT.parents[2] / 'test-review/scripts/review_scope.py'),
               '--expect', role, '--full']
    env = dict(os.environ, QA_WORK_ROOT=str(base / '.test-work'))
    info = json.loads(subprocess.check_output(command, cwd=module, env=env))
    lines = ['limited' if limited else 'ok', 'independent: yes'] + [
        'axis ' + axis + ' | synthetic example' for axis in info['axes']]
    if limited:
        check(not info['evidence_ok'], 'later test edit invalidates individual proof even after restoring text')
        lines.append('open E1 new-fact evidence | Test file rewritten since manual proof')
    elif role == 'tests':
        lines.append('manual checked | 1.1,2.1 | synthetic journal and restoration')
    Path(info['draft']).write_text('\n'.join(lines))
    review = json.loads(subprocess.check_output(
        command + ['--submit', info['key'], '--started', str(info['started'] - 10), '--wait', '4'],
        cwd=module, env=env))
    check(review['wait'] == 4 and review['work'] == review['seconds'] - 4,
          role + ' review separates the measured wait')
    return state()


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    module = base / 'Пример с пробелами'
    module.mkdir()
    (module / 'package.json').write_text('{"name":"@qa/demo"}', encoding='utf-8')
    # Stand-in runtime, used only for checksums. No subprocess may run this project.
    (base / 'node').symlink_to(sys.executable)
    os.environ.update(PATH=str(base), NODE_OPTIONS="")
    binary = module / 'node_modules/jest/bin/jest.js'
    binary.parent.mkdir(parents=True)
    binary.write_text("throw Error('must never be run')")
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
    (change / 'design.md').write_text('coverage-policy: {"combined":{"files":["index.js"],"goals":{"lines":90},"baseline":{}}}\n'
                                      '## Existing Tests\nSynthetic legacy example.\n')
    tasks = change / 'tasks.md'
    raw = '- **WHEN** package sent\n- **THEN** success'
    scenarios = [dict(name=n, rawText=raw) for n in ('Old', 'New')]
    contract = dict(name='Ship', text='SHALL ship.', scenarios=scenarios)
    draft = ('## unit: parcel\n- [ ] 1.1 «Ship» / «Old» - `old.test.js`, verify result\n'
             '## integration: parcel\n- [ ] 2.1 «Ship» / «New» - `new.test.js`, verify result\n')
    (module / 'new.test.js').write_text('expect(1).toBe(1)')
    tasks.write_text(draft, encoding='utf-8')
    (change / 'specs' / 'parcel').mkdir(parents=True)
    (change / 'specs' / 'parcel' / 'spec.md').write_text(
        '## ADDED Requirements\n### Requirement: Ship\nSHALL ship.\n' +
        ''.join('#### Scenario: ' + item['name'] + '\n' + raw + '\n' for item in scenarios))
    test = module / 'old.test.js'
    test.write_text('legacy', encoding='utf-8')
    custom = module / '__tests__/legacy.js'
    custom.parent.mkdir()
    custom.write_text('test("old custom path", () => expect(1).toBe(1))')
    plan = state()
    check(plan['review_mode'] == 'plan' and not plan['current'], 'existing tests do not imply Apply')
    check(Path(plan['task']) == base / '.test-work' / module.name / 'parcel', 'external task folder')
    check(record('plan', 'changes')['reports']['plan']['result'] == 'changes', 'review with findings')
    check('begin' not in record('begin', 'started')['current'], 'no start after rejected plan')
    check(fixture_review('plan')['current'] == ['plan'], 'new review resets later stages')
    source.write_text('v2', encoding='utf-8')
    check(not state()['current'], 'pre-Apply source drift')
    source.write_text('v1', encoding='utf-8')
    task = Path(plan['task'])
    environment = dict(os.environ, QA_WORK_ROOT=str(base / '.test-work'))
    name = Path(state()['next']['begin']).name
    (task/('draft-' + name)).write_text('started\nConfirmed fixture only')
    begin = json.loads(subprocess.check_output(
        [sys.executable, '-I', str(SCRIPT.with_name('workflow.py')), '--begin', name,
         '--started', str(state()['started'] - 20), '--wait', '15'], cwd=module, env=environment))
    clock = json.loads(Path(begin['report']).read_text().splitlines()[-3].split('qa-time: ')[1])
    check(clock['wait'] == 15 and clock['work'] == clock['seconds'] - 15 and clock['ended'] == begin['started'],
          'confirmation wait belongs to begin only')
    check(state()['review_mode'] == 'resume-apply', 'interrupted Apply')
    test.write_text('expect(2).toBe(2)', encoding='utf-8')
    tasks.write_text(draft.replace('[ ]','[x]'), encoding='utf-8')
    applied = record('apply', 'partial')
    check(applied['plan_id'] == plan['plan_id'] and applied['files_id'] != plan['files_id'], 'checkbox and tests')
    check(applied['review_mode'] == 'tests' and applied['reports']['apply']['result'] == 'partial', 'partial Apply')
    record('tests', 'changes')
    proof = manual_evidence(state())
    paths = dict(unit='unit.json', integration='integration.json', coverage_dir='coverage-proof',
                 lists=['integration-list.json', 'unit-list.json'])
    delivery = state()['delivery']
    Path(delivery['draft']).write_text('done\nqa-runs: ' + json.dumps(paths) + '\n' + proof)
    journal = Path(plan['task']) / 'mutations.md'
    closed_log = journal.read_text()
    folder = Path(plan['task']) / 'coverage-proof/combined'
    folder.mkdir(parents=True)
    config = dict(rootDir=str(module),collectCoverage=True,coverageDirectory=str(folder),
                  coverageReporters=['json-summary'])
    (folder / 'config.json').write_text(json.dumps(dict(version='30.2.0', globalConfig=config, configs=[config])))
    started = (folder / 'config.json').stat().st_mtime_ns // 1000000
    totals = {k:dict(total=1, covered=1, pct=100) for k in ('statements','lines','functions','branches')}
    (folder / 'coverage-summary.json').write_text(json.dumps({'total':totals, str(source):totals}))
    all_suites = [dict(name=str(module/(t.lower()+'.test.js')), status='passed', assertionResults=[
        dict(ancestorTitles=['parcel', 'Ship'], title=t, fullName='parcel Ship '+t, status='passed',
             numPassingAsserts=1, retryReasons=[], invocations=1, failing=False)]) for t in ('Old', 'New')]
    (folder / 'run.json').write_text(json.dumps(dict(success=True, wasInterrupted=False, startTime=started, numTotalTests=2,
        coverageMap=coverage_map(source),
        numPassedTests=2,numPassedTestSuites=2,numTotalTestSuites=2,testResults=all_suites)))
    helper = SCRIPT.parents[2] / 'unit-tests/scripts/coverage_gate.py'
    result = subprocess.check_output([sys.executable, '-I', str(helper)], cwd=module,
                                     env=dict(os.environ, QA_WORK_ROOT=str(base / '.test-work')))
    task = Path(plan['task'])
    (task / 'show.json').write_text(json.dumps(dict(id='parcel', deltas=[
        dict(spec='parcel',operation='ADDED',requirement=contract)])))
    (task / 'strict.json').write_text(json.dumps(dict(items=[dict(id='parcel',type='change',valid=True)])))
    for level, suite in zip(('unit', 'integration'), all_suites):
        (task / (level+'-list.json')).write_text(json.dumps([suite['name']]))
        (task / (level + '.json')).write_text(json.dumps(dict(success=True, wasInterrupted=False, startTime=started,
            numTotalTests=1, numPassedTests=1, numTotalTestSuites=1, numPassedTestSuites=1, testResults=[suite])))
    subprocess.check_output([sys.executable, '-I', str(SCRIPT.with_name('workflow.py')),
                             '--deliver', delivery['key']], cwd=module, env=environment)
    check(state()['current'] == ['plan', 'begin', 'apply'], 'fix needs review')
    fixture_review('tests')
    checked = record('verify', 'final')
    check('verify' not in checked['current'], 'unproven coverage blocks final')
    with Path(checked['reports']['verify']['path']).open('a') as stream:
        stream.write('coverage-receipt: ' + json.loads(result)['receipt'] + '\n')
    check('verify' not in state()['current'], 'coverage without original reports is insufficient')
    command = [sys.executable, '-I', str(helper.with_name('verify_evidence.py')), '--change', 'parcel',
               '--openspec', 'show.json', '--validation', 'strict.json',
               '--unit', 'unit.json', '--integration', 'integration.json',
               '--lists', 'integration-list.json', 'unit-list.json']
    environment = dict(os.environ, QA_WORK_ROOT=str(base / '.test-work'))
    names = task / 'unit-list.json'
    listed = names.read_bytes()
    names.write_text(json.dumps([str(test), str(custom)]))
    omitted = subprocess.run(command, cwd=module, env=environment, text=True, capture_output=True)
    check(omitted.returncode != 0 and '--listTests' in omitted.stderr + omitted.stdout,
          'reject missing custom suite without test or spec suffix')
    names.write_bytes(listed)
    full_run = task / 'unit.json'
    original_run = full_run.read_bytes()
    full_run.write_bytes(original_run + b' ')
    swapped = subprocess.run(command, cwd=module, env=environment, text=True, capture_output=True)
    check(swapped.returncode != 0 and 'changed since independent review' in swapped.stderr + swapped.stdout,
          'different valid report requires review')
    full_run.write_bytes(original_run)
    for label, path, report_delta, case_delta, reason in (
            ('future suite', task/'unit.json', dict(startTime=99999999999999), {}, 'startTime'),
            ('failed snapshot', task/'integration.json', dict(snapshot={'failure':True}), {}, 'snapshot failure'),
            ('wrong fullName', task/'unit.json', {}, dict(fullName='foreign test'), 'fullName'),
            ('edited suite after review', task/'unit.json', {}, dict(duration=30), 'changed since independent review'),
            ('edited coverage after review', folder/'run.json', {}, dict(duration=50), 'changed since independent review'),
            ('retried coverage', folder/'run.json', {}, dict(invocations=2, retryReasons=['retry']), 'retried'),
            ('failing coverage', folder/'run.json', {}, dict(failing=True), 'ordinary Jest'),
            ('empty coverage assertion', folder/'run.json', {}, dict(numPassingAsserts=0), 'ordinary Jest')):
        saved = path.read_bytes()
        data = json.loads(saved)
        data.update(report_delta)
        data['testResults'][0]['assertionResults'][0].update(case_delta)
        path.write_text(json.dumps(data))
        invalid = subprocess.run(command, cwd=module, env=environment, text=True, capture_output=True)
        check(invalid.returncode == 2 and not invalid.stdout and reason in invalid.stderr, label + ' blocks final')
        path.write_bytes(saved)
    claim = subprocess.check_output(command, cwd=module, env=environment, text=True)
    combined = subprocess.check_output(command + ['--with-coverage'], cwd=module, env=environment, text=True)
    receipt = 'coverage-receipt: ' + json.loads(result)['receipt'] + '\n'
    check(combined == receipt + claim and claim.startswith('verify-evidence: ') and len(claim.splitlines()) == 1,
          'combined proof matches both independent commands')
    report = Path(checked['reports']['verify']['path'])
    report.write_text('final\n' + combined)
    verified = state()
    check(verified['current'] == ['plan', 'begin', 'apply', 'tests', 'verify'], 'all reports present')
    for content in ('', closed_log + 'АКТИВНА | fixture | price.js\n', closed_log + 'altered'):
        journal.write_text(content)
        check('verify' not in state()['current'], 'mutation journal drift blocks final')
    journal.write_text(closed_log)
    check('verify' in state()['current'], 'matching journal restores final')
    journal.rename(task / 'detached.md')
    check('verify' not in state()['current'], 'missing journal blocks final')
    (task / 'detached.md').rename(journal)
    answers = task / 'answers.md'
    answers.write_text('New answer to a contract question')
    incoming = state()
    check('verify' not in incoming['current'] and incoming['route']['action'] == 'qa-update',
          'new answers cannot silently pass final')
    answers.rename(task / 'archived-answers.md')
    check('verify' in state()['current'], 'matching inputs and journal restore final')
    for label, body in [('missing receipt', claim), ('duplicate receipt', receipt + combined),
                        ('wrong receipt', 'coverage-receipt: invalid\n' + claim),
                        ('malformed proof', receipt + 'verify-evidence: {\n'),
                        ('duplicate proof', combined + claim)]:
        report.write_text('final\n' + body)
        check('verify' not in state()['current'], label + ' blocks final')
    report.write_text('final\n' + combined)
    for name in ('show.json','strict.json','unit.json','integration.json','unit-list.json',
                 'integration-list.json','coverage-proof/combined/run.json',
                 'coverage-proof/combined/config.json', 'coverage-proof/combined/coverage-summary.json'):
        path = task / name
        prior = path.read_bytes()
        path.write_bytes(prior + b'\n')
        check('verify' not in state()['current'], 'changed evidence revokes final ' + name)
        path.write_bytes(prior)
    summary = folder / 'coverage-summary.json'
    original = summary.read_bytes()
    summary.write_text('{}')
    broken = state()
    check('verify' not in broken['current'] and broken.get('coverage') == 'unverified',
          'damaged coverage blocks saved final')
    failed = subprocess.run(command + ['--with-coverage'], cwd=module, env=environment, capture_output=True)
    check(failed.returncode == 2 and not failed.stdout and b'Coverage not confirmed' in failed.stderr,
          'combined command emits no partial proof on error')
    summary.write_bytes(original)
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
    test.write_text('expect(2).toBe(2)', encoding='utf-8')
    again = record('verify', 'review-tests')
    check(again['review_mode'] == 'tests' and 'tests' not in again['current'], 'Verify requests test review')
    fixture_review('tests', limited=True)
    again = record('verify', 'review-plan')
    check(again['review_mode'] == 'plan' and not again['current'], 'Verify reopens plan review')
    check(fixture_review('plan')['current'] == ['plan'], 'new review awaits approval')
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
