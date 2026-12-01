#!/usr/bin/env python3
"""Покрытие сценариев OpenSpec модульными и интеграционными тестами Jest.

Берёт сценарии из `openspec show <изменение или спецификация> --json` и результаты
из `jest --json`, сопоставляет их и печатает, какие сценарии без теста, с упавшим
или только пропущенным тестом.

Соглашение: среди `describe` теста есть имя возможности (`pricing/order-discount`)
и имя требования (`### Requirement: ...`) дословно, название теста (`it`/`test`) -
дословно название сценария (`#### Scenario: ...`).

Запуск:
  python3 -I spec_coverage.py --openspec <openspec.json> --jest <jest.json>
Сценарии изменения покрыты тестами разных уровней (модульные и интеграционные
запускаются разными командами) - `--jest` на каждый файл, результаты складываются:
  python3 -I spec_coverage.py --openspec <openspec.json> --jest <unit.json> --jest <int.json>

Код выхода: 0 - у каждого сценария есть прошедший тест (сценарии с `it.failing`
печатаются отдельно как известные баги); 1 - есть сценарии без теста, с упавшим или
только пропущенным тестом, повторы сценариев, незапущенные файлы тестов, тесты
удалённых или переименованных требований; 2 - входные файлы не читаются.
"""
import argparse
import json
import sys
import unicodedata


def norm(text):
    return ' '.join(unicodedata.normalize('NFC', str(text)).split())


def delta_requirements(delta):
    return delta.get('requirements') or [delta.get('requirement') or {}]


def read_openspec(data):
    """Сценарии (возможность, требование, сценарий) для ADDED и MODIFIED или всей спецификации,
    плюс удалённые и переименованные требования изменения."""
    scenarios, removed, renamed = [], [], []
    if isinstance(data.get('deltas'), list):
        for delta in data['deltas']:
            operation = str(delta.get('operation', '')).upper()
            capability = delta.get('spec', '')
            if operation in ('ADDED', 'MODIFIED'):
                for req in delta_requirements(delta):
                    for sc in req.get('scenarios') or []:
                        scenarios.append((capability, req.get('name', ''), sc.get('name', '')))
            elif operation == 'REMOVED':
                for req in delta_requirements(delta):
                    if norm(req.get('name', '')):
                        removed.append((capability, req.get('name', '')))
            elif operation == 'RENAMED':
                rename = delta.get('rename') or {}
                if norm(rename.get('from', '')):
                    renamed.append((capability, rename.get('from', ''), rename.get('to', '')))
    elif isinstance(data.get('requirements'), list):
        capability = data.get('id', '')
        for req in data['requirements']:
            for sc in req.get('scenarios') or []:
                scenarios.append((capability, req.get('name', ''), sc.get('name', '')))
    scenarios = [item for item in scenarios if norm(item[1]) and norm(item[2])]
    return scenarios, removed, renamed


def tests_from_jest(data):
    tests, broken = [], []
    for suite in data.get('testResults') or []:
        results = suite.get('assertionResults') or []
        if suite.get('status') == 'failed' and not results:
            broken.append(suite.get('name', ''))
        for a in results:
            tests.append({
                'file': suite.get('name', ''),
                'ancestors': [norm(x) for x in a.get('ancestorTitles') or []],
                'title': norm(a.get('title', '')),
                'status': a.get('status', ''),
                'failing': bool(a.get('failing')),
            })
    return tests, broken


def main(argv=None):
    parser = argparse.ArgumentParser(description='Покрытие сценариев OpenSpec тестами Jest')
    parser.add_argument('--openspec', required=True, help='вывод openspec show <имя> --json')
    parser.add_argument('--jest', required=True, action='append',
                        help='вывод jest --json; модульные и интеграционные - флаг на каждый файл')
    args = parser.parse_args(argv)
    try:
        spec = json.load(open(args.openspec, encoding='utf-8'))
    except (OSError, ValueError) as error:
        print(f'Не прочитать входной файл: {error}')
        return 2
    if not isinstance(spec, dict):
        print('Не тот формат: нужен JSON-объект из openspec show --json и из jest --json')
        return 2
    runs = []
    for path in args.jest:
        try:
            data = json.load(open(path, encoding='utf-8'))
        except (OSError, ValueError) as error:
            print(f'Не прочитать входной файл {path}: {error}')
            return 2
        if not isinstance(data, dict):
            print(f'Не тот формат {path}: нужен JSON-объект из jest --json')
            return 2
        runs.append(data)

    errors = [x.get('message', '') for x in spec.get('status') or [] if isinstance(x, dict) and x.get('severity') == 'error']
    if errors:
        print('OpenSpec вернул ошибку вместо изменения: ' + '; '.join(errors))
        return 2

    scenarios, removed, renamed = read_openspec(spec)
    tests, broken = [], []
    for data in runs:
        run_tests, run_broken = tests_from_jest(data)
        tests += run_tests
        broken += run_broken
    if not scenarios and not removed and not renamed:
        print('В выводе OpenSpec нет сценариев (ADDED/MODIFIED или требований спецификации). '
              'Проверь, что передан вывод openspec show <имя> --json, а не другой файл.')
        return 1

    seen, dups = set(), set()
    for capability, req, sc in scenarios:
        key = (norm(capability), norm(req), norm(sc))
        if key in seen:
            dups.add(f'{capability} / «{req}» / «{sc}»')
        seen.add(key)
    unique = list(dict.fromkeys((norm(c), norm(r), norm(s)) for c, r, s in scenarios))
    current = {(c, r) for c, r, _ in unique}

    missing, outside, failed, skipped, known_bugs, ok = [], [], [], [], [], []
    for c, r, s in unique:
        label = f'{c} / «{r}» / «{s}»'
        candidates = [t for t in tests if t['title'] == s and r in t['ancestors']]
        matched = [t for t in candidates if c in t['ancestors']]
        if not matched:
            (outside if candidates else missing).append(label)
        elif any(t['status'] == 'failed' for t in matched):
            failed.append(label)
        elif all(t['status'] in ('pending', 'skipped', 'todo', 'disabled') for t in matched):
            skipped.append(label)
        elif any(t['failing'] for t in matched if t['status'] == 'passed'):
            known_bugs.append(label)
        else:
            ok.append(label)

    extra = sorted({f"{t['file']}: «{' › '.join(t['ancestors'])}» › «{t['title']}»"
                    for t in tests for c, r in current
                    if c in t['ancestors'] and r in t['ancestors'] and (c, r, t['title']) not in seen})

    stale = sorted({f"{t['file']}: «{' › '.join(t['ancestors'])}» › «{t['title']}» (требование «{name}» {what})"
                    for t in tests
                    for c, name, what in [(norm(c), norm(n), 'удалено') for c, n in removed]
                    + [(norm(c), norm(f), 'переименовано') for c, f, _ in renamed]
                    if (c, name) not in current and c in t['ancestors'] and name in t['ancestors']})

    renamed_without_scenarios = sorted({f'{c} / «{f}» → «{to}»' for c, f, to in renamed
                                        if (norm(c), norm(to)) not in current})

    def block(title, items):
        if items:
            print(title)
            for item in items:
                print(f'  - {item}')

    block('Файлы тестов, которые не запустились (ошибка компиляции или импорта - чинить файл, а не дописывать тесты):', broken)
    block('Повторяющиеся сценарии (одинаковое название в одном требовании - переименовать, иначе один тест закроет оба):', sorted(dups))
    block('Сценарии без теста:', missing)
    block('Сценарии, где тест есть, но не под describe возможности (добавить внешний describe с именем возможности):', outside)
    block('Сценарии с упавшим тестом:', failed)
    block('Сценарии только с пропущенными тестами (skip, todo):', skipped)
    block('Сценарии с известным багом (it.failing: требование пока не выполняется, нужен тикет; архив ждёт решения):', known_bugs)
    block('Тесты под требованием, но без такого сценария (переименован или лишний?):', extra)
    block('Тесты удалённого или переименованного требования (удалить, перенести по Migration или переименовать describe):', stale)
    block('Переименованные требования без MODIFIED под новым именем (сценарии не проверить - добавить MODIFIED со всеми сценариями):', renamed_without_scenarios)
    print(f'Покрыто прошедшими тестами: {len(ok)} из {len(unique)} сценариев')
    if broken or dups or missing or outside or failed or skipped or stale or renamed_without_scenarios:
        return 1
    if not unique:
        print('В изменении только REMOVED или RENAMED: сценариев для проверки нет, тестов удалённых требований не осталось')
    elif known_bugs:
        print(f'Покрытие сценариев полное, из них с известным багом: {len(known_bugs)}')
    else:
        print('Покрытие сценариев полное')
    return 0


if __name__ == '__main__':
    sys.exit(main())
