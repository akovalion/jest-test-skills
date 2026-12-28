# Интеграционные тесты API (Node.js)

Примеры для Express 5, `pg`, MSW 3 и Jest 30. Фреймворк (Express, Fastify, NestJS) и доступ к данным - как в репозитории, приёмы те же. Разделы 1-10 написаны для режима «настоящая БД»; режим «подменённая» - раздел 11: запросы и проверки те же, меняется слой данных. Оформление файлов и имён - `standard.md` скилла unit-tests.

## 1. Приложение в процессе теста

Тест поднимает настоящее приложение в своём процессе: так в него можно передать тестовый конфиг, а Jest видит код для покрытия.

```js
// в коде приложения: фабрика без listen и запуск на свободном порту
function createApp({ pool, taxUrl, secret, taxTimeoutMs = 2000 }) { /* express(), маршруты, обработчик ошибок */ }
function start(app) {
  return new Promise((resolve) => {
    const server = app.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({ url: `http://127.0.0.1:${port}`, close: () => new Promise((r) => server.close(r)) });
    });
  });
}
```

```js
// хелпер тестов
async function startApp() {
  const pool = new Pool({ connectionString: workerDbUrl() });
  const server = await start(createApp({ pool, taxUrl: 'https://tax.example', secret: 'test-secret', taxTimeoutMs: 100 }));
  allowAppPort(new URL(server.url).port); // MSW пропускает запросы теста только к этому порту (`network.md`, раздел 1)
  return { pool, url: server.url, stop: async () => { await server.close(); await pool.end(); } };
}
```

- `workerDbUrl()` - из `db-safety.js` (`setup.md`, раздел 3), адреса внешних сервисов - на зарезервированных доменах (`.example`, `.invalid`, `.test`).

- Порт `0` - свободный порт от ОС: файлы в разных воркерах не сталкиваются. Фиксированный порт - гонка при параллельном запуске.
- Приложение слушает порт при импорте или берёт пул из глобального синглтона - тестировать как есть нельзя без побочных эффектов. Предложить пользователю минимальную правку (экспорт фабрики, пул параметром); молча не переписывать.
- NestJS: `Test.createTestingModule({ imports: [AppModule] })`, переопределение только провайдеров внешних клиентов, затем `await app.listen(0, '127.0.0.1')`, `allowAppPort` с портом `app.getHttpServer().address().port` и `request(app.getHttpServer())`. Fastify: `app.inject()` без сети или `app.listen({ port: 0 })`.

## 2. HTTP-клиент

- Нет supertest в репозитории - встроенный `fetch` (Node 18+): без новой зависимости, и тест ходит в приложение так же, как настоящий клиент.
- supertest уже есть - пользоваться им как клиентом, а проверять обычным `expect` по статусу и телу вместе, не цепочкой `.expect(200)`: так в сообщении падения видны оба. Сервер поднимать самим и дождаться, пока он начнёт слушать: сразу после `listen` `server.address()` ещё `null`. `const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); })`, затем `allowAppPort(server.address().port)` и `request(server)`. С `request(app)` supertest сам выбирает порт, и сеть с исключением только для своего порта его не пропустит.

Хелпер запроса, на который опираются примеры ниже:

```js
const post = (user, body, headers = {}) =>
  fetch(`${app.url}/orders`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${user.token}`, ...headers },
    body: JSON.stringify(body),
  });
```

## 3. Авторизация как в проде

- Токен тестового пользователя - тем же кодом подписи, что в приложении, с тестовым секретом из конфига теста. Внешний SSO - перехват его HTTP-вызова (MSW, nock) или фейк провайдера на границе.
- Middleware авторизации не мокать, флаги вида `IS_TESTING` и `SKIP_AUTH` в коде не заводить: такой флаг однажды окажется включён в проде.
- Строки доступа в матрице: без токена (401), испорченный токен (401), чужой ресурс (403 или 404 - по контракту), другая организация, роль без права.

```js
it('отвечает 404 на чужой заказ', async () => {
  const owner = await createUser(app.pool);
  const other = await createUser(app.pool);
  const created = await post(owner, { amount: 100 });
  const body = await created.json();
  expect({ status: created.status, body }).toEqual({ status: 201, body: { id: expect.any(Number), total: 100, tax: 20 } });
  const { id } = body;
  expect(Number.isSafeInteger(id)).toBe(true);
  expect(id).toBeGreaterThan(0);
  const own = await fetch(`${app.url}/orders/${id}`, { headers: { authorization: `Bearer ${owner.token}` } });
  expect({ status: own.status, body: await own.json() }).toEqual({ status: 200, body: { id, total: 100, tax: 20 } });

  const res = await fetch(`${app.url}/orders/${id}`, { headers: { authorization: `Bearer ${other.token}` } });

  expect({ status: res.status, body: await res.json() }).toEqual({ status: 404, body: { error: 'not_found' } });
});
```

В примере договор задаёт положительный целочисленный ID и налог 20%. Сначала докажи существование заказа и чтение владельцем. Затем проверь, что при временном снятии проверки владельца именно проверка чужого доступа падает.

## 4. Данные теста

- Каждый тест создаёт свои записи в начале, через фабрику с уникальными значениями; поля, от которых зависит проверка, задаются в самом тесте.
- Проверяется только своё: `WHERE user_id = $1` своего пользователя, свой id. «В таблице 3 строки» и «таблица пуста» ломаются от соседнего теста.
- Фабрика пишет в БД напрямую (быстро) или через API (если важна вся цепочка создания). Справочники (статусы, роли) - в шаблоне базы, а не в каждом тесте.

```js
let seq = 0;
async function createUser(pool) {
  seq += 1;
  const email = `user-${process.pid}-${Date.now()}-${seq}@example.com`;
  const { rows: [user] } = await pool.query('INSERT INTO users(email) VALUES ($1) RETURNING id', [email]);
  return { id: user.id, token: sign(user.id, SECRET) };
}
```

## 5. Пять исходов

Проверять те исходы, что есть в контракте сценария:

1. **Ответ** - статус, тело, значимые заголовки (`Location`, `Content-Type`), целиком через `toEqual`.
2. **Новое состояние** - сначала через публичное API (GET после POST), затем напрямую в БД то, чего API не показывает (события, аудит, связанные таблицы).
3. **Вызовы наружу** - через реакцию приложения на ответ внешнего сервиса (раздел 6).
4. **Сообщения в очередь** - раздел 9.
5. **Наблюдаемость** - ответ 500 не раскрывает стек и SQL; ошибка залогирована, если это требование (логгер приложения - параметром фабрики, в тесте - заглушка с проверкой записи).

```js
it('сохраняет заказ со скидкой и налогом на сумме порога', async () => {
  const user = await createUser(app.pool);

  const res = await post(user, { amount: 1000 });

  const body = await res.json();
  expect({ status: res.status, body }).toEqual({ status: 201, body: { id: expect.any(Number), total: 900, tax: 180 } });
  const read = await fetch(`${app.url}/orders/${body.id}`, { headers: { authorization: `Bearer ${user.token}` } });
  expect({ status: read.status, body: await read.json() }).toEqual({ status: 200, body: { id: body.id, total: 900, tax: 180 } });
  const events = await app.pool.query('SELECT type FROM order_events WHERE order_id = $1', [body.id]);
  expect(events.rows).toEqual([{ type: 'created' }]);
});
```

Отказ проверяет и ответ, и отсутствие следов:

```js
it.each([
  { scenario: 'сумма равна 0', amount: 0 },
  { scenario: 'сумма отрицательная', amount: -1 },
  { scenario: 'сумма не число', amount: 'abc' },
])('отвечает 400 и ничего не сохраняет, если $scenario', async ({ amount }) => {
  const user = await createUser(app.pool);

  const res = await post(user, { amount });

  expect({ status: res.status, body: await res.json() }).toEqual({ status: 400, body: { error: 'invalid_amount' } });
  expect((await app.pool.query('SELECT id FROM orders WHERE user_id = $1', [user.id])).rows).toEqual([]);
});
```

Валидацию здесь - по одному представителю класса: все границы поля - в модульных тестах валидатора.

## 6. Внешние сервисы

- Хендлеры счастливого пути - в общем файле окружения; ошибки - `server.use(...)` в самом тесте, `afterEach(() => server.resetHandlers())` снимает их. Сеть наружу закрыта, а незамоканный запрос валит тест в `afterEach` (`network.md`, раздел 1): иначе тест сбоя с опечаткой в адресе хендлера проходит зелёным на том же 502.
- Ответы хендлеров - по контракту провайдера: его OpenAPI, SDK-типы или ответ, записанный из его песочницы. Выдуманный ответ делает тест зелёным там, где настоящий сервис ответит иначе. Свой API описан OpenAPI-схемой и в репозитории есть валидатор - ответы приложения в тестах проверять и по схеме.
- Проверять реакцию приложения на ответ сервиса, а не сам факт запроса: факт запроса - деталь реализации. Содержимое исходящего запроса - часть контракта (сумма платежа, получатель письма) - проверить внутри хендлера и ответить ошибкой, если оно неверное: тест увидит падение через ответ приложения.
- Односторонний вызов без видимого результата (уведомление, аналитика, вебхук) приложение часто шлёт фоном после ответа клиенту. Тест ждёт его явно: хендлер этого адреса резолвит промис, тест делает на нём `await` и проверяет содержимое. Иначе запрос запишется в соседний тест или, в последнем тесте файла, уйдёт в сеть после `server.close()`.

```js
let notified;
const sent = new Promise((resolve) => { notified = resolve; });
server.use(http.post(`${NOTIFY_URL}/events`, async ({ request }) => { notified(await request.json()); return new HttpResponse(null, { status: 204 }); }));
const res = await post(user, { amount: 1000 });
expect(res.status).toBe(201);
expect(await sent).toEqual({ type: 'order_created', orderId: (await res.json()).id });
```
- Строки матрицы: 5xx, 4xx, таймаут, пустое тело, тело не той схемы, 429 с `Retry-After`, обрыв соединения (`HttpResponse.error()`).

```js
it('отвечает 502 и не сохраняет заказ, если сервис налогов вернул 500', async () => {
  // тело как у успешного ответа: с пустым телом и код, который не смотрит на статус, упадёт на разборе JSON и даст тот же 502
  server.use(http.get(`${TAX_URL}/rate`, () => HttpResponse.json({ rate: 20 }, { status: 500 })));
  const user = await createUser(app.pool);

  const res = await post(user, { amount: 1000 });

  expect({ status: res.status, body: await res.json() }).toEqual({ status: 502, body: { error: 'tax_unavailable' } });
  expect((await app.pool.query('SELECT id FROM orders WHERE user_id = $1', [user.id])).rows).toEqual([]);
});

it('отвечает 502, если сервис налогов не ответил за таймаут', async () => {
  // таймаут приложения в тестах - 100 мс через конфиг: ответ позже - тот же класс, что 3 секунды в проде
  server.use(http.get(`${TAX_URL}/rate`, async () => { await delay(300); return HttpResponse.json({ rate: 20 }); }));
  const user = await createUser(app.pool);

  const res = await post(user, { amount: 1000 });

  expect({ status: res.status, body: await res.json() }).toEqual({ status: 502, body: { error: 'tax_unavailable' } });
});
```

`delay` - из `msw` (в MSW 3 ещё и отдельной точкой входа `msw/utils/delay`). Мутация таймаута приложения (`taxTimeoutMs * 10`) роняет второй тест.

## 7. Атомарность, конфликты, идемпотентность

Для локальных миграций примени [таблицу переходов](assessment.md#локальная-библиотека). Отдели вызов операции от её завершения. Попытки до отката и состояние после отката отвечают на разные вопросы.

- Сбой посередине сценария - ничего не сохранено частично: строка в основной таблице без события, списание без заказа. Спровоцировать - ответом внешнего сервиса после первой записи или нарушением ограничения во второй.
- Уникальность и повтор: второй запрос с тем же ключом - ответ по контракту (409 или тот же результат) и ровно одна запись.

```js
it('отвечает 409 и не создаёт дубль на повтор с тем же ключом', async () => {
  const user = await createUser(app.pool);
  const key = `key-${user.id}`;
  expect((await post(user, { amount: 100 }, { 'idempotency-key': key })).status).toBe(201);

  const second = await post(user, { amount: 100 }, { 'idempotency-key': key });

  expect({ status: second.status, body: await second.json() }).toEqual({ status: 409, body: { error: 'duplicate' } });
  expect((await app.pool.query('SELECT id FROM orders WHERE user_id = $1', [user.id])).rows).toHaveLength(1);
});
```

- Параллельные запросы, если контракт что-то обещает: 10-20 одинаковых запросов в одном тесте через `Promise.all`, затем инварианты БД - ровно одна запись, баланс уменьшился один раз, ответы - один успех и остальные отказы по контракту. Два запроса гонку почти никогда не воспроизводят. Тест на гонку упал хотя бы раз - это баг, а не нестабильный тест.

## 8. Побочные эффекты и списки

- Изменение одной записи не трогает соседние: создать две, изменить одну, проверить вторую.
- Пагинация, сортировка, фильтры - на данных, созданных тестом, с уникальной меткой (имя с суффиксом теста), и фильтр по этой метке: чужие строки воркера в выборку не попадут.

## 9. Очереди и фоновые задачи

- Как в репозитории: фейк брокера в памяти для большинства тестов, настоящий брокер в контейнере - если команда так решила.
- Публикация: после запроса в фейке ровно одно сообщение с нужным содержимым; при отказе - ни одного.
- Потребитель: успешная обработка подтверждает сообщение (ack) и меняет БД; ошибочное сообщение не роняет потребителя; повтор того же сообщения не создаёт дубль.
- Ждать обработку - промисом события (`once(emitter, 'processed')`), а не опросом БД в цикле с `setTimeout`.

## 10. Чего не делать

- Не вызывать сервисы и репозитории напрямую вместо HTTP-запроса - это модульный тест с лишней БД.
- Не мокать свои сервисы, валидацию, авторизацию - тогда это не интеграционный тест. Слой данных подменяется только в режиме «подменённая» и только целиком (раздел 11).
- Не проверять только статус: 200 с неверным телом - тоже баг.
- Не зависеть от порядка тестов и данных соседнего файла.
- Не ходить в реальные внешние сервисы и стенды.
- Не снимать снапшоты ответов.

## 11. Режим «подменённая БД»

Приложение поднимается так же (раздел 1), запросы и проверки те же (разделы 2-8). Меняется только слой данных: вместо пула и SQL - фейк репозиториев в памяти. В примере для копирования данных применяется `structuredClone`. В среде без этой функции выбери штатную глубокую копию с сохранением типов.

- **Как в репозитории.** Интеграционные тесты уже подменяют БД (`jest.mock` репозиториев, мок клиента ORM, pg-mem) - тем же способом и теми же хелперами.
- **Своего способа нет - фейк через фабрику приложения.** Фейк реализует интерфейс настоящего репозитория и хранит записи в `Map`; новый экземпляр - на каждый тест. Фейки - в `test/fakes/`.

```ts
// test/fakes/orders-repo.ts
export class InMemoryOrdersRepo implements OrdersRepo {
  readonly rows = new Map<number, Order>();
  private seq = 0;

  reset(): void {
    this.rows.clear();
    this.seq = 0;
  }

  async create(input: NewOrder): Promise<Order> {
    const duplicate = [...this.rows.values()].some((o) => input.idempotencyKey && o.idempotencyKey === input.idempotencyKey);
    if (duplicate) throw new DuplicateKeyError('idempotency_key'); // та же ошибка, что настоящий репозиторий бросает на UNIQUE
    const order: Order = { ...structuredClone(input), id: ++this.seq };
    this.rows.set(order.id, order);
    return structuredClone(order);
  }

  async findById(id: number): Promise<Order | undefined> {
    const order = this.rows.get(id);
    return order === undefined ? undefined : structuredClone(order);
  }
}
```

```ts
// test/integration/helpers/app.ts
export async function startApp() {
  const repos = { orders: new InMemoryOrdersRepo(), users: new InMemoryUsersRepo() };
  const server = await start(createApp({ repos, taxUrl: 'https://tax.example', secret: 'test-secret', taxTimeoutMs: 100 }));
  allowAppPort(new URL(server.url).port);
  return { repos, url: server.url, stop: server.close };
}
```

Проверь, что правка вложенного поля у входа или результата create/findById не меняет сохранённый заказ. Экземпляр на тест предпочтителен. Для общего экземпляра со сбросом заверши фоновые операции перед сбросом, сбрасывай все фейки и запрети `test.concurrent` на этом состоянии.

- **Фабрика приложения не принимает репозитории** (модули импортируют их напрямую) - предложить пользователю минимальную правку: репозитории параметром фабрики. До согласия - `jest.mock` модуля репозитория с фейком; экземпляр тогда один на файл, очищать в `beforeEach`:

```ts
jest.mock('../../../src/repositories/orders', () => {
  const { InMemoryOrdersRepo } = jest.requireActual<typeof import('../../fakes/orders-repo')>('../../fakes/orders-repo');
  return { ordersRepo: new InMemoryOrdersRepo() };
});

const fake = ordersRepo as unknown as InMemoryOrdersRepo; // import { ordersRepo } из того же модуля, import type { InMemoryOrdersRepo }
beforeEach(() => fake.reset());
```

- **Данные теста** - фабрики `create<Сущность>(repos, overrides)` пишут в фейк; поля, от которых зависит проверка, - в самом тесте.
- **Состояние** - сначала через API (GET после POST); то, чего API не показывает (событие, аудит), - в `repos.<сущность>.rows` своего теста.
- **Фейк повторяет контракт настоящего слоя**: те же ошибки на дубль и «не найдено», та же сортировка и пагинация, что в SQL. Фейк, который ведёт себя иначе, делает тест зелёным там, где прод упадёт. Есть тесты репозиториев на настоящей БД - сверять фейк с ними.
- **Чего этот режим не ловит**: ошибки SQL, ограничения и каскады БД, реальные гарантии транзакций и отката, блокировки и гонки параллельных запросов. Такие строки матрицы - в итоге «не покрыто: режим подменённой БД» или тесты репозиториев на настоящей БД, если они есть.
- **Мутации** - в коде выше слоя данных: проверка владельца в сервисе, валидация, код ответа, порядок «записать, потом вызвать наружу».
