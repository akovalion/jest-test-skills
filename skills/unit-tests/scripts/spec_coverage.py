#!/usr/bin/env python3
"""Покрытие сценариев OpenSpec модульными и интеграционными тестами Jest.

Берёт сценарии из `openspec show <изменение или спецификация> --json` и результаты
из `jest --json`, сопоставляет их и печатает, какие сценарии без теста, с упавшим
или только пропущенным тестом.

Имена сравниваются в порядке возможность → требование → сценарий.
Проверка обоих уровней: --openspec plan.json --jest int.json --jest unit.json --tasks tasks.md
Без --tasks возможен разбор одного или нескольких отчётов без проверки уровня.
Коды: 0 - сверка прошла, 1 - пробел, известный баг или ошибка прогона, 2 - неверный вход.
"""
import argparse
import hashlib
from pathlib import Path
import re
import json
import sys

sys.dont_write_bytecode = True
import unicodedata


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in OpenSpec or Jest JSON")
    return result


def norm(text):
    return ' '.join(unicodedata.normalize('NFC', str(text)).split())


def target(body):
    """Single source of scenario variants and approved fault details. Never infer rows from a run."""
    if body.count('qa-target:') + body.count('qa-defer:') > 1:
        raise ValueError('Choose exactly one qa-target or qa-defer')
    prefix, marker, value = body.partition('qa-target:')
    if not marker:
        return None
    data = json.loads(value, object_pairs_hook=unique_fields)
    required = {'source', 'property', 'effect', 'observe', 'before', 'after'}
    if not isinstance(data, dict) or set(data) - {'variants', 'hook', 'until'} != required:
        raise ValueError('qa-target needs source, property, effect, observe, before, after')
    for key in required | ({'until'} & data.keys()):
        item = data[key]
        if not isinstance(item, str) or not item.isprintable() or (key != 'after' and not item.strip()):
            raise ValueError('Invalid qa-target field ' + key)
    if (len(data['effect'].strip()) < 8 or data['before'] == data['after']
            or type(data.get('hook', False)) is not bool):
        raise ValueError('Check qa-target effect, hook flag and actual source change')
    if 'until' in data and data['observe'] == data['until']:
        raise ValueError('The effect is erased before the assertion. Observe the previous step')
    if 'variants' in data:
        names = data['variants']
        if (not isinstance(names, list) or len(names) < 2 or not all(
                isinstance(s, str) and s and s.isprintable() and norm(s) == s for s in names)
                or len(set(s.casefold() for s in names)) != len(names)):
            raise ValueError('List distinct, exact it.each titles in variants')
    return data


def map_variants(rows, keys, tests):
    """Require the exact full set first. Collapse to one representative for the legacy 1:1 check."""
    planned = {}
    ordinary = {tuple(key) for key in keys}
    for level, cap, body in rows:
        meta = target(body)
        if not meta or 'variants' not in meta:
            continue
        match = re.match(r'«([^»]+)» / «([^»]+)» - ', body)
        if not match or (cap, *match.groups()) not in ordinary:
            raise ValueError('Unbound parameterized scenario')
        key = (cap, *match.groups())
        for title in meta['variants']:
            actual = (*key[:2], title)
            if actual in planned or actual in ordinary:
                raise ValueError('Ambiguous variant title: ' + title)
            planned[actual] = key, level
    if not planned:
        return tests
    seen, groups, result, emitted = set(), {}, [], set()
    for t in tests:
        key = (*t['ancestors'], t['title'])
        if key not in planned:
            result.append(t)
            continue
        owner, level = planned[key]
        if (key in seen or t['run'] != level or t['status'] != 'passed' or t.get('failing')
                or t.get('raw_title', t['title']) != t['title'] or t.get('raw_parents', t['ancestors']) != t['ancestors']
                or groups.setdefault(owner, t['file']) != t['file']):
            raise ValueError('Duplicate, failing or misplaced variant: ' + t['title'])
        seen.add(key)
        if owner not in emitted:
            emitted.add(owner)
            result.append(dict(t, title=owner[2]))
    if seen != set(planned):
        raise ValueError('Missing variants: ' + ', '.join(sorted(k[2] for k in set(planned)-seen)))
    return result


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
            if operation not in ('ADDED', 'MODIFIED', 'RENAMED', 'REMOVED'):
                raise ValueError('Неизвестный тип изменения ' + operation)
            if operation in ('ADDED', 'MODIFIED'):
                for req in delta_requirements(delta):
                    if not req.get('scenarios'):
                        raise ValueError('Требование без сценариев')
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
            if not req.get('scenarios'):
                raise ValueError('Основное требование без сценариев')
            for sc in req['scenarios']:
                scenarios.append((capability, req.get('name', ''), sc.get('name', '')))
    if any(not isinstance(x, str) or not norm(x) for row in scenarios for x in row):
        raise ValueError('Неполное имя возможности, требования или сценария')
    return scenarios, removed, renamed


def read_run(path):
    """Jest 27 needs the bound, per-suite observations from --suite-evidence."""
    path = Path(path).absolute()
    if path.parent.parent.name != "suite-runs":
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    import hashlib
    stamp = path.parent / "measurements.json"
    if path.resolve() != path or stamp.resolve() != stamp or not path.is_file() or not stamp.is_file():
        raise ValueError("Invalid evidence file")
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    observations(path, data, hashlib.sha256(raw).hexdigest(),
                 json.loads(stamp.read_text(encoding="utf-8"), object_pairs_hook=unique_fields))
    return data


def observations(path, data, checksum, stamp):
    """Check all per-suite Jest 27 files against the already read run and receipt."""
    import importlib.util
    script = Path(__file__).resolve().parents[2] / "qa-apply/scripts/circus27.py"
    if script.resolve() != script or not re.fullmatch(r"[a-f0-9]{32}", path.parent.name):
        raise ValueError("Invalid suite evidence path")
    if "handoff" in globals():
        adapter = handoff.helper("qa-apply/scripts/circus27.py")
    else:
        spec = importlib.util.spec_from_file_location("circus27", script)
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
    hashes = {path.name: checksum}

    def require(ok, message):
        if not ok:
            raise ValueError(message)

    def read(file):
        require(file.resolve() == file and file.is_file(), "Missing or unsafe Jest evidence: " + file.name)
        raw = file.read_bytes()
        hashes[file.name] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)

    require(path.name in ("unit.json", "integration.json"), "Unknown suite level")
    for suite in data["testResults"]:
        prefix = path.name + "." + hashlib.sha256(suite["name"].encode()).hexdigest()
        adapter.merge(require, suite, read(path.parent / (prefix + ".circus.json")),
                      read(path.parent / (prefix + ".assertions.json")))
    expected = dict(level=path.stem, version=1, artifacts=dict(hashes))
    require(stamp == expected, "Jest observations changed")


def tests_from_jest(data, report, number):
    tests, broken, files = [], [], []
    suites = data.get('testResults')
    if not isinstance(suites, list) or not isinstance(data.get('success'), bool):
        raise ValueError('Нужны testResults и success в ' + report)
    if not suites or not data['success'] or data.get('wasInterrupted') is not False or any(
            data.get(k) for k in ('numFailedTestSuites', 'numRuntimeErrorTestSuites', 'numFailedTests')):
        broken.append(report)
    for suite in suites:
        path, results = suite.get('name'), suite.get('assertionResults')
        if not isinstance(path, str) or not path or not isinstance(results, list):
            raise ValueError('Неизвестный формат файла Jest в ' + report)
        files.append(path)
        if suite.get('status') != 'passed' or not results:
            broken.append(path)
        for a in results:
            ancestors, title = a.get('ancestorTitles'), a.get('title')
            if not (isinstance(ancestors, list) and all(isinstance(x, str) for x in ancestors)
                    and isinstance(title, str) and norm(title)
                    and a.get('status') in ('passed', 'failed', 'pending', 'skipped', 'todo', 'disabled')):
                raise ValueError('Неполный результат теста в ' + path)
            if a['status'] != 'passed':
                broken.append(path)
            if a['status'] == 'passed' and (type(a.get('invocations')) is not int
                    or a['invocations'] != 1 or a.get('retryReasons')
                    or type(a.get('numPassingAsserts')) is not int or a['numPassingAsserts'] <= 0
                    or a.get('failing') is not False or a.get('failureMessages') or a.get('failureDetails')):
                broken.append(path + ' (повтор, пустой тест или неполные данные Jest)')
            tests.append(dict(file=path, run=number, raw_title=title, raw_parents=ancestors,
                              ancestors=list(map(norm, ancestors)),
                              title=norm(title), status=a['status'], failing=bool(a.get('failing'))))
    for k, count in (('numTotalTests', len(tests)), ('numTotalTestSuites', len(suites)),
                     ('numPassedTests', len(tests)), ('numPassedTestSuites', len(suites)),
                     ('numPendingTests', 0), ('numPendingTestSuites', 0), ('numTodoTests', 0)):
        if (k in data or k.startswith(('numTotal', 'numPassed'))) and (
                type(data.get(k)) is not int or data[k] != count):
            broken.append(report + ' (' + k + ')')
    return tests, broken, files


def task_rows(path):
    yield from parse_task_rows(Path(path).read_text(encoding='utf-8').splitlines())


def parse_task_rows(lines):
    # Standard headings and one task per line. Never guess a missing level.
    level = capability = None
    for line in lines:
        if line.startswith('## '):
            heading = re.fullmatch(r'##\s+(?:\d+[.)]?\s+)?(Модульные тесты|Интеграционные тесты|unit|integration)(?:\s*:?\s+(.+?))?\s*', line, re.I)
            level = None
            if heading:
                level = 1 if heading[1].lower() in ('unit', 'модульные тесты') else 0
                capability = norm(heading[2] or '').strip('`')
        elif level is not None and re.match(r'\s*[-*+]\s+\[[ xX]\]\s+', line):
            body = re.sub(r'^\s*[-*+]\s+\[[ xX]\]\s+(?:\d+(?:\.\d+)*[.)]?\s+)?', '', line)
            yield level, capability, norm(body)


def task_problems(path, unique, mapped):
    yield from task_problems_from_rows(task_rows(path), unique, mapped)


def task_problems_from_rows(iterator, unique, mapped, *, root=None):
    rows = list(iterator)
    used, index = set(), {}
    # Titles may themselves contain " - " or " в ". Index every possible boundary.
    for i, (level, cap, body) in enumerate(rows):
        for split in re.finditer(r"(?= (?:-|в) )", body):
            index.setdefault((cap or "", body[:split.start()]), []).append((i, level, split.start()))
    for c, r, s in unique:
        matches = [row for scope in {c, ""} for phrase in (f'«{r}» / «{s}»', f'{r} / {s}')
                   for row in index.get((scope, phrase), ())]
        label = f'{c} / {r} / {s}'
        if len(matches) != 1 or matches[0][0] in used:
            yield 'Не найдена единственная задача: ' + label
            continue
        i, level, split = matches[0]
        suffix = rows[i][2][split:]
        tail = suffix.strip()
        used.add(i)
        test = mapped.get((c, r, s))
        if test:
            if test['run'] != level:
                yield 'Другой уровень: ' + label
            filename = re.match(r'(?:-|в)\s+(?:`([^`]+)`|(\S+))', tail)
            expected = (filename[1] or filename[2]).rstrip(',.') if filename else ''
            actual = test['file'].replace('\\', '/')
            if not expected or not (actual == expected or actual.endswith('/' + expected)):
                yield 'Проверь путь теста: ' + label
            if root is not None:
                exact = Path(test["file"]).relative_to(root).as_posix()
                if not any(suffix.startswith(sep + chr(96) + exact + chr(96)) for sep in (" - ", " в ")):
                    yield "Task must cite the exact suite path under M: " + label
    for i, (_, _, body) in enumerate(rows):
        if i not in used:
            yield 'Задача без однозначного сценария: ' + body


def main(argv=None):
    try:
        return evaluate(argv)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        print(f'Неверные данные: {error}')
        return 2


def evaluate(argv=None):
    parser = argparse.ArgumentParser(description='Покрытие сценариев OpenSpec тестами Jest')
    parser.add_argument('--openspec', required=True, help='вывод openspec show <имя> --json')
    parser.add_argument('--jest', required=True, action='append',
                        help='вывод jest --json; модульные и интеграционные - флаг на каждый файл')
    parser.add_argument('--tasks', help='tasks.md с уровнями. Первый --jest для integration, второй для unit')
    parser.add_argument('--base-spec', action='append', default=[],
                        help='JSON основной возможности, повторить для каждой покрываемой возможности')
    return compare(parser.parse_args(argv))


def compare(args, *, emit=print, details=None):
    """Use one scenario check for the original CLI and combined Apply validation."""
    if args.tasks and len(args.jest) != 2:
        raise ValueError('Для --tasks нужны два отчёта, сначала int, затем unit')
    try:
        raw_spec = Path(args.openspec).read_bytes()
        spec = json.loads(raw_spec.decode('utf-8'), object_pairs_hook=unique_fields)
    except (OSError, ValueError) as error:
        emit(f'Не прочитать входной файл: {error}')
        return 2
    if not isinstance(spec, dict):
        emit('Не тот формат: нужен JSON-объект из openspec show --json и из jest --json')
        return 2
    runs = []
    for path in args.jest:
        try:
            data = read_run(path)
        except (OSError, ValueError) as error:
            emit(f'Не прочитать входной файл {path}: {error}')
            return 2
        if not isinstance(data, dict):
            emit(f'Не тот формат {path}: нужен JSON-объект из jest --json')
            return 2
        runs.append(data)

    errors = [x.get('message', '') for x in spec.get('status') or [] if isinstance(x, dict) and x.get('severity') == 'error']
    if errors:
        emit('OpenSpec вернул ошибку вместо изменения: ' + '; '.join(errors))
        return 2

    scenarios, removed, renamed = read_openspec(spec)
    # A test-only change can have an empty delta. Merge the selected published
    # contracts, leaving a changed, renamed or removed requirement to its delta.
    replaced = {(norm(c), norm(r)) for c, r, _ in scenarios + renamed}
    replaced.update((norm(c), norm(r)) for c, r in removed)
    for path in args.base_spec:
        original = json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique_fields)
        if (not original.get('requirements') or 'deltas' in original or not original.get('id')
                or any(row.get('severity') == 'error' for row in original.get('status') or [])):
            raise ValueError('Нет данных основной спецификации в ' + path)
        main_rows, _, _ = read_openspec(original)
        scenarios.extend(row for row in main_rows if (norm(row[0]), norm(row[1])) not in replaced)
    tests, broken, files = [], [], set()
    for index, (report, data) in enumerate(zip(args.jest, runs)):
        if args.tasks and Path(report).parent.parent.name == "suite-runs":
            if Path(report).name != ("integration.json", "unit.json")[index]:
                raise ValueError("Перепутаны наборы Jest 27")
        run_tests, run_broken, run_files = tests_from_jest(data, report, index)
        tests += run_tests
        broken += run_broken
        for path in run_files:
            if path in files:
                broken.append('Файл в нескольких наборах: ' + path)
            files.add(path)
    if not scenarios and not removed and not renamed:
        emit('В выводе OpenSpec нет сценариев (ADDED/MODIFIED или требований спецификации). '
              'Проверь, что передан вывод openspec show <имя> --json, а не другой файл.')
        return 1

    seen, dups = set(), set()
    for capability, req, sc in scenarios:
        key = (norm(capability), norm(req), norm(sc))
        if key in seen:
            dups.add(f'{capability} / «{req}» / «{sc}»')
        seen.add(key)
    unique = list(dict.fromkeys((norm(c), norm(r), norm(s)) for c, r, s in scenarios))
    if args.tasks:
        tests = map_variants(task_rows(args.tasks), unique, tests)
    current = {(c, r) for c, r, _ in unique}

    missing, outside, failed, skipped, known_bugs, ok = [], [], [], [], [], []
    mapped, duplicates, by_title = {}, [], {}
    for test in tests:
        for ancestor in set(test["ancestors"]):
            by_title.setdefault((ancestor, test["title"]), []).append(test)
    for c, r, s in unique:
        label = f'{c} / «{r}» / «{s}»'
        candidates = by_title.get((r, s), ())
        matched = [t for t in candidates if t['ancestors'] == [c, r]]
        if len(matched) > 1:
            duplicates.append(label)
        if not matched:
            (outside if candidates else missing).append(label)
        elif any(t['status'] == 'failed' for t in matched):
            failed.append(label)
        elif all(t['status'] in ('pending', 'skipped', 'todo', 'disabled') for t in matched):
            skipped.append(label)
        elif any(t['failing'] for t in matched if t['status'] == 'passed'):
            known_bugs.append(label)
        elif len(matched) == 1 and matched[0]['status'] == 'passed':
            mapped[c, r, s] = matched[0]
            ok.append(label)

    extra = sorted({f"{t['file']}: «{' › '.join(t['ancestors'])}» › «{t['title']}»"
                    for t in tests for c in t['ancestors'] for r in t['ancestors']
                    if (c, r) in current and (t['ancestors'] != [c, r] or (c, r, t['title']) not in seen)})

    stale = sorted({f"{t['file']}: «{' › '.join(t['ancestors'])}» › «{t['title']}» (требование «{name}» {what})"
                    for t in tests
                    for c, name, what in [(norm(c), norm(n), 'удалено') for c, n in removed]
                    + [(norm(c), norm(f), 'переименовано') for c, f, _ in renamed]
                    if (c, name) not in current and c in t['ancestors'] and name in t['ancestors']})

    renamed_without_scenarios = sorted({f'{c} / «{f}» → «{to}»' for c, f, to in renamed
                                        if (norm(c), norm(to)) not in current})

    def block(title, items):
        if items:
            emit(title)
            for item in items:
                emit(f'  - {item}')

    mismatches = list(task_problems(args.tasks, unique, mapped)) if args.tasks else []
    block('Ошибки или пересечения прогонов Jest, включая файлы, которые не запустились:', sorted(set(broken)))
    block('Несколько тестов на один сценарий:', duplicates)
    block('Расхождения с tasks.md:', mismatches)
    block('Повторяющиеся сценарии (одинаковое название в одном требовании - переименовать, иначе один тест закроет оба):', sorted(dups))
    block('Сценарии без теста:', missing)
    block('Сценарии, где тест есть, но не под describe возможности (добавить внешний describe с именем возможности):', outside)
    block('Сценарии с упавшим тестом:', failed)
    block('Сценарии только с пропущенными тестами (skip, todo):', skipped)
    block('Сценарии с известным багом (it.failing: требование пока не выполняется, нужен тикет; архив ждёт решения):', known_bugs)
    block('Тесты под требованием, но без такого сценария (переименован или лишний?):', extra)
    block('Тесты удалённого или переименованного требования (удалить, перенести по Migration или переименовать describe):', stale)
    block('Переименованные требования без MODIFIED под новым именем (сценарии не проверить - добавить MODIFIED со всеми сценариями):', renamed_without_scenarios)
    emit(f'Совпадений по именам с прошедшими тестами: {len(ok)} из {len(unique)}')
    if any((broken, dups, duplicates, mismatches, missing, outside, failed, skipped,
            stale, renamed_without_scenarios, extra, known_bugs)):
        emit('Сверка не пройдена. Условия выше требуют разбора.')
        return 1
    if details is not None:
        details.update(count=len(unique), change=spec.get('id'), root=spec.get('root'), runs=runs,
                       show_hash=hashlib.sha256(raw_spec).hexdigest())
    if not unique:
        emit('В изменении только REMOVED или RENAMED: сценариев для проверки нет, тестов удалённых требований не осталось')
    else:
        emit('Покрытие сценариев полное' + (', уровни и пути сверены' if args.tasks else ' по именам, уровни не проверены'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
