# Происхождение комплекта

Адаптация для Jest и GigaCode, 12 декабря 2026 г. Основана на [официальной версии OpenSpec 2.2.0](https://github.com/Fission-AI/OpenSpec/releases/tag/v2.2.0) и [шести исходных процессах](https://openspec.dev/docs/skills). Шесть папок с префиксом `qa-` написаны для автономного тестируемого модуля. Они используют установленные команды OpenSpec и входят в комплект вместе с тремя существующими скиллами Jest. Это локальная адаптация. Официальное обновление OpenSpec не обновляет наши инструкции.

## Обновление проверок

В ручной набор перенесены автономные версии проверки покрытия и исходных результатов, доказательств мутаций и расчёта области ревью из QA Module. Они используют собственные каталоги скиллов и отчётов. Для их работы второй комплект не требуется. Имена девяти скиллов сохранены.

## Что сохранено и что добавлено

| Оригинал | Команда комплекта | Что адаптировано |
|---|---|---|
| openspec-explore | qa-explore | Границы модуля, реальные стыки, режим чтения |
| openspec-propose | qa-propose | Один план на два уровня, проверка области записи, передача на ревью |
| openspec-update-change | qa-update | Правка действующего плана по замечаниям и ответам с источниками |
| openspec-apply-change | qa-apply | Подтверждение версии, две методики Jest, мутации, команды запуска |
| openspec-verify-change | qa-verify | Сверка требований с проверками THEN, двумя отчётами Jest и реальными результатами |
| openspec-archive-change | qa-archive | Проверка актуальности и ответов, согласованный перенос через CLI, контроль основной спецификации |

Основа - выход `getSkillTemplates` и `generateSkillFiles` из `dist/core/shared/skill-generation.js` опубликованного [пакета @fission-ai/openspec 2.2.0](https://www.npmjs.com/package/@fission-ai/openspec/v/2.2.0). Ниже SHA-256 исходных шаблонов SKILL.md, сгенерированных без дополнительного преобразования для отдельных инструментов. Лицензия на использованный материал в [LICENSE-OpenSpec.txt](LICENSE-OpenSpec.txt). Из официальных шаблонов взяты рабочие шаги, проверки и структура. Механика по умолчанию для других инструментов, внешних хранилищ, нескольких проектов и автоматических действий не включена.

```text
81c4a24b2ed87c88b79b965c8e62550560d281db1b8d59d9a664e240c947c427  openspec-apply-change/SKILL.md
53fd039da90314e4d846e626db0a8d36bbb8812b51bdef89c119c380d6238615  openspec-archive-change/SKILL.md
0903eb67595e9deb154d86f0cc4b3e1c4c79177f186651ce9833ced60a9fc0d2  openspec-explore/SKILL.md
06cfcaf42485dea82df48e94a2c0287c549db7df5a43a643e0ad61017c6c9d1a  openspec-propose/SKILL.md
327fb9d33e4595ee72390c6a7de4d6453d93d83e5119c05e9b3c40dfe2866d1a  openspec-update-change/SKILL.md
aec3922010d58871ac2ce87dc06736f853550e9f2f241c0d95177f62faa952be  openspec-verify-change/SKILL.md
```

Версия 3 изменяет все девять инструкций. Три Jest-скилла взяты за основу из локального набора от 12 декабря 2026 г. и согласованы с шестью этапами QA. К штатной схеме добавлены обязательный design для этого процесса, единый формат OQ, аудит и согласование замены старых проверок, независимое ревью и проверка результатов мутаций. Это правила комплекта. Ограничение в 24 000 байт на отдельный Markdown комплекта выбрано для запаса при чтении. Универсальный лимит в 25 000 символов для Markdown в документации CLI не подтверждён. Сравнивай с установленными копиями все девять папок. Исходные хеши выше относятся только к штатным шаблонам OpenSpec.

## Справка

- [Схема работы OpenSpec](https://openspec.dev/docs/quickstart) и [команды CLI](https://openspec.dev/docs/cli).
- [Схема spec-driven и skip_specs](https://openspec.dev/docs/schemas/spec-driven). Сценарии для изменений только в тестах берутся из имеющихся требований.
- [Проверки Jest](https://jestjs.io/docs/expect) и [результаты мутационного тестирования Stryker](https://stryker-mutator.io/docs/mutation-testing-elements/mutant-states-and-metrics/). В комплекте используется точечная проверка утверждения, собственный журнал и три адресных запуска Jest. Установка Stryker по умолчанию не требуется.
- [Собственные скиллы с отдельными именами](https://openspec.dev/docs/upgrade-to-2).
- [Загрузка скиллов GigaCode CLI](https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/skills), [контекст и память](https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/memory), [субагенты и fork](https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/subagents).
