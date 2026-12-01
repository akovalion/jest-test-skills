#!/usr/bin/env python3
"""Самопроверка spec_coverage.py. Запуск: python3 -I selftest.py"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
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
    return {'testResults': [{'name': '/r/discount.test.ts', 'assertionResults': [
        {'ancestorTitles': anc, 'title': title, 'status': status} for anc, title, status in tests]}]}


def run(openspec, jest_data):
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, 'o.json'), os.path.join(d, 'j.json')
        json.dump(openspec, open(a, 'w', encoding='utf-8'), ensure_ascii=False)
        if isinstance(jest_data, str):
            open(b, 'w').write(jest_data)
        else:
            json.dump(jest_data, open(b, 'w', encoding='utf-8'), ensure_ascii=False)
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
check('лишний тест под требованием показан', 'без такого сценария' in out and 'старое имя' in out and code == 0)

failing_jest = {'testResults': [{'name': '/r/d.test.ts', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'passed', 'failing': True}]}]}
code, out = run(SPEC, failing_jest)
check('it.failing - отдельным списком известных багов, не молча зелёный', code == 0 and 'известным багом' in out and 'Покрытие сценариев полное, из них с известным багом: 1' in out)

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

code, out = run(SPEC, {'testResults': [
    {'name': '/r/ok.test.ts', 'status': 'passed', 'assertionResults': [{'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'passed'}]},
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


def run_many(openspec, *jest_runs):
    with tempfile.TemporaryDirectory() as d:
        a = os.path.join(d, 'o.json')
        json.dump(openspec, open(a, 'w', encoding='utf-8'), ensure_ascii=False)
        argv = ['--openspec', a]
        for i, data in enumerate(jest_runs):
            p = os.path.join(d, f'j{i}.json')
            if isinstance(data, str):
                open(p, 'w').write(data)
            else:
                json.dump(data, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
            argv += ['--jest', p]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sc.main(argv)
        return code, out.getvalue()


unit_run = jest(([CAP, REQ], 'Сумма ровно на пороге', 'passed'))
int_run = {'testResults': [{'name': '/r/test/integration/orders.int.test.ts', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма на копейку меньше порога', 'status': 'passed'}]}]}
code, out = run_many(CHANGE, unit_run, int_run)
check('модульный и интеграционный прогоны вместе закрывают изменение - код 0', code == 0 and 'Покрытие сценариев полное' in out)

int_failed = {'testResults': [{'name': '/r/test/integration/orders.int.test.ts', 'assertionResults': [
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма ровно на пороге', 'status': 'failed'},
    {'ancestorTitles': [CAP, REQ], 'title': 'Сумма на копейку меньше порога', 'status': 'passed'}]}]}
code, out = run_many(CHANGE, unit_run, int_failed)
check('сценарий прошёл в одном прогоне и упал в другом - упавший', code == 1 and 'ровно на пороге' in out.split('Сценарии с упавшим тестом:')[1].split('Покрыто')[0])

code, out = run_many(CHANGE, unit_run, '{не json')
check('битый второй файл Jest - код 2 и путь файла', code == 2 and 'j1.json' in out)

bad = [name for name, ok in checks if not ok]
for name, ok in checks:
    print(('OK   ' if ok else 'FAIL ') + name)
if bad:
    print(f'Не пройдено: {len(bad)} из {len(checks)}')
    sys.exit(1)
print(f'Все проверки пройдены: {len(checks)}')
