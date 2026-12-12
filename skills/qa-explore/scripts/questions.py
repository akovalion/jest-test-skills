"""Inspect the team's Open Questions format without modifying project files."""
from datetime import date
import re

KEY = r'OQ-[0-9]{3,}'


def inspect_questions(folder, task):
    text = (folder / 'design.md').read_text(encoding='utf-8')
    sections = re.findall(r'(?ms)^## Open Questions[ \t]*\n(.*?)(?=^##? |\Z)', text + '\n')
    errors, opened, closed, seen = [], [], [], set()
    if len(sections) > 1:
        errors.append('Несколько разделов Open Questions')
    proposal = (folder / 'proposal.md').read_text(encoding='utf-8')
    legacy = r'(?im)^#{1,4}[ \t]+(?:вопросы(?: владельцу)?|открытые вопросы|open questions)[ \t]*$'
    alternate = re.sub(r'(?m)^## Open Questions[ \t]*$', '', text)
    if re.search(legacy, alternate) or re.search(legacy, proposal):
        errors.append('Проверь прежний список вопросов и перенеси его в design.md')
    section = '\n'.join(sections)
    items = list(re.finditer(r'(?ms)^### (' + KEY + r')[ \t]*\n(.*?)(?=^### |\Z)', section))
    extra = section[:items[0].start()] if items else section
    if extra.strip().casefold() not in ('', 'нет', 'нет.', 'нет открытых вопросов.'):
        errors.append('Проверь вопросы, записанные вне формата OQ')
    for item in items:
        number, body = item.groups()
        if number in seen:
            errors.append('Повтор ' + number)
        seen.add(number)
        fields = {}
        for label, value in re.findall(r'(?m)^- ([^:\n]+?) - ([^\n]+)$', body):
            if label in fields:
                errors.append(f'{number}: повтор поля {label}')
            fields[label] = value.strip()
        status = fields.get('Статус', '').casefold()
        for name in ['Статус', 'Вопрос', 'Факт', 'Связь', 'До ответа']:
            if fields.get(name, '').casefold() in ('', '-', '...', 'уточнить', 'tbd'):
                errors.append(f'{number}: пропущено поле {name}')
        if status == 'закрыт':
            closed.append(number)
            for name in ['Решение', 'Источник']:
                if fields.get(name, '').casefold() in ('', '-', 'нет', '...', 'уточнить', 'tbd'):
                    errors.append(f'{number}: пропущено поле {name}')
            try:
                value = fields.get('Дата', '')
                if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                    raise ValueError('Ожидалась дата YYYY-MM-DD')
                date.fromisoformat(value)
            except ValueError:
                errors.append(f'{number}: нужна дата решения')
        elif status == 'открыт':
            opened.append(number)
        else:
            errors.append(f'{number}: не распознан статус')
    delta = [p.read_text(encoding='utf-8') for p in (folder / 'specs').glob('**/spec.md')]
    draft = re.compile(r'предварительно по факту|предварительная гипотеза|гипотеза по коду', re.I)
    for spec in delta:
        for line in spec.splitlines():
            if draft.search(line) and not set(re.findall(r'\b' + KEY + r'\b', line)).intersection(opened):
                errors.append('Осталась предварительная формулировка без открытого OQ')
    delta.extend([proposal,
                  (folder / 'tasks.md').read_text(encoding='utf-8')])
    related = set(re.findall(r'\b' + KEY + r'\b', text + '\n' + '\n'.join(delta)))
    errors.extend('Нет записи в design.md: ' + item for item in sorted(related - seen))
    if re.search(r'(?m)^### (?!OQ-[0-9]{3,}[ \t]*$)', section):
        errors.append('Проверь заголовок OQ')
    pending = task / 'oq-pending.md'
    if pending.is_symlink() or pending.resolve() != pending:
        raise ValueError('Unsafe pending questions path')
    incoming = pending.exists() and pending.stat().st_size > 0
    return dict(open=opened, closed=closed, issues=errors, pending=incoming,
                block_archive=bool(opened or errors or incoming))
