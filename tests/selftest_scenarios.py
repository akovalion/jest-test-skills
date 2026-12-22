#!/usr/bin/env python3
"""Самопроверка spec_coverage.py. Запуск python3 -I tests/selftest_scenarios.py"""
import contextlib
import importlib.util
import io
import json
import os
import sys
sys.dont_write_bytecode = True
import tempfile
import unicodedata

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'skills', 'unit-tests', 'scripts')
spec = importlib.util.spec_from_file_location('spec_coverage', os.path.join(HERE, 'spec_coverage.py'))
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

REQ = 'Скидка 10% начиная с 1000 ₽'
CAP = 'pricing/order-discount'
CHANGE = {'id': 'discount-spec', 'deltas': [
    {'spec': 'pricing/order-discount', 'operation': 'ADDED',
     'requirement': {'name': REQ, 'scenarios': [{'name': 'Сумма ровно на пороге'}, {'name': 'Сумма на копейку меньше порога'}]},
     'requirements': [{'name': REQ, 'scenarios': [{'name': 'Сумма ровно на пороге'}, {'name': 'Сумма на копейку меньше порога'}]}]},
    {'spec': 'pricing/order-discount', 'operation': 'REMOVED',
     'requirement': {'name': 'Старое правило', 'scenarios': [{'name': 'Старый сценарий'}]}},
]}
SPEC = {'id': 'pricing/order-discount', 'requirements': [
    {'name': REQ, 'scenarios': [{'name': 'Сумма ровно на пороге'}]}]}


def jest(*tests):
    return {'success': True, 'testResults': [{'name': '/r/discount.test.ts', 'status': 'passed', 'assertionResults': [
        {'ancestorTitles': anc, 'title': title, 'status': status, 'failing': False, 'numPassingAsserts': 1, 'invocations': 1} for anc, title, status in tests]}]}


def fixture(data):
    """Populate only the aggregate fields of synthetic Jest output."""
    if not isinstance(data, dict) or not isinstance(data.get('testResults'), list):
        return data
    suites = data['testResults']
    cases = [case for s in suites for case in s.get('assertionResults', [])]
    return dict({'wasInterrupted':False, 'numTotalTests':len(cases),
                 'numPassedTests':sum(c.get('status') == 'passed' for c in cases),
                 'numTotalTestSuites':len(suites),
                 'numPassedTestSuites':sum(s.get('status') == 'passed' for s in suites)}, **data)


def run(openspec, jest_data):
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, 'o.json'), os.path.join(d, 'j.json')
        json.dump(openspec, open(a, 'w', encoding='utf-8'), ensure_ascii=False)
        if isinstance(jest_data, str):
            open(b, 'w').write(jest_data)
        else:
            json.dump(fixture(jest_data), open(b, 'w', encoding='utf-8'), ensure_ascii=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sc.main(['--openspec', a, '--jest', b])
        return code, out.getvalue()


checks = []


def check(name, ok):
    checks.append((name, ok))


both = jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'), ([CAP, REQ], 'Сумма на копейку меньше порога', 'passed'))
code, out = run(CHANGE, both)
check('полное покрытие изменения - код 0', code == 0 and 'Покрытие сценариев полное' in out)
check('REMOVED не требует теста', 'Старый сценарий' not in out)

code, out = run(CHANGE, jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed')))
check('сценарий без теста - код 1 и имя в выводе', code == 1 and 'Сценарии без теста' in out and 'меньше порога' in out)

code, out = run(CHANGE, jest(([CAP, REQ], 'Сумма ровно на пороге', 'failed'), ([CAP, REQ], 'Сумма на копейку меньше порога', 'passed')))
check('упавший тест - в своём списке', code == 1 and 'Сценарии с упавшим тестом' in out and 'ровно на пороге' in out)

code, out = run(CHANGE, jest(([CAP, REQ], 'Сумма ровно на пороге', 'pending'), ([CAP, REQ], 'Сумма на копейку меньше порога', 'passed')))
check('только пропущенный тест - не покрытие', code == 1 and 'только с пропущенными' in out)

code, out = run(CHANGE, jest(([CAP, 'другое требование'], 'Сумма ровно на пороге', 'passed'), ([CAP, REQ], 'Сумма на копейку меньше порога', 'passed')))
check('тест засчитывается только под своим требованием', code == 1 and 'ровно на пороге' in out.split('Сценарии без теста:')[1].split('Покрыто')[0])

code, out = run(SPEC, jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed')))
check('формат основной спецификации', code == 0)

decomposed = unicodedata.normalize('NFD', 'Сумма ровно на пороге')
code, out = run(SPEC, jest(([CAP, '  ' + REQ + ' '], decomposed + '  ', 'passed')))
check('пробелы и NFC/NFD не мешают сопоставлению', code == 0)

code, out = run(SPEC, jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'), ([CAP, REQ], 'Сумма на пороге (старое имя)', 'passed')))
check('лишний тест под требованием показан', 'без такого сценария' in out and 'старое имя' in out and code == 1)

failing_jest = {'success': True, 'testResults': [{'name': '/r/d.test.ts', 'status': 'passed', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'passed', 'failing': True}]}]}
code, out = run(SPEC, failing_jest)
check('it.failing - отдельным списком известных багов, не молча зелёный', code == 1 and 'известным багом' in out and 'Покрытие сценариев полное' not in out)

code, out = run(SPEC, '{не json')
check('битый вход - код 2', code == 2)

code, out = run({'id': 'x', 'deltas': []}, both)
check('нет сценариев - код 1 и подсказка', code == 1 and 'нет сценариев' in out)

def change(*deltas):
    return {'id': 'c', 'deltas': list(deltas)}


def added(cap, req, *names):
    return {'spec': cap, 'operation': 'ADDED', 'requirements': [{'name': req, 'scenarios': [{'name': n} for n in names]}]}


code, out = run(change(added(CAP, REQ, 'Сумма на копейку меньше порога', 'Сумма ровно на пороге', 'Сумма на копейку меньше порога')),
                jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'), ([CAP, REQ], 'Сумма на копейку меньше порога', 'passed')))
check('повтор сценария в одном требовании - код 1, а не полное покрытие', code == 1 and 'Повторяющиеся сценарии' in out and 'полное' not in out)

code, out = run(change(added(CAP, REQ, 'Сумма ровно на пороге'), added('pricing/cart-discount', REQ, 'Сумма ровно на пороге')),
                jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed')))
check('одинаковое требование в двух возможностях: тест одной не закрывает другую', code == 1 and 'pricing/cart-discount' in out.split('не под describe возможности')[1].split('Покрыто')[0] and 'полное' not in out)

code, out = run(SPEC, jest((['discount', REQ], 'Сумма ровно на пороге', 'passed')))
check('тест без describe возможности - код 1 и подсказка', code == 1 and 'не под describe возможности' in out)

code, out = run(SPEC, {'success': True, 'testResults': [
    {'name': '/r/ok.test.ts', 'status': 'passed', 'assertionResults': [{'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'passed', 'failing': False, 'numPassingAsserts': 1, 'invocations': 1}]},
    {'name': '/r/broken.test.ts', 'status': 'failed', 'message': 'SyntaxError', 'assertionResults': []}]})
check('файл тестов, который не запустился, - код 1 и имя файла', code == 1 and 'не запустились' in out and 'broken.test.ts' in out)

removed = {'spec': CAP, 'operation': 'REMOVED', 'requirements': [{'name': 'Старое правило', 'scenarios': []}]}
code, out = run(change(added(CAP, REQ, 'Сумма ровно на пороге'), removed),
                jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'), ([CAP, 'Старое правило'], 'Старый сценарий', 'passed')))
check('тест удалённого требования - код 1', code == 1 and 'удалённого или переименованного' in out and 'Старый сценарий' in out)

code, out = run(change(removed), jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed')))
check('изменение только с REMOVED без старых тестов - код 0 и пояснение', code == 0 and 'только REMOVED или RENAMED' in out)

renamed = {'spec': CAP, 'operation': 'RENAMED', 'rename': {'from': REQ, 'to': 'Скидка 10% от 1000 ₽'}}
code, out = run(change(renamed), jest(([CAP, 'Скидка 10% от 1000 ₽'], 'Сумма ровно на пороге', 'passed')))
check('RENAMED без MODIFIED - код 1 и подсказка', code == 1 and 'без MODIFIED' in out)

modified = {'spec': CAP, 'operation': 'MODIFIED', 'requirements': [{'name': 'Скидка 10% от 1000 ₽', 'scenarios': [{'name': 'Сумма ровно на пороге'}]}]}
code, out = run(change(modified, renamed), jest(([CAP, 'Скидка 10% от 1000 ₽'], 'Сумма ровно на пороге', 'passed')))
check('RENAMED с MODIFIED, тест под новым именем - код 0', code == 0 and 'Покрытие сценариев полное' in out)

code, out = run(change(modified, renamed), jest(([CAP, 'Скидка 10% от 1000 ₽'], 'Сумма ровно на пороге', 'passed'), ([CAP, REQ], 'Сумма ровно на пороге', 'passed')))
check('тест под старым именем требования после RENAMED - код 1', code == 1 and 'переименовано' in out)

code, out = run(SPEC, '[]')
check('JSON не того вида - код 2', code == 2)

code, out = run({'status': [{'severity': 'error', 'code': 'show_error', 'message': 'Change "x" has no proposal.md yet.'}]}, both)
check('ошибка OpenSpec в JSON - код 2 и текст ошибки', code == 2 and 'no proposal.md' in out)


def run_many(openspec, *jest_runs, tasks=None, bases=()):
    with tempfile.TemporaryDirectory() as d:
        a = os.path.join(d, 'o.json')
        json.dump(openspec, open(a, 'w', encoding='utf-8'), ensure_ascii=False)
        argv = ['--openspec', a]
        if tasks is not None:
            taskfile = os.path.join(d, 'tasks.md')
            with open(taskfile, 'w', encoding='utf-8') as f:
                f.write(tasks)
            argv += ['--tasks', taskfile]
        for i, content in enumerate(bases):
            basefile = os.path.join(d, f'base{i}.json')
            with open(basefile, 'w', encoding='utf-8') as f:
                json.dump(content, f, ensure_ascii=False)
            argv += ['--base-spec', basefile]
        for i, data in enumerate(jest_runs):
            p = os.path.join(d, f'j{i}.json')
            if isinstance(data, str):
                open(p, 'w').write(data)
            else:
                json.dump(fixture(data), open(p, 'w', encoding='utf-8'), ensure_ascii=False)
            argv += ['--jest', p]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sc.main(argv)
        return code, out.getvalue()


unit_run = jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'))
int_run = {'success': True, 'testResults': [{'name': '/r/test/integration/orders.int.test.ts', 'status': 'passed', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма на копейку меньше порога', 'status': 'passed', 'failing': False, 'numPassingAsserts': 1, 'invocations': 1}]}]}
code, out = run_many(CHANGE, unit_run, int_run)
check('модульный и интеграционный прогоны вместе закрывают изменение - код 0', code == 0 and 'Покрытие сценариев полное' in out)

int_failed = {'success': True, 'testResults': [{'name': '/r/test/integration/orders.int.test.ts', 'status': 'passed', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'failed'},
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма на копейку меньше порога', 'status': 'passed', 'failing': False, 'numPassingAsserts': 1, 'invocations': 1}]}]}
code, out = run_many(CHANGE, unit_run, int_failed)
check('сценарий прошёл в одном прогоне и упал в другом - упавший', code == 1 and 'ровно на пороге' in out.split('Сценарии с упавшим тестом:')[1].split('Покрыто')[0])

code, out = run_many(CHANGE, unit_run, '{не json')
check('битый второй файл Jest - код 2 и путь файла', code == 2 and 'j1.json' in out)

def one(ancestors=None, status='passed'):
    return jest((ancestors or [CAP, REQ], 'Сумма ровно на пороге', status))


after_all = one()
after_all['testResults'][0]['status'] = 'failed'
check('сломанный afterAll не даёт полного покрытия', run(SPEC, after_all)[0] == 1)
check('неуспешный запуск при прошедшем тесте', run(SPEC, dict(one(), success=False))[0] == 1)
check('прерванный запуск', run(SPEC, dict(one(), wasInterrupted=True))[0] == 1)
check('нет отчёта второго уровня', run_many(SPEC, unit_run, {})[0] == 2)
check('пустой статус теста', run(SPEC, one(status=''))[0] == 2)
check('вложенные describe в обратном порядке', run(SPEC, one([REQ, CAP]))[0] == 1)
twice = change(added(CAP, REQ, 'Сумма ровно на пороге'), added(CAP, 'Ещё', 'Сумма ровно на пороге'))
check('третий describe не покрывает два требования', run(twice, one([CAP, REQ, 'Ещё']))[0] == 1)
check('один файл в двух отчётах', run_many(SPEC, one(), one())[0] == 1)
clone = one()
clone['testResults'][0]['name'] = '/r/other.test.ts'
check('два теста на один сценарий', run_many(SPEC, one(), clone)[0] == 1)
check('неизвестное изменение', run(change(added(CAP, REQ, 's'), {'operation': 'x'}), one())[0] == 2)
check('пустой результат', run(SPEC, {'success': True, 'testResults': []})[0] == 1)
check('потерянный файл', run(SPEC, dict(one(), numTotalTestSuites=2))[0] == 1)
check('пустой обязательный сценарий', run(change(added(CAP, REQ, 'Сумма ровно на пороге', '')), one())[0] == 2)
table = f"""## 1. Модульные тесты: {CAP}
- [x] 1.1 «{REQ}» / «Сумма ровно на пороге» - `discount.test.ts`
## 2. Интеграционные тесты: {CAP}
- [x] 2.1 «{REQ}» / «Сумма на копейку меньше порога» - `test/integration/orders.int.test.ts`
"""
check('уровни и пути', run_many(CHANGE, int_run, unit_run, tasks=table)[0] == 0)
check('уровни перепутаны', run_many(CHANGE, unit_run, int_run, tasks=table)[0] == 1)
check('другой путь', run_many(CHANGE, int_run, unit_run, tasks=table.replace('discount.test', 'xyz.test'))[0] == 1)
check('повтор задачи', run_many(CHANGE, int_run, unit_run, tasks=table+table)[0] == 1)
check('только один отчёт для двух уровней', run_many(CHANGE, unit_run, tasks=table)[0] == 2)

empty = {'id': 'coverage-only', 'deltas': []}
check('основная спецификация при нулевой дельте', run_many(empty, unit_run, bases=[SPEC])[0] == 0)
check('основная спецификация с отсутствующим тестом', run_many(empty, int_run, bases=[SPEC])[0] == 1)
check('пустой JSON основной спецификации', run_many(empty, unit_run, bases=[{}])[0] == 2)
check('дельта вместо основной спецификации', run_many(empty, unit_run, bases=[CHANGE])[0] == 2)
check('изменённое требование замещает основное', run_many(CHANGE, int_run, unit_run, tasks=table, bases=[SPEC])[0] == 0)

bad = [name for name, ok in checks if not ok]
for name, ok in checks:
    print(('OK   ' if ok else 'FAIL ') + name)
if bad:
    print(f'Не пройдено: {len(bad)} из {len(checks)}')
    sys.exit(1)
print(f'Все проверки пройдены: {len(checks)}')
