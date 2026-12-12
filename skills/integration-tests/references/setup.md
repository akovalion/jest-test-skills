# Окружение интеграционных тестов

Режим «настоящая БД»: тесты ходят в отдельную тестовую PostgreSQL. Режим «подменённая» - `backend.md`, раздел 11; сеть наружу, MSW, nock и окружение экрана - `network.md`. В репозитории уже есть своё окружение - работать в нём, этот справочник - для пробелов и настройки с нуля. Проверено на Jest 30, Node 26, PostgreSQL 18, кроме помеченного «по документации». Другая СУБД (MySQL, MongoDB) - те же принципы: отдельная тестовая база, защита по хосту и имени до первой очистки, база на воркер; код окружения адаптировать и согласовать с пользователем.

## 0. Что проверить до работы

- **Откуда берётся БД**: Testcontainers в зависимостях, `docker-compose*.yml` с сервисом БД, переменные вида `DATABASE_URL`, `TEST_DATABASE_URL` в `.env.test`, `.env.example`, конфиге CI. Docker - `docker info` отвечает без ошибки.
- **Как готовится схема**: Prisma `migrate deploy`, Knex `migrate:latest`, TypeORM `migration:run`, Sequelize, node-pg-migrate, свои SQL-файлы (раздел 6). **Как изолируются тесты**: база на воркер, очистка таблиц, транзакции (раздел 5).
- **Куда на самом деле подключается код** - по коду, а не по `.env.test`: `grep -rn "DATABASE_URL\|dotenv\|DB_HOST\|PGHOST" src test --exclude-dir=node_modules`, какой `.env` грузится при `NODE_ENV=test` (Jest ставит его сам), есть ли синглтон пула или ORM, `dotenv` с `override: true` (раздел 4).

## 1. Отдельный конфиг Jest

Интеграционные тесты медленнее модульных и требуют БД - их держат отдельно: свой конфиг или проект в `projects`, свой шаблон имён, свой скрипт.

```js
// jest.integration.config.js
module.exports = {
  testEnvironment: 'node',
  rootDir: __dirname,
  testMatch: ['<rootDir>/test/integration/**/*.int.test.js'],
  globalSetup: '<rootDir>/test/integration/global-setup.js',
  globalTeardown: '<rootDir>/test/integration/global-teardown.js',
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
  // pg берёт хост и порт из параметров ?host= и ?port= вместо адреса - такие строки не принимать.
  for (const key of ['host', 'hostaddr', 'port']) if (u.searchParams.has(key)) throw new Error(`Параметр ${key}= в строке подключения не допускается`);
  const host = u.hostname || process.env.PGHOST || 'localhost'; // пустой хост pg заменяет на PGHOST
  const db = decodeURIComponent(u.pathname.slice(1));
  if (!LOCAL.has(host)) throw new Error(`Тесты пишут в БД только на локальном хосте, а не на ${host}`);
  if (requireTestName && !/(^|_)test(_|$)/.test(db)) throw new Error(`В имени тестовой БД должна быть отдельная часть test (app_test, test_app): ${db}`);
  return u.toString();
}
// База своего воркера (globalSetup раздела 4 задаёт TEST_DB_BASE)
function workerDbUrl() {
  if (!process.env.TEST_DB_BASE) throw new Error('Нет TEST_DB_BASE: globalSetup интеграционного конфига не запускался - запускать командой интеграционных тестов');
  const u = new URL(process.env.TEST_ADMIN_DATABASE_URL);
  u.pathname = `/${process.env.TEST_DB_BASE}_${process.env.JEST_WORKER_ID}`;
  return assertSafeDbUrl(u.toString());
}
module.exports = { assertSafeDbUrl, workerDbUrl };
```

- Защита отвергает строки с `?host=`, `?hostaddr=`, `?port=`, чужой схемой и пустым хостом при `PGHOST` на чужой сервер; `localhost:5432` без пароля и параметры вроде `?sslmode=disable` принимает.
- Unix-сокет защита не принимает: сокет тоже можно пробросить через `ssh`. Локальная PostgreSQL - подключаться к `127.0.0.1`, защиту не ослаблять.
- **`localhost` ещё не значит «своя база».** `kubectl port-forward`, `ssh -L` и облачные прокси слушают `127.0.0.1`, а ведут на сервер стенда. До первого прогона: `lsof -nP -iTCP:<порт> -sTCP:LISTEN`, где `<порт>` - из строки подключения, без него - `PGPORT`, иначе 5432. Порт должен слушать `postgres` или процесс Docker-среды, а не `kubectl`, `ssh`, `cloud-sql-proxy` и подобные. Colima, Rancher Desktop и Lima пробрасывают порты через `ssh` - для них сверить порт с `docker ps`. Пустой вывод (порт слушает процесс другого пользователя) или сомнение - вопрос пользователю, без `sudo`.
- Testcontainers отдаёт `localhost` или `127.0.0.1` - защита проходит. Docker на удалённой машине - добавлять хост в список только по решению пользователя.
- Административное подключение (база `postgres`, через которое создаются тестовые) проверяется только по хосту: `requireTestName: false`.
- Хелпер очистки таблиц, если он есть (общая база, раздел 5), сам вызывает защиту на своей строке подключения и чистит явный список таблиц, а не всё подряд из `information_schema`.
- Защиту не ослаблять «на время»: она стоит между тестом и чужими данными.

## 4-10. Изолированная БД, миграции и CI

Только в режиме настоящей БД прочитай [оставшиеся разделы 4-10](postgres.md). Фейку хранилища они не требуются.
