"""Read the three Jest reports for one test. No execution or restoration of module code."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    require(path.is_file() and not path.is_symlink(), 'Нужен обычный файл ' + str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect(args):
    require(args.codes == [0, 1, 0], 'Проверь коды трёх запусков Jest')
    reports = [args.before, args.during, args.after]
    require(len({p.resolve() for p in reports}) == 3, 'Нужны три разных отчёта')
    snapshots = [args.original, args.changed, args.source]
    require(len({p.resolve() for p in snapshots}) == 3, 'Нужны отдельные копии и исходник')
    hashes = [digest(p) for p in snapshots]
    require(hashes[0] == hashes[2], 'Исходник не совпал с оригиналом')
    require(hashes[1] != hashes[0], 'Копия мутации совпала с оригиналом')
    started = []
    matcher = ''
    for index, path in enumerate(reports):
        data = json.loads(path.read_text(encoding='utf-8'))
        ts = data.get('startTime')
        require(isinstance(ts, (int, float)) and ts > 0, 'Нет времени начала прогона')
        started.append(ts)
        red = index == 1
        require(data.get('success') is (not red) and not data.get('wasInterrupted'),
                'Не подтверждён исход прогона ' + str(path))
        require(data.get('numFailedTests') == int(red) and
                data.get('numFailedTestSuites') == int(red) and
                data.get('numPassedTests') == int(not red) and
                data.get('numRuntimeErrorTestSuites') == 0,
                'Запускай только целевой тест, исключи сбой окружения')
        suites = data.get('testResults')
        require(isinstance(suites, list) and len(suites) == 1, 'Нужен один тестовый файл')
        suite = suites[0]
        require(Path(suite['name']).resolve() == args.file.resolve(), 'Другой файл теста')
        status = 'failed' if red else 'passed'
        # A successful -t run in Jest 30 reports a focused suite if other rows were omitted.
        allowed = ('failed',) if red else ('passed', 'focused')
        require(suite['status'] in allowed, 'Сбой файла или отсутствие целевого падения')
        candidates = [a for a in suite['assertionResults'] if a.get('fullName') == args.name]
        require(len(candidates) == 1, 'Нужен ровно один тест с точным fullName')
        test = candidates[0]
        require(test.get('status') == status and not test.get('failing')
                and test.get('invocations', 1) == 1 and not test.get('retryReasons'),
                'Пропуск, повтор, it.failing или неверный статус целевого теста')
        if red:
            details = test.get('failureDetails') or []
            require(len(details) == 1 and isinstance(details[0], dict) and test.get('failureMessages'),
                    'Нет однозначной причины падения. Проверь вручную')
            result = details[0].get('matcherResult') or {}
            matcher = result.get('name')
            require(matcher and result.get('pass') is False,
                    'Не подтверждено падение ожидания Jest. Сверь причину вручную')
    require(started[0] < started[1] < started[2], 'Запуски устарели или перепутаны')
    return dict(test=args.name, matcher=matcher, original_sha256=hashes[0],
                mutant_sha256=hashes[1], restored=True, reports=[digest(p) for p in reports],
                manual_check='Сверь diff, проверяемый THEN, failureMessages и место ошибки')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('file', 'source', 'original', 'changed', 'before', 'during', 'after'):
        parser.add_argument('--' + key, type=Path, required=True)
    parser.add_argument('--name', required=True, help='точное fullName из JSON')
    parser.add_argument('--codes', type=int, nargs=3, required=True, help='фактические коды трёх команд')
    try:
        print(json.dumps(inspect(parser.parse_args()), ensure_ascii=False))
        return 0
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as error:
        print('Мутация не подтверждена: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
