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

- Скрипт: `"test:integration": "jest -c jest.integration.config.js"`. Модульный конфиг не должен находить `*.int.test.*`: проверить его `testMatch` и `testPathIgnorePatterns`.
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

## 4. База на воркер из шаблона (по умолчанию для нового окружения)

Jest гоняет файлы параллельно в нескольких процессах; у каждого `JEST_WORKER_ID` (с 1; при `--runInBand` - 1). Своя база на воркер убирает гонки между файлами. Схема строится один раз в шаблоне, копии создаются `CREATE DATABASE ... TEMPLATE` за доли секунды. В репозитории уже есть своя изоляция - работать в ней; переделка - через аудит и с согласия пользователя.

```js
// test/integration/global-setup.js
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { Client } = require('pg');
const { assertSafeDbUrl } = require('./db-safety');

module.exports = async function globalSetup(globalConfig) {
  const admin = assertSafeDbUrl(process.env.TEST_ADMIN_DATABASE_URL, { requireTestName: false });
  // Своё имя для каждой копии репозитория: два клона или worktree не делят базы.
  const base = process.env.TEST_DB_NAME || `app_test_${crypto.createHash('sha1').update(globalConfig.rootDir).digest('hex').slice(0, 8)}`;
  const urlFor = (db) => { const u = new URL(admin); u.pathname = `/${db}`; return assertSafeDbUrl(u.toString()); };
  const template = `${base}_template`;
  const workers = Array.from({ length: globalConfig.maxWorkers }, (_, i) => `${base}_${i + 1}`);
  [template, ...workers].forEach(urlFor); // все имена - через защиту до первого DROP

  const adminClient = new Client({ connectionString: admin });
  await adminClient.connect();
  try {
    // Замок на весь прогон: второй одновременный прогон с тем же base получит отказ до любого DROP.
    const { rows: [{ locked }] } = await adminClient.query('SELECT pg_try_advisory_lock(hashtext($1)) AS locked', [base]);
    if (!locked) throw new Error(`Базы ${base}_* заняты другим прогоном. Дождаться его конца; ничего не удалено`);
    const busy = await adminClient.query('SELECT DISTINCT datname FROM pg_stat_activity WHERE datname = ANY($1)', [[template, ...workers]]);
    if (busy.rows.length) throw new Error(`К базам подключены другие клиенты: ${busy.rows.map((r) => r.datname).join(', ')}. Закрыть их; ничего не удалено`);
    await adminClient.query(`DROP DATABASE IF EXISTS "${template}"`);
    await adminClient.query(`CREATE DATABASE "${template}"`);
    const tpl = new Client({ connectionString: urlFor(template) });
    await tpl.connect();
    const dir = path.join(__dirname, '..', '..', 'migrations');
    for (const file of fs.readdirSync(dir).filter((f) => f.endsWith('.sql')).sort()) {
      await tpl.query(fs.readFileSync(path.join(dir, file), 'utf8'));
    }
    const { rows: [{ n }] } = await tpl.query("SELECT count(*)::int AS n FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')");
    await tpl.end();
    if (n === 0) throw new Error('Миграции не создали ни одной таблицы в шаблоне: проверить, куда на самом деле подключился инструмент миграций');
    for (const db of workers) {
      await adminClient.query(`DROP DATABASE IF EXISTS "${db}"`);
      await adminClient.query(`CREATE DATABASE "${db}" TEMPLATE "${template}"`);
    }
  } catch (error) {
    await adminClient.end(); // соединение закрыто - замок снят
    throw error;
  }
  globalThis.__TEST_DB_LOCK__ = adminClient; // замок держится до globalTeardown
  process.env.TEST_DB_BASE = base;
};
```

```js
// test/integration/global-teardown.js
module.exports = async function globalTeardown() {
  await globalThis.__TEST_DB_LOCK__?.end(); // снять замок прогона
};
```

- Переменные `process.env`, заданные в `globalSetup`, видны в воркерах. Объекты и соединения - нет: `globalSetup` работает в отдельном контексте, общие с `globalTeardown` только глобалы (`globalThis`).
- Строку воркера даёт `workerDbUrl()` из `db-safety.js` (раздел 3): она собирается через `URL`, поэтому параметры админской строки (`?sslmode=disable`) не ломают имя базы.
- **Два прогона одного набора одновременно не запускать.** Замок `pg_try_advisory_lock` держится весь прогон: второй прогон, запущенный хоть одновременно, хоть позже, останавливается с «заняты другим прогоном» до любого `DROP`. Проверка `pg_stat_activity` дополнительно ловит чужих клиентов в базах (открытый DBeaver, старый прогон без замка). `DROP DATABASE ... WITH (FORCE)` здесь не использовать: он обрывает соединения живого прогона. Соединения упавшего прогона PostgreSQL закрывает сам, замок снимается вместе с ними.
- Шаблон не должен иметь открытых соединений в момент `CREATE DATABASE ... TEMPLATE` - поэтому клиент шаблона закрывается до копирования.
- Миграции - продовым способом (раздел 6); проверка «в шаблоне есть таблицы» (в любой схеме, кроме системных) ловит миграции, ушедшие не в ту базу. Справочные данные (статусы, роли) - сидом в шаблон один раз.
- Testcontainers (раздел 7): замок снимать до `container.stop()`.
- `globalTeardown` может ещё удалять базы воркеров или оставлять их до следующего прогона для разбора - как решит команда.

**Код приложения должен подключаться к базе воркера.** Фабрика с пулом параметром - как в `backend.md`. Приложение берёт БД из `process.env` (синглтон пула, Prisma, TypeORM в NestJS, `dotenv`) - переменные задать до импорта приложения:

```js
// test/integration/env.js - в конфиге: setupFiles: ['<rootDir>/test/integration/env.js']
// Здесь нельзя импортировать приложение и хелперы, которые его импортируют: env.js должен отработать раньше.
const { workerDbUrl } = require('./db-safety');
process.env.DATABASE_URL = workerDbUrl();
// и другие переменные БД, которые читает код (DB_HOST, DB_NAME, PGDATABASE)
```

- Так синглтон пула, созданный из `process.env.DATABASE_URL` при импорте, подключается к базе своего воркера во всех воркерах.
- Какие переменные и какой `.env` читает код при `NODE_ENV=test` (Jest ставит его сам) - по коду: `grep -rn "DATABASE_URL\|dotenv\|DB_HOST\|PGHOST" src test --exclude-dir=node_modules`.
- `dotenv` по умолчанию не перезаписывает уже заданные переменные. `dotenv.config({ override: true })` в коде приложения перекроет `env.js` значением из `.env` - стоп и вопрос пользователю.

## 5. Изоляция данных между тестами

| Способ | Когда | Цена |
|---|---|---|
| Каждый тест создаёт свои данные с уникальными значениями, проверяет только свои id (по умолчанию) | всегда, вместе с базой на воркер | нельзя проверять «в таблице ровно N строк» и «таблица пуста» - только свои записи |
| `TRUNCATE ... RESTART IDENTITY CASCADE` перед каждым файлом или тестом | одна общая тестовая база (нет права `CREATEDB`) и только `--runInBand` | медленнее; при параллельном запуске один файл очищает данные другого посреди теста |
| Транзакция на тест с откатом | репозиторий уже так делает | не работает, если код открывает свои транзакции или берёт второе соединение из пула: тест видит не то, что увидит прод |

- Уникальные значения - в фабрике данных: `user-${process.pid}-${Date.now()}-${n}@example.com`. Фиксированный email в двух файлах - гонка на `UNIQUE`.
- Справочные данные (метаданные) - один раз в шаблоне; данные, от которых зависит проверка, - в самом тесте.
- Существующая изоляция в репозитории (общая база с очисткой и `--runInBand`) - не ошибка сама по себе: оставить, пока аудит не покажет проблему; переделка - с согласия пользователя.

## 6. Схема и миграции

Схему шаблона строит тот же инструмент, что в проде. Инструменты по-разному узнают, куда подключаться, - передать URL шаблона так, как его читает именно этот инструмент:

| Инструмент | Команда (проверить в `scripts`) | Откуда берёт подключение |
|---|---|---|
| Prisma | `npx --no -- prisma migrate deploy` | Prisma 7+: `datasource.url` в `prisma.config.ts` (обычно `env('DATABASE_URL')`, `.env` грузит сам конфиг через `dotenv`); до 7 - `url` в `schema.prisma` |
| node-pg-migrate | `npx --no -- node-pg-migrate up` | `DATABASE_URL` или `--database-url-var` |
| Sequelize CLI | `npx --no -- sequelize-cli db:migrate --url <url шаблона>` | без `--url` - секция `config/config.json` по `NODE_ENV`, а не `DATABASE_URL` |
| Knex | `npx --no -- knex migrate:latest` | `knexfile` по `NODE_ENV` или `--env` |
| TypeORM | `npx --no -- typeorm migration:run -d <data-source>` | файл data source из `-d` |
| свои SQL-файлы | по порядку имён, как в примере раздела 4 | строка, которую передаёт `globalSetup` |

- Из `globalSetup` - `child_process.execFileSync(<бинарник>, [...аргументы], { env: { ...process.env, <переменная>: <url шаблона> } })`.
- Knex, TypeORM, Sequelize без `--url`, Prisma 7+: сначала прочитать `knexfile`, data source, `config/config.json` или `prisma.config.ts` - подключение берётся оттуда, а не из переменной, которую задаёшь. Конфиг не читает переменную окружения или грузит `.env` с `override: true` - стоп и вопрос пользователю; правка конфига - только с его согласия.
- Строку, куда реально подключится инструмент, - через `assertSafeDbUrl` до запуска. После - проверка «в шаблоне есть таблицы» (пример в разделе 4).
- `synchronize: true`, `sequelize.sync()`, `prisma db push` вместо миграций - тест проверяет не ту схему, что в проде.

## 7. Testcontainers (по документации, на практике не проверено)

Источник - node.testcontainers.org, модуль PostgreSQL и раздел про среды выполнения.

```js
// test/integration/global-setup.js - вместо TEST_ADMIN_DATABASE_URL из окружения
const { PostgreSqlContainer } = require('@testcontainers/postgresql');

module.exports = async function globalSetup(globalConfig) {
  const container = await new PostgreSqlContainer('postgres:<мажорная версия прода>').start();
  globalThis.__PG_CONTAINER__ = container; // для globalTeardown
  process.env.TEST_ADMIN_DATABASE_URL = container.getConnectionUri();
  // дальше - шаблон и базы воркеров, как в разделе 4
};
```

```js
// test/integration/global-teardown.js
module.exports = async () => {
  await globalThis.__TEST_DB_LOCK__?.end(); // сначала снять замок прогона (раздел 4)
  await globalThis.__PG_CONTAINER__?.stop();
};
```

- Методы контейнера: `getConnectionUri()`, `getHost()`, `getPort()`, `getDatabase()`, `getUsername()`, `getPassword()`; настройки - `.withDatabase()`, `.withUsername()`.
- `snapshot()` и `restoreSnapshot()` не работают, если база контейнера - `postgres`; перед ними закрыть соединения.
- macOS без Docker Desktop: Colima - `DOCKER_HOST=unix://${HOME}/.colima/default/docker.sock` и `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock`; Podman - сокет из `podman machine inspect`, `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock`, для rootless `TESTCONTAINERS_RYUK_DISABLED=true`.
- Образ скачивается из реестра при первом запуске - нужен доступ и разрешение информационной безопасности; в корпоративной сети может понадобиться внутреннее зеркало (адрес - в правилах команды или у разработчиков).
- Первый запуск после установки - отдельно и с проверкой: контейнер поднялся, защита (раздел 3) прошла, базы воркеров создались.

## 8. Таймауты и время

- Таймауты внешних вызовов приложения - через конфиг фабрики приложения: в тесте 50-100 мс и ответ MSW с `delay(300)` вместо реальных 3 секунд. Тест, который ждёт реальный прод-таймаут, медленный и всё равно плавает.
- Даты в ответах - `expect.any(String)` или проверка формата; логика «сегодня, через 30 дней» - через конфиг часов приложения или `jest.setSystemTime` на время одного теста. Фейковые таймеры глобально в интеграционном конфиге не включать: простой запрос `pg` под ними проходит, но таймауты, ретраи и `AbortSignal.timeout` приложения начинают зависеть от ручной прокрутки времени.

## 9. Открытые соединения

Jest не завершается - что-то не закрыто. В `afterAll`: `server.close()` приложения, `pool.end()` пула, `server.close()` MSW, клиенты Redis и брокеров. `--detectOpenHandles` показывает, что держит процесс. `--forceExit` прячет утечку, которая в проде станет исчерпанием соединений.

## 10. CI

- Та же команда, что локально, тот же способ получения БД: Testcontainers (в CI нужен Docker) или сервисный контейнер PostgreSQL в описании пайплайна с `TEST_ADMIN_DATABASE_URL`.
- Число воркеров в CI - как в скрипте репозитория; `--runInBand` только если без него база общая.
- Файлы отчётов (junit, покрытие) - во временную папку при своих прогонах, чтобы не затереть отчёты пользователя.
