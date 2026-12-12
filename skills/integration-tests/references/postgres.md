# Настройка отдельной тестовой PostgreSQL

Продолжение [подготовки окружения](setup.md), разделы 4-10. Только после проверки защиты из раздела 3, при согласованной необходимости настоящей БД.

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
