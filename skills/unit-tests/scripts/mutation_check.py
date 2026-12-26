"""Read the three Jest reports for one test or a declared group. No execution or restoration of module code."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import sys

sys.dont_write_bytecode = True


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    require(len(pairs) == len(dict(pairs)), "Duplicate JSON key in mutation evidence")
    return dict(pairs)


def digest(path):
    require(path.is_file() and not path.is_symlink(), 'Нужен обычный файл ' + str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_stage(data, file, targets, red, strict=True, *, individual=False):
    """Check all targets and no other executed tests in a single Jest report."""
    expected = {target['name']: target for target in targets}
    count = len(expected)
    require(count and count == len(targets), 'Пустая группа или повтор fullName')
    require(data.get('success') is (not red) and not data.get('wasInterrupted'),
            'Неверный результат или прерывание Jest')
    require(data.get('numFailedTests') == (count if red else 0) and
            data.get('numFailedTestSuites') == int(red) and
            data.get('numPassedTests') == (0 if red else count) and
            data.get('numRuntimeErrorTestSuites') == 0,
            'Цель выжила, пропущена, есть постороннее падение или сбой окружения')
    suites = data.get('testResults')
    require(isinstance(suites, list) and len(suites) == 1, 'Нужен один тестовый файл')
    suite = suites[0]
    require(Path(suite['name']).resolve() == file.resolve(), 'Другой файл теста')
    allowed = ('failed',) if red else ('passed', 'focused')
    require(suite['status'] in allowed, 'Сбой файла или отсутствие целевого падения')
    results = suite['assertionResults']
    if strict:
        require(data.get('numTotalTestSuites') == 1 and data.get('numTotalTests') == len(results)
                and not (data.get('snapshot') or {}).get('failure'), 'Неполный отчёт или ошибка снимков')
    matched = {}
    for row in results:
        name = row['fullName']
        if name not in expected:
            require(row.get('status') in ('pending', 'skipped', 'todo', 'disabled'), 'Выполнился посторонний тест')
            continue
        require(name not in matched and row.get('status') == ('failed' if red else 'passed')
                and row.get('failing') is False and type(row.get('invocations')) is int
                and row['invocations'] == 1 and not row.get('retryReasons')
                and (red or type(row.get('numPassingAsserts')) is int and row['numPassingAsserts'] > 0),
                'Дубль, пропуск, повтор, it.failing или неверный статус целевого теста')
        if strict:
            target = expected[name]
            location = row.get('location') or {}
            require(type(location.get('line')) is int and location['line'] <= target['line'],
                    'Матчер расположен до объявления теста. Исключи падение в общем хуке')
            require(type(location.get('line')) is int and location['line'] > 0
                    and type(location.get('column')) is int and location['column'] >= 0
                    and row.get('ancestorTitles') == target['ancestors']
                    and row.get('title') == target['title']
                    and ' '.join([*target['ancestors'], target['title']]) == name,
                    'Изменилась иерархия describe, имя it или нет точной позиции теста')
        matched[name] = ''
        if not red:
            require(not row.get('failureMessages') and not row.get('failureDetails'), 'Ошибки на зелёном прогоне')
            continue
        details = row.get('failureDetails') or []
        messages = row.get('failureMessages') or []
        require(len(details) == 1 and isinstance(details[0], dict) and len(messages) == 1,
                'Нет однозначной причины падения. Проверь вручную')
        result = details[0].get('matcherResult') or {}
        matcher = result.get('name')
        # Jest 27/30 can omit the name of a spy matcher. A generic assertion or stack
        # alone is never sufficient. Keep the pass flag and exact source frame checks.
        if strict:
            wanted = expected[name]['matcher']
            message = messages[0].removeprefix('Error: ')
            if wanted == 'toHaveBeenCalledTimes':
                counts = re.match(
                    r'expect\((?:jest\.fn\(\)|[^()\r\n]+)\)\.toHaveBeenCalledTimes\(expected\)\r?\n\r?\n'
                    r'Expected number of calls: (0|[1-9]\d*)\r?\nReceived number of calls: (0|[1-9]\d*)(?=\r?\n|$)',
                    message)
                require(matcher in (None, wanted) and counts and counts[1] != counts[2] and
                        ('message' not in result or result['message'] == counts[0]),
                        'Нет однозначного расхождения числа вызовов')
                matcher = wanted
            elif not matcher and individual and re.match(r'expect\([^\n]*?\)\.(?:not\.)?' + re.escape(wanted) + r'\(', message):
                matcher = wanted
        require(matcher and result.get('pass') is False, 'Не подтверждено падение ожидания Jest')
        if strict:
            target = expected[name]
            require(matcher == target['matcher'], 'Упал другой matcher')
            frames = [s.strip() for s in messages[0].splitlines() if s.strip().startswith('at ')]
            # Jest 30 async assertions can prepend exactly one internal expect frame.
            if len(frames) > 1 and re.fullmatch(
                    r'at (?:Object\.)?' + re.escape(matcher) +
                    r' \((?:[^()\n]+/)?node_modules/expect/build/index\.js:[1-9]\d*:[1-9]\d*\)', frames[0]):
                frames = frames[1:]
            frame = frames[0] if frames else ''
            needle = re.escape(str(file.resolve())) + ':' + str(target['line']) + r':[1-9]\d*\)?$'
            require(re.search(r'(?:^|[ (])' + needle, frame), 'Упал другой expect или нет точной строки')
        matched[name] = matcher
    require(set(matched) == set(expected), 'Нужен ровно один результат на каждый fullName')
    return matched


def inspect(args):
    require(args.codes == [0, 1, 0], 'Проверь коды трёх запусков Jest')
    reports = [args.before, args.during, args.after]
    require(len({p.resolve() for p in reports}) == 3, 'Нужны три разных отчёта')
    snapshots = [args.original, args.changed, args.source]
    require(len({p.resolve() for p in snapshots}) == 3, 'Нужны отдельные копии и исходник')
    hashes = [digest(p) for p in snapshots]
    require(hashes[0] == hashes[2], 'Исходник не совпал с оригиналом')
    require(hashes[1] != hashes[0], 'Копия мутации совпала с оригиналом')
    started, report_hashes = [], []
    previous_end = None
    positions = []
    targets = getattr(args, 'targets', None)
    strict = targets is not None
    if not strict:
        targets = [{'name': args.name}]
    for index, path in enumerate(reports):
        require(path.is_file() and not path.is_symlink(), 'Нужен обычный файл ' + str(path))
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        report_hashes.append(hashlib.sha256(raw).hexdigest())
        if getattr(args, "supplement", None):
            data = args.supplement(path, data)
        ts = data.get('startTime')
        require(type(ts) in (int, float) and ts > 0 and ts >= getattr(args, 'since', 0),
                'Нет времени начала прогона или результат устарел')
        saved_at = path.stat().st_mtime_ns // 1_000_000 + 10
        require(ts <= saved_at, "Mutation starts after its saved report")
        require(previous_end is None or previous_end <= ts, "Overlapping mutation phases")
        started.append(ts)
        red = index == 1
        matches = check_stage(data, args.file, targets, red, strict, individual=getattr(args, 'individual', False))
        previous_end = data["testResults"][0].get("endTime")
        require(previous_end is None or type(previous_end) in (float, int) and ts <= previous_end <= saved_at,
                "Invalid endTime for mutation phase")
        if strict:
            positions.append({a['fullName']: a['location'] for a in data['testResults'][0]['assertionResults']
                              if a['fullName'] in matches})
        if red:
            matchers = matches
    require(started[0] < started[1] < started[2], 'Запуски устарели или перепутаны')
    require(not strict or positions[0] == positions[1] == positions[2], 'Тест сменил позицию')
    require(report_hashes == [digest(p) for p in reports], "Mutation report changed during validation")
    selected = dict(tests=matchers) if strict else dict(test=args.name, matcher=matchers[args.name])
    return dict(**selected, original_sha256=hashes[0],
                mutant_sha256=hashes[1], restored=True, reports=report_hashes,
                manual_check='Сверь diff, проверяемый THEN, failureMessages и место ошибки')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('file', 'source', 'original', 'changed', 'before', 'during', 'after'):
        parser.add_argument('--' + key, type=Path, required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--name', help='точное fullName из JSON')
    choice.add_argument('--targets', type=Path, help='targets.json из согласованной серии')
    parser.add_argument('--circus27', action='store_true', help='сверить дополнительные данные Jest 27.5.1')
    parser.add_argument('--codes', type=int, nargs=3, required=True, help='фактические коды трёх команд')
    try:
        args = parser.parse_args()
        if args.circus27:
            import importlib.util
            require(args.targets is not None, 'Для circus27 нужны цели проверенной серии')
            def helper(name):
                path = Path(__file__).resolve().parents[2] / "qa-apply/scripts" / (name + ".py")
                require(path.resolve() == path, 'Недопустимая ссылка на помощник')
                spec = importlib.util.spec_from_file_location(name, path)
                instance = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(instance)
                return instance
            adapter, io = helper("circus27"), helper("mutation_io")
            args.supplement = lambda path, data: adapter.supplement(io, path, data)
        if args.targets is not None:
            args.targets = json.loads(args.targets.read_text(encoding="utf-8"), object_pairs_hook=unique)
            require(isinstance(args.targets, list) and all(isinstance(t, dict)
                    and type(t.get('line')) is int and t['line'] > 0 and t.get('matcher') and t.get('name')
                    for t in args.targets), 'Неверный список целей')
        print(json.dumps(inspect(args), ensure_ascii=False))
        return 0
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as error:
        print('Мутация не подтверждена: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
