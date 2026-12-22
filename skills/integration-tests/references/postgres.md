# Настройка отдельной тестовой PostgreSQL

Продолжение [подготовки окружения](setup.md), разделы 4-10. Только после проверки защиты из раздела 3, при согласованной необходимости настоящей БД.

## 4. База на воркер из шаблона (по умолчанию для нового окружения)

Jest гоняет файлы параллельно в нескольких процессах; у каждого `JEST_WORKER_ID` (с 1; при `--runInBand` - 1). Своя база на воркер убирает гонки между файлами. Схема строится один раз в шаблоне, копии создаются `CREATE DATABASE ... TEMPLATE` за доли секунды. В репозитории уже есть своя изоляция - работать в ней; переделка - через аудит и с согласия пользователя.

Используй этот пример только с разрешением на создание и очистку баз в выделенной локальной PostgreSQL. `TEST_DB_NAME` при необходимости задаёт префикс длиной до 16 символов. У каждого запуска свой случайный суффикс. Подготовка сначала создаёт новую базу без удаления прежней. При совпадении имён создание завершится ошибкой. Для очистки хранятся только имена и OID баз, которые создал этот запуск.

```js
// test/integration/prepare-db.js
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { Client } = require('pg');
const { assertSafeDbUrl } = require('./db-safety');

module.exports = async function prepareDb({ rootDir, maxWorkers }, startContainer) {
  if (globalThis.__TEST_DB_CLEANUP__ || process.env.TEST_DB_BASE !== undefined) {
    throw new Error('Проверь, что предыдущий запуск завершён и TEST_DB_BASE не задан вручную');
  }
  const prefix = process.env.TEST_DB_NAME || 'app';
  if (!/^[a-z][a-z0-9_]{0,15}$/.test(prefix)) throw new Error('Недопустимый TEST_DB_NAME');
  if (!Number.isSafeInteger(maxWorkers) || maxWorkers < 1) throw new Error('Проверь maxWorkers');
  const base = `${prefix}_test_${crypto.randomBytes(12).toString('hex')}`;
  const template = `${base}_template`;
  const workers = Array.from({ length: maxWorkers }, (_, i) => `${base}_${i + 1}`);
  const previous = process.env.TEST_ADMIN_DATABASE_URL;
  const created = [];
  let admin, container;

  async function oidOf(name) {
    const { rows } = await admin.query('SELECT oid FROM pg_database WHERE datname = $1', [name]);
    if (rows.length !== 1 || !rows[0].oid) throw new Error(`Не подтверждена база ${name}`);
    return rows[0].oid;
  }

  async function create(name, fromTemplate = false) {
    const clause = fromTemplate ? ` TEMPLATE "${template}"` : '';
    await admin.query(`CREATE DATABASE "${name}"${clause}`);
    created.push({ name, oid: await oidOf(name) });
  }

  async function cleanup(cause) {
    const errors = cause ? [cause] : [];
    delete process.env.TEST_DB_BASE;
    for (const { name, oid } of created.reverse()) {
      try {
        if (await oidOf(name) !== oid) throw new Error(`База ${name} изменилась, удаление отменено`);
        await admin.query(`DROP DATABASE "${name}"`);
      } catch (error) { errors.push(error); }
    }
    try { await admin?.end(); } catch (error) { errors.push(error); }
    try { await container?.stop(); } catch (error) { errors.push(error); }
    if (previous === undefined) delete process.env.TEST_ADMIN_DATABASE_URL;
    else process.env.TEST_ADMIN_DATABASE_URL = previous;
    if (errors.length === 1) throw errors[0];
    if (errors.length) throw new AggregateError(errors, 'Проверь подготовку и очистку тестовых БД');
  }

  try {
    if (startContainer) {
      container = await startContainer();
      process.env.TEST_ADMIN_DATABASE_URL = container.getConnectionUri();
    }
    const url = assertSafeDbUrl(process.env.TEST_ADMIN_DATABASE_URL, { requireTestName: false });
    const urlFor = (name) => {
      const u = new URL(url);
      u.pathname = `/${name}`;
      return assertSafeDbUrl(u.toString());
    };
    [template, ...workers].forEach(urlFor);
    admin = new Client({ connectionString: url });
    await admin.connect();
    const { rows } = await admin.query('SELECT pg_try_advisory_lock(hashtext($1)) AS locked', [rootDir]);
    if (!rows[0].locked) throw new Error('В этой папке уже идёт прогон');
    await create(template);
    const tpl = new Client({ connectionString: urlFor(template) });
    try {
      await tpl.connect();
      const dir = path.join(__dirname, '..', '..', 'migrations');
      for (const file of fs.readdirSync(dir).filter((f) => f.endsWith('.sql')).sort()) {
        await tpl.query(fs.readFileSync(path.join(dir, file), 'utf8'));
      }
      const { rows: [{ n }] } = await tpl.query("SELECT count(*)::int AS n FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')");
      if (n === 0) throw new Error('Миграции не создали таблицы в шаблоне');
    } finally {
      await tpl.end();
    }
    for (const db of workers) await create(db, true);
    process.env.TEST_DB_BASE = base;
    globalThis.__TEST_DB_CLEANUP__ = cleanup;
  } catch (error) {
    await cleanup(error);
  }
};
```

```js
// test/integration/global-setup.js
const prepareDb = require('./prepare-db');
module.exports = (config) => prepareDb(config);
```

```js
// test/integration/global-teardown.js
module.exports = async function globalTeardown() {
  const cleanup = globalThis.__TEST_DB_CLEANUP__;
  delete globalThis.__TEST_DB_CLEANUP__;
  await cleanup?.();
};
```

- Воркеры получают переменные окружения из globalSetup. Функция очистки доступна только в globalTeardown. При ошибке подготовки очистку выполняет сам prepareDb. При успехе globalTeardown забирает функцию один раз. До завершения тестов закрой клиентские пулы.
- Не запускай параллельно два прогона одного набора. Замок на путь модуля держится на административном соединении до его закрытия. Для разных запусков используй независимые имена даже при одинаковом префиксе.
- При отказе CREATE не удаляй базу с тем же именем. При смене OID, отсутствии подтверждения или подключённых клиентах разбери причину. Не применяй FORCE и не удаляй базы по маске. Проверка OID и DROP выполняются раздельно. Пример требует выделенной среды без посторонних изменений. После аварийного завершения процесса или потери соединения могут остаться базы. Перед отдельной очисткой подтверди их происхождение.
- В примере используются SQL-файлы. Если в проекте другой инструмент миграций, примени раздел 6. Перед копированием шаблона заверши все подключения к нему.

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

Для отдельного контейнера замени только global-setup.js из раздела 4. Подставь согласованную версию образа. Функция prepareDb из того же раздела отвечает за соединения и остановку контейнера при сбое после старта. Оставь общий global-teardown.js без дополнительного вызова stop().

```js
// test/integration/global-setup.js
const { PostgreSqlContainer } = require('@testcontainers/postgresql');
const prepareDb = require('./prepare-db');

module.exports = (config) => prepareDb(config,
  () => new PostgreSqlContainer('postgres:<мажорная версия прода>').start());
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
