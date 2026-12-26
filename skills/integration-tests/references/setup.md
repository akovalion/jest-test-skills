# Окружение интеграционных тестов

В режиме настоящей БД тесты ходят в отдельную тестовую PostgreSQL. Для подменённой БД смотри `backend.md`, раздел 11. Сеть, MSW, nock и окружение экрана описаны в `network.md`. В репозитории используй существующее окружение. Примеры ниже предназначены для настройки с нуля. Обновлённую процедуру создания и удаления баз нужно проверить в разрешённой изолированной среде. Для другой СУБД согласуй с пользователем адаптацию кода с той же изоляцией.

## 0. Что проверить до работы

- **Откуда берётся БД**: Testcontainers в зависимостях, `docker-compose*.yml` с сервисом БД, переменные вида `DATABASE_URL`, `TEST_DATABASE_URL` в `.env.test`, `.env.example`, конфиге CI. Docker - `docker info` отвечает без ошибки.
- **Как готовится схема**: Prisma `migrate deploy`, Knex `migrate:latest`, TypeORM `migration:run`, Sequelize, node-pg-migrate, свои SQL-файлы (раздел 6). **Как изолируются тесты**: база на воркер, очистка таблиц, транзакции (раздел 5).
- **Куда на самом деле подключается код** - по коду, а не по `.env.test`: `grep -rn "DATABASE_URL\|dotenv\|DB_HOST\|PGHOST" src test --exclude-dir=node_modules`, какой `.env` грузится при `NODE_ENV=test` (Jest ставит его сам), есть ли синглтон пула или ORM, `dotenv` с `override: true` (раздел 4).

## 1. Отдельный конфиг Jest

Для автономного модуля используй [правила размещения](../../unit-tests/references/module.md), раздел 3. Пример для тестовой папки `test` и сценария с БД. Для публичного стыка без БД пропусти её настройку и хуки.

```js
// test/jest.integration.config.cjs
module.exports = {
  testEnvironment: 'node',
  rootDir: '..',
  testMatch: ['<rootDir>/test/integration/**/*.int.test.js'],
  globalSetup: '<rootDir>/test/integration/global-setup.js',
  globalTeardown: '<rootDir>/test/integration/global-teardown.js',
  setupFiles: ['<rootDir>/test/integration/env.js'],
  testTimeout: 15000,
};
```

- В автономном модуле `test:int` запускает интеграционный конфиг, `test:unit` исключает `*.int.test.*`. Проверь оба `--listTests` и общий `test` по `../../unit-tests/references/module.md`, раздел 3.
- Тесты экрана (`test/integration/screens/`) - отдельным проектом в `projects` этого конфига: `testEnvironment: 'jest-fixed-jsdom'`, без `globalSetup` с БД (`network.md`, раздел 3). Проект API - `node`, `globalSetup` и `globalTeardown`.
- TypeScript - тот же `transform`, что у модульного конфига (ts-jest, babel-jest, @swc/jest).
- `testTimeout` - 10-30 секунд на тест: подключение к БД и миграции медленнее, но тест, который ждёт минуту, ждёт реальное время - это дефект.

## 2. Где взять PostgreSQL

| Вариант | Когда | Что учесть |
|---|---|---|
| Как уже сделано в репозитории | всегда первым | не менять без причины и согласия |
| Testcontainers | Docker есть и разрешён (правила команды: скачивание образов) | чистая БД на каждый прогон, та же мажорная версия, что в проде; на macOS нужен Docker Desktop, Colima, Podman или Rancher |
| Отдельная база в локальной PostgreSQL | Docker нет или нельзя | у пользователя БД нужно право `CREATEDB`; без него - одна тестовая база и последовательный прогон (раздел 5) |
| Сервис в docker-compose | в репозитории уже есть `docker-compose` для тестов | запуск compose - скриптом репозитория; тесты только подключаются |

В этом режиме pg-mem, SQLite и моки репозитория вместо PostgreSQL не используются: другие типы, ограничения, блокировки и SQL - тест зелёный там, где прод упадёт. Подмена слоя данных - это отдельный режим «подменённая» со своим перечнем того, что он не ловит (`backend.md`, раздел 11). Мажорная версия тестовой PostgreSQL - как в проде (инструкции репозитория, образ в CI или вопрос разработчику).

## 3. Защита от чужой БД

Окружение удаляет и создаёт базы и чистит таблицы. Защита проверяет **все** строки подключения до первой команды `DROP`, `TRUNCATE` или `DELETE`: проверка после `DROP` опоздает.

```js
// test/integration/db-safety.js - без импорта приложения: его подключает и env.js (раздел 4)
const LOCAL = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);
function assertSafeDbUrl(url, { requireTestName = true } = {}) {
  const u = new URL(url);
  if (!['postgres:', 'postgresql:'].includes(u.protocol)) throw new Error(`Неизвестная схема строки подключения: ${u.protocol}`);
  for (const key of u.searchParams.keys()) {
    if (key !== 'sslmode') throw new Error('В примере разрешён только параметр sslmode');
  }
  const host = u.hostname;
  const db = decodeURIComponent(u.pathname.slice(1));
  if (!LOCAL.has(host)) throw new Error(`Тесты пишут в БД только на локальном хосте, а не на ${host}`);
  if (requireTestName && (!/^[a-z][a-z0-9_]{0,62}$/.test(db) || !/(^|_)test(_|$)/.test(db))) {
    throw new Error('Требуется короткое имя тестовой БД с отдельной частью test');
  }
  return u.toString();
}
// База своего воркера (globalSetup раздела 4 задаёт TEST_DB_BASE)
function workerDbUrl() {
  const { TEST_DB_BASE: base, JEST_WORKER_ID: id } = process.env;
  if (!/^[a-z][a-z0-9_]{0,15}_test_[0-9a-f]{24}$/.test(base || '') || !/^[1-9][0-9]{0,8}$/.test(id || '')) {
    throw new Error('Проверь globalSetup интеграционного конфига и номер воркера');
  }
  const u = new URL(process.env.TEST_ADMIN_DATABASE_URL);
  u.pathname = `/${base}_${id}`;
  return assertSafeDbUrl(u.toString());
}
module.exports = { assertSafeDbUrl, workerDbUrl };
```

- Для примера задай явный локальный хост. Пустой хост и параметры подмены адреса или БД запрещены. Если конфигурация требует дополнительных параметров помимо `sslmode`, отдельно проверь фактическое подключение до адаптации примера.
- Unix-сокет защита не принимает: сокет тоже можно пробросить через `ssh`. Локальная PostgreSQL - подключаться к `127.0.0.1`, защиту не ослаблять.
- **`localhost` ещё не значит «своя база».** `kubectl port-forward`, `ssh -L` и облачные прокси слушают `127.0.0.1`, а ведут на сервер стенда. До первого прогона: `lsof -nP -iTCP:<порт> -sTCP:LISTEN`, где `<порт>` - из строки подключения, без него - `PGPORT`, иначе 5432. Порт должен слушать `postgres` или процесс Docker-среды, а не `kubectl`, `ssh`, `cloud-sql-proxy` и подобные. Colima, Rancher Desktop и Lima пробрасывают порты через `ssh` - для них сверить порт с `docker ps`. Пустой вывод (порт слушает процесс другого пользователя) или сомнение - вопрос пользователю, без `sudo`.
- Testcontainers отдаёт `localhost` или `127.0.0.1` - защита проходит. Docker на удалённой машине - добавлять хост в список только по решению пользователя.
- Только для административного подключения к отдельной локальной PostgreSQL можно отключить требование к имени базы через `requireTestName: false`. Все остальные проверки остаются. Разрешение на создание и очистку баз проверь заранее. В разделе 4 `TEST_DB_NAME` задаёт только префикс, `TEST_DB_BASE` формирует сам запуск.
- Хелпер очистки таблиц, если он есть (общая база, раздел 5), сам вызывает защиту на своей строке подключения и чистит явный список таблиц, а не всё подряд из `information_schema`.
- Защиту не ослаблять «на время»: она стоит между тестом и чужими данными.

## 4-10. Изолированная БД, миграции и CI

Только в режиме настоящей БД прочитай [оставшиеся разделы 4-10](postgres.md). Фейку хранилища они не требуются.
