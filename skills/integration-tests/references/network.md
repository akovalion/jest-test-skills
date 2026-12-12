# Сеть, MSW и nock в интеграционных тестах

Проверено на Jest 30, Node 26, MSW 2.12 и 3.0, nock 15, supertest 7, React 19 с `jest-fixed-jsdom`. Тестовая БД и конфиг Jest - `setup.md`. В репозитории уже есть свои хендлеры и настройки сети - работать в них, этот справочник - для пробелов и настройки с нуля.

## 1. Сеть наружу закрыта

Незамоканный внешний запрос не должен ни уходить в сеть, ни молча превращаться в «ожидаемый» сбой. Три ловушки, все проверены:
- MSW перехватывает и запросы теста к своему приложению на `127.0.0.1` (fetch и supertest). Исключение делается только для порта своего приложения: широкое «весь `localhost`» пропустит запрос в сервис разработки на соседнем порту (MinIO, Keycloak).
- **В MSW 3 `defaults.error()` внутри своей стратегии только печатает сообщение, а запрос уходит в сеть.** Обрывает его только `throw`: приложение получает ответ 500. В MSW 2 `print.error()` обрывает сам (сетевая ошибка).
- Оборванный запрос приложение видит как ошибку и часто отвечает тем же 502, что и на ожидаемый сбой: тест «сервис ответил 500» с опечаткой в адресе хендлера проходит зелёным. Поэтому незамоканный запрос записывается и валит тест в `afterEach`.

MSW 3 (`msw/node`, `msw/http`, `HttpNetworkFrame` - из `msw/experimental`):

```js
const LOCAL = ['127.0.0.1', 'localhost', '[::1]'];
const appPorts = new Set(); // порты своего приложения: хелпер добавляет после start() - allowAppPort(port)
const server = setupServer(...handlers);
const unhandled = [];
beforeAll(() => server.listen({
  onUnhandledFrame({ frame }) {
    const request = frame instanceof HttpNetworkFrame ? frame.data.request : null; // instanceof сужает тип в TypeScript
    const url = request ? new URL(request.url) : null;
    if (url && LOCAL.includes(url.hostname) && appPorts.has(url.port)) return; // запрос теста к своему приложению
    const what = request && url ? `${request.method} ${url}` : frame.protocol;
    unhandled.push(what);
    // defaults.error() в MSW 3 только печатает и пропускает запрос в сеть - обрывает только throw
    throw new Error(`Незамоканный внешний запрос: ${what}`);
  },
}));
afterEach(() => {
  server.resetHandlers();
  const list = unhandled.splice(0);
  if (list.length) throw new Error(`Незамоканные внешние запросы: ${list.join(', ')}`);
});
afterAll(() => server.close());
const allowAppPort = (port) => appPorts.add(String(port));
```

MSW 2 (`http` и `HttpResponse` - из `msw`):

```js
const { setupServer } = require('msw/node');
const { http, HttpResponse } = require('msw');
const LOCAL = ['127.0.0.1', 'localhost', '[::1]'];
const appPorts = new Set();
const server = setupServer(...handlers);
const unhandled = [];
beforeAll(() => server.listen({
  onUnhandledRequest(request, print) {
    const url = new URL(request.url);
    if (LOCAL.includes(url.hostname) && appPorts.has(url.port)) return;
    unhandled.push(`${request.method} ${request.url}`);
    print.error(); // в MSW 2 обрывает запрос сам
  },
}));
// afterEach, afterAll и allowAppPort - как для MSW 3
```

- Порт своего приложения: хелпер после `start()` вызывает `allowAppPort(new URL(server.url).port)`. supertest сам выбирает порт - поэтому сервер поднимать самим и дождаться, пока он слушает (`backend.md`, раздел 2: сразу после `listen` `server.address()` ещё `null`), разрешать его порт и передавать supertest `request(server)`, а не `request(app)`.
- **Опция чужой мажорной версии молча игнорируется**: `onUnhandledFrame` в MSW 2 и `onUnhandledRequest` в MSW 3 не действуют, и незамоканный запрос уходит в реальную сеть. Версия - из `node_modules/msw/package.json` (`"version"`), а не из памяти.
- Событие `request:unhandled` для этой задачи не годится: в MSW 2.12 при стратегии с `print.error()` оно не срабатывает; запись внутри стратегии работает в обеих версиях.
- Адреса внешних сервисов в тестовом конфиге - на зарезервированных доменах (`.example`, `.invalid`, `.test`): ускользнувший запрос не дойдёт до настоящего сервиса.
- Фоновые внешние вызовы, которые приложение делает после ответа клиенту (уведомление, аналитика, вебхук), тест ждёт явно - промисом из хендлера (`backend.md`, раздел 6). Иначе запрос запишется в соседний тест или, в последнем тесте файла, уйдёт в сеть после `server.close()`.

Контрольная проверка после настройки - временный тест в наборе: локальный «внешний» сервер на чужом порту считает дошедшие запросы.

```js
const http = require('node:http');
let hits = 0, listener, port;
beforeAll(async () => {
  listener = http.createServer((q, r) => { hits += 1; r.end('ok'); });
  await new Promise((r) => listener.listen(0, '127.0.0.1', r));
  port = listener.address().port;
});
afterAll(() => new Promise((r) => listener.close(r)));
test('запрос на чужой локальный порт не уходит', async () => {
  await fetch(`http://127.0.0.1:${port}/`).catch(() => {});
  expect(hits).toBe(0);
});
```

С MSW должен упасть только `afterEach` с «Незамоканные внешние запросы». С nock запрос на локальный адрес получает `NetConnectNotAllowedError`, в список незамоканных не попадает, и `afterEach` не падает - тест зелёный, `hits` равен 0. Упал `expect(hits)` - запрос ушёл в сеть: стратегия не обрывает или исключение для локальных адресов слишком широкое. Адрес вида `unmocked.invalid` для проверки не годится: он не резолвится, и утечку не отличить от обрыва. После проверки тест удалить.

nock (14+ передаёт в событие `Request` с `url`, старые версии - объект опций):

```js
const LOCAL = ['127.0.0.1', 'localhost', '[::1]', '::1'];
const appHosts = new Set(); // `127.0.0.1:<порт приложения>` - добавляет хелпер после start()
const unhandled = [];
nock.emitter.on('no match', (req) => {
  const host = req.url ? new URL(req.url).hostname : req.hostname || req.host;
  if (!LOCAL.includes(host)) unhandled.push(`${req.method} ${req.url || host}`);
});
beforeAll(() => { nock.disableNetConnect(); nock.enableNetConnect((host) => appHosts.has(host)); });
afterEach(() => {
  nock.cleanAll();
  const list = unhandled.splice(0);
  if (list.length) throw new Error(`Незамоканные внешние запросы: ${list.join(', ')}`);
});
afterAll(() => nock.enableNetConnect());
```

- Функция в `enableNetConnect` получает `host:порт` (nock 15): запрос к чужому локальному порту получает `NetConnectNotAllowedError` и до сервера не доходит.
- `afterAll(() => nock.enableNetConnect())` снова открывает сеть: фоновый запрос после последнего теста уйдёт наружу - поэтому фоновые вызовы ждать в тесте и держать внешние адреса на зарезервированных доменах.
- Ни MSW, ни nock в репозитории нет, а ставить нельзя - локальный стаб внешнего сервиса на `http.createServer` с портом `0`, адрес - параметром фабрики приложения; ответы и задержки задаются в тесте.
- MSW и nock перехватывают только HTTP. SMTP, Redis, Kafka, AMQP, gRPC - фейк клиента на границе или заведомо недоступный адрес через конфиг теста.

## 2. MSW и nock в Jest: ESM

Свежие версии этих пакетов - только ESM, а Jest по умолчанию грузит CommonJS. Jest 30, Node 26:

| Пакет | Без настроек | С `NODE_OPTIONS=--experimental-vm-modules` (Node 24.9+) | Через `transformIgnorePatterns` |
|---|---|---|---|
| MSW 3.0 | «Must use import to load ES Module» | работает | не работает: `@mswjs/interceptors` использует `import.meta` |
| MSW 2.12 | то же (зависимость `until-async`) | работает | работает: пропустить через transform только `until-async` |
| nock 15 | то же | работает; в CommonJS - `require('nock').default`, в TS с `esModuleInterop` - `import nock from 'nock'` | не работает (`@mswjs/interceptors`) |

- Флаг дописывать к существующему: `NODE_OPTIONS="$NODE_OPTIONS --experimental-vm-modules"`. Jest печатает предупреждение «VM Modules is an experimental feature» - это ожидаемо.
- Node 22 и до 24.9: флаг не включает `require` ESM-пакетов из CommonJS-тестов (по устройству загрузчика Jest, на этих версиях Node не проверялось). Варианты: оставить версию, которая уже стоит в репозитории; MSW 2 с transform; весь набор в нативном ESM Jest - решение команды.
- Проверка типов: MSW 3 (только ESM) типизируется при `moduleResolution: bundler`; при `node` TypeScript не находит даже `msw/node` и `msw/http` (TS2307), при `node16` с CommonJS - ошибка импорта ESM (TS1479); TypeScript 5.9. ts-jest на tsconfig с `module: esnext` и `moduleResolution: bundler` грузит MSW 3 и проверяет типы; tsconfig для тестов с `moduleResolution: node` падает на TS2307 ещё в ts-jest (Jest 30.5.2, ts-jest 29.4.15, TypeScript 5.9.3, MSW 3.0.8). В стратегии `onUnhandledFrame` тип сужает только `frame instanceof HttpNetworkFrame`: проверка `frame.protocol === 'http'` оставляет `frame.data` типа `unknown` (TS18046). Репозиторий уже на MSW 3 - у него это как-то настроено; ошибки, которые были до тебя, - в «было красным до начала работы».
- Версии MSW и nock не поднимать ради удобства: смена мажорной версии меняет API (в MSW 3 `onUnhandledRequest` стал `onUnhandledFrame`, появились отдельные точки входа `msw/http` и `msw/utils/delay`; корневой `msw` по-прежнему экспортирует `http`, `HttpResponse`, `delay`).
- Transform для одного пакета (ts-jest с `allowJs` или babel-jest проекта): `transformIgnorePatterns: ['/node_modules/(?!(until-async)/)']`. Ошибка «Must use import to load ES Module: .../node_modules/<пакет>/...» называет следующий пакет для списка. С babel-jest исключение работает только при `babel.config.js` в корне: `.babelrc` на файлы в `node_modules` не действует (по документации Babel).

## 3. Окружение фронтенда

- `testEnvironment: 'jest-fixed-jsdom'` - jsdom, в котором остались `fetch`, `Request`, `Response`, `TextEncoder` и другие глобалы Node. С обычным `jsdom` MSW падает на «Request is not defined». Пакет сам выставляет `customExportConditions: ['']`, чтобы `msw/node` не резолвился как браузерный.
- `testEnvironmentOptions.url` (например `http://localhost/`) - база для относительных адресов `fetch('/api/...')` в коде экрана.
- Хендлеры MSW - те же правила, что для бэкенда. Стратегия - с записью незамоканных запросов и проверкой в `afterEach`, как в разделе 1: экран, получивший сетевую ошибку вместо ответа, покажет то же сообщение об ошибке, что и при ответе 500, и тест ошибки пройдёт зелёным. Исключение для `127.0.0.1` экрану не нужно.
