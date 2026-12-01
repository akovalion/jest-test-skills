# Паттерны кода (Jest + TypeScript)

Приёмы кода; оформление (файлы, имена, структура, данные) - `standard.md`. Примеры на TypeScript, для JavaScript - то же без типов (раздел «JavaScript-тесты»). Проверены на Jest 30, ts-jest 29.4, TypeScript 5.9 и 6.0, React 19, Testing Library 16, с типами `@types/jest` и `@jest/globals`.

## Структура файла

Файл, имена, вложенность `describe`, структура теста и фабрики - `standard.md`. Фабрика, на которую опираются примеры ниже:

```ts
const buildPlaceOrderInput = (overrides: Partial<PlaceOrderInput> = {}): PlaceOrderInput => ({
  email: 'buyer@example.com',
  items: [{ sku: 'A1', qty: 2 }],
  ...overrides,
});
```

## Параметризация

```ts
it.each([
  { amount: 999, expected: 999 },
  { amount: 1000, expected: 900 },
  { amount: 1001, expected: 900.9 },
])('возвращает $expected ₽ для $amount ₽', ({ amount, expected }) => {
  expect(calculateDiscount(amount)).toBeCloseTo(expected, 2);
});
```

- Заголовок с `$поле` - каждый кейс читается в отчёте. Номер кейса в объектной таблице - `$#` (с 0); `%$` (Jest 30) работает только в таблице массивов.
- Таблица шаблонной строкой (`it.each` с обратными кавычками) - если так принято в репозитории.
- Разные ветки модуля (успех и ошибка) в одну таблицу не сводить: у них разные проверки.

## Проверки (матчеры)

| Что проверяем | Матчер |
|---|---|
| примитив | `toBe` |
| объект, массив | `toEqual`; `toStrictEqual` - когда важно отсутствие лишних `undefined`-полей и класс объекта |
| часть объекта | `toMatchObject`, `expect.objectContaining` - только если остальные поля правда не важны для поведения |
| дробное число | `toBeCloseTo(x, digits)` |
| длина | `toHaveLength` |
| исключение | `toThrow(Класс)`, `toThrow('часть сообщения')`, `toThrow(/regex/)` |
| вызов мока | `toHaveBeenCalledWith`, `toHaveBeenCalledTimes`, `toHaveBeenLastCalledWith`, `toHaveBeenNthCalledWith`; в негативе `not.toHaveBeenCalled()` |

Исключение - по классу и по сообщению или коду, двумя проверками или асимметричным матчером:

```ts
expect(() => parseAmount('')).toThrow(ValidationError);
expect(() => parseAmount('')).toThrow('Сумма не указана');
expect(() => parseAmount('')).toThrow(expect.objectContaining({ code: 'EMPTY_AMOUNT' }));
```

Единственной проверкой не годятся `toBeTruthy`, `toBeDefined`, `not.toBeNull`, `expect.anything()`: они пропускают почти любой неверный результат.

## Асинхронность

```ts
it('возвращает профиль', async () => {
  await expect(loadProfile('42')).resolves.toEqual({ id: '42', name: 'Анна' });
});

it('отклоняет неизвестный id', async () => {
  const result = loadProfile('404');

  await expect(result).rejects.toThrow(NotFoundError);
  await expect(result).rejects.toMatchObject({ code: 'NOT_FOUND' });
});
```

- `resolves` и `rejects` - только под `await`: без него тест закончится раньше проверки и пройдёт всегда.
- Не смешивать `done` с `async`-функцией. `expect` внутри `.then` - только с `return` промиса.
- Проверка в `catch` - только вместе с `expect.assertions(n)`; лучше `rejects`.
- Работу, которую модуль запускает без `await` (фоновый промис), дожидаться по её результату или фейковыми таймерами, а не паузой `setTimeout`.

## Моки

### Модуль целиком

```ts
import { convert } from './converter';
import { getRates } from './rates-api';

jest.mock('./rates-api');
const getRatesMock = jest.mocked(getRates);

beforeEach(() => {
  getRatesMock.mockResolvedValue({ USD: 90 });
});

it('переводит доллары в рубли по курсу', async () => {
  await expect(convert(10, 'USD')).resolves.toBe(900);
});
```

- `jest.mock` поднимается над импортами при трансформации (babel-jest, ts-jest). Путь - тот же модуль, что импортирует код под тестом, относительно тестового файла. В Jest 30 регистр имени файла должен совпадать точно.
- `jest.mocked(fn)` даёт типизированный мок без приведений типов.
- Базовый ответ мока - в `beforeEach`, в тесте - только переопределение. `clearMocks` чистит лишь историю вызовов: ответ, заданный в тесте, доживёт до следующего теста. `restoreMocks` возвращает оригиналы только шпионам `spyOn` и свойствам `replaceProperty`, на `jest.fn()` и автомоки не влияет и историю вызовов не чистит. Реализации снимает `resetMocks`, но он обнуляет и реализации из фабрики `jest.mock` - их тогда тоже задавать в `beforeEach`. Ответ в `beforeAll` или на уровне файла при `resetMocks` пропадёт перед первым же тестом. Один `resetMocks` без `restoreMocks` оставляет шпионов на месте, и они возвращают `undefined`: включать оба (таблица - в «Шпионах»).
- В фабрике `jest.mock` можно ссылаться только на переменные с префиксом `mock`, и обращаться к ним лениво - фабрика выполняется раньше, чем инициализируются переменные файла:

```ts
const mockSend = jest.fn();
jest.mock('./mailer', () => ({
  sendMail: (...args: unknown[]) => mockSend(...args),
}));
```

### Частичный мок

```ts
jest.mock('./ids', () => ({
  ...jest.requireActual<typeof import('./ids')>('./ids'),
  generateId: jest.fn(() => 'id-1'),
}));
```

У модуля есть `default`-экспорт - добавить в объект `__esModule: true`. При `resetMocks: true` реализация из фабрики обнулится перед каждым тестом - задавать её в `beforeEach`: `jest.mocked(generateId).mockReturnValue('id-1')`.

### Нативный ESM

При `"type": "module"` и запуске с `--experimental-vm-modules` `jest.mock` не поднимается. Мок объявляется до динамического импорта:

```ts
import { jest } from '@jest/globals';

jest.unstable_mockModule('./rates-api.js', () => ({
  getRates: jest.fn(),
}));

const { getRates } = await import('./rates-api.js');
const { convert } = await import('./converter.js');
```

### Шпионы

```ts
it('предупреждает об устаревшем параметре', () => {
  const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});

  buildUrl({ legacy: true });

  expect(warn).toHaveBeenCalledWith(expect.stringContaining('legacy устарел'));
});
```

- Восстановление шпионов - `restoreMocks: true` в конфиге или `afterEach(() => jest.restoreAllMocks())`. В Jest 30 с типами из `@jest/globals` можно `using warn = jest.spyOn(...)` - шпион восстановится в конце блока. Нужен ts-jest (TypeScript у Jest 30 и так 5.4+) или плагин `@babel/plugin-proposal-explicit-resource-management` (babel-jest). С `@types/jest` не использовать: у `SpyInstance` там нет `[Symbol.dispose]`, tsc упадёт.
- `jest.clearAllMocks()` обнуляет историю вызовов, реализации остаются; `jest.resetAllMocks()` ещё и снимает реализации и ответы у всех моков; `jest.restoreAllMocks()` возвращает оригиналы только шпионам `spyOn` и свойствам `replaceProperty`, обычные `jest.fn()` не трогает (так в Jest 30 и 29.6.3+; в 29.4.3-29.6.2 он чистил и обычные моки). Что из этого включено в конфиге - прочитать до написания моков.

Что делают флаги конфига перед каждым тестом (Jest 30):

| Флаг | Ответ `jest.fn`, заданный в прошлом тесте | История вызовов | Шпион `spyOn` из прошлого теста |
|---|---|---|---|
| `clearMocks` | остаётся | чистится | остаётся подменённым |
| `restoreMocks` | остаётся | не чистится | восстановлен оригинал |
| `resetMocks` | снят | чистится | на месте, возвращает `undefined` |
| `resetMocks` + `restoreMocks` | снят | чистится | восстановлен оригинал |

### Типы моков

Сигнатура `jest.fn` с типом зависит от того, откуда берутся типы Jest в этом репозитории (шаг 0 SKILL.md).

| Типы | Мок функции с сигнатурой | Мок объекта по интерфейсу |
|---|---|---|
| `@jest/globals` (импорт `jest` из пакета) | `jest.fn<Mailer['send']>()` | `{ send: jest.fn<Mailer['send']>() }` |
| `@types/jest` (глобалы) | `jest.fn<Promise<void>, [string, string]>()` | `const mailer: jest.Mocked<Mailer> = { send: jest.fn() }` |
| любые | `jest.mocked(importedFn)` после `jest.mock` | фейк-класс, реализующий интерфейс (ниже, «Node.js») |

С типами `@jest/globals` в Jest 30 `toHaveBeenCalledWith` строже: аргументы проверки должны соответствовать сигнатуре мока (в `@types/jest` они не сверяются). Ошибка типов в проверке вызова - сначала проверить сигнатуру мока, а не приводить к `any`.

### Модули с состоянием и окружение

```ts
const originalEnv = process.env;

beforeEach(() => {
  process.env = { ...originalEnv };
});

afterAll(() => {
  process.env = originalEnv;
});

it('включает экспорт по переменной окружения', () => {
  process.env.FEATURE_EXPORT = 'on';

  jest.isolateModules(() => {
    const { isExportEnabled } = require('./features') as typeof import('./features');
    expect(isExportEnabled()).toBe(true);
  });
});
```

Модуль читает окружение или держит состояние при загрузке - загружать его заново в каждом тесте, иначе результат зависит от порядка тестов. Пример - для CommonJS (ts-jest или babel-jest без нативного ESM). Нативный ESM - `jest.isolateModulesAsync` с `await import()`. Не смешивать: при `module: node16/nodenext` в CommonJS-проекте TypeScript оставляет `import()` как есть, и без `--experimental-vm-modules` он упадёт. Правило линта против `require` - отключить точечно в этой строке, если так принято в репозитории.

## Время и таймеры

```ts
beforeEach(() => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-03-01T09:00:00Z'));
});

afterEach(() => {
  jest.useRealTimers();
});

it('завершает сессию ровно через 15 минут', () => {
  const onExpire = jest.fn();
  startSession(onExpire);

  jest.advanceTimersByTime(15 * 60 * 1000 - 1);
  expect(onExpire).not.toHaveBeenCalled();

  jest.advanceTimersByTime(1);
  expect(onExpire).toHaveBeenCalledTimes(1);
});
```

- Граница по времени - как любая граница: за миг до и ровно в момент.
- Таймеры вперемешку с промисами - `await jest.advanceTimersByTimeAsync(ms)` (Jest 29.5+): промисы между таймерами успевают выполниться.
- `requestAnimationFrame` - `jest.advanceTimersToNextFrame()` (Jest 30).
- Часовой пояс фиксировать для всего прогона (`TZ=UTC` в скрипте или `process.env.TZ` в `globalSetup`), а не надеяться на машину. Даты в ожиданиях - в ISO с зоной.
- user-event с фейковыми таймерами - `userEvent.setup({ advanceTimers: jest.advanceTimersByTime })`, иначе ввод зависнет.
- Фейковые таймеры по умолчанию подменяют и `nextTick`, `queueMicrotask`. Тест с реальной асинхронной библиотекой виснет - исключить их: `jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask'] })`.

## Node.js

### Сервис с зависимостями: фейк и мок

Пример на `@jest/globals`; для `@types/jest` сигнатуру мока взять из таблицы «Типы моков».

```ts
class InMemoryOrderRepo implements OrderRepo {
  readonly orders = new Map<string, Order>();

  async save(order: Order): Promise<void> {
    this.orders.set(order.id, order);
  }

  async findById(id: string): Promise<Order | undefined> {
    return this.orders.get(id);
  }
}

describe('OrderService.place', () => {
  it('сохраняет заказ и отправляет письмо покупателю', async () => {
    const repo = new InMemoryOrderRepo();
    const mailer = { send: jest.fn<Mailer['send']>().mockResolvedValue(undefined) };
    const service = new OrderService(repo, mailer);

    const order = await service.place(buildPlaceOrderInput());

    expect(repo.orders.get(order.id)).toMatchObject({
      email: 'buyer@example.com',
      items: [{ sku: 'A1', qty: 2 }],
      status: 'placed',
    });
    expect(mailer.send).toHaveBeenCalledWith('buyer@example.com', expect.stringContaining(order.id));
  });

  it('не отправляет письмо, если заказ не сохранился', async () => {
    const repo = new InMemoryOrderRepo();
    jest.spyOn(repo, 'save').mockRejectedValue(new Error('db down'));
    const mailer = { send: jest.fn<Mailer['send']>() };
    const service = new OrderService(repo, mailer);

    await expect(service.place(buildPlaceOrderInput())).rejects.toThrow('db down');
    expect(mailer.send).not.toHaveBeenCalled();
  });
});
```

Репозиторий - фейк: проверяется итоговое состояние, а не порядок вызовов. Письмо - исходящая команда: проверяется вызов, а в негативной ветке - что его не было.

### Обёртка ошибки с причиной

```ts
it('оборачивает отказ БД в ServiceUnavailableError', async () => {
  const dbError = new Error('connection reset');
  const repo = new InMemoryOrderRepo();
  jest.spyOn(repo, 'findById').mockRejectedValue(dbError);
  const service = new OrderService(repo, { send: jest.fn<Mailer['send']>() });

  const error = await service.get('42').catch((e: unknown) => e);

  expect(error).toBeInstanceOf(ServiceUnavailableError);
  expect((error as ServiceUnavailableError).cause).toBe(dbError);
});
```

Если `service.get` вдруг выполнится успешно, в `error` попадёт результат, и `toBeInstanceOf` упадёт - тест не пройдёт вхолостую.

### Middleware и обработчики Express

Логику из обработчика выносить в сервис и тестировать сервис. Сам обработчик - интеграционным тестом через supertest, если он есть в репозитории; заглушки `req` и `res` - если так принято в соседних тестах:

```ts
import type { NextFunction, Request, Response } from 'express';

it('отвечает 401 без заголовка Authorization', () => {
  const req = { headers: {} } as Request;
  const res = { status: jest.fn().mockReturnThis(), json: jest.fn() };
  const next = jest.fn();

  requireAuth(req, res as unknown as Response, next as NextFunction);

  expect(res.status).toHaveBeenCalledWith(401);
  expect(res.json).toHaveBeenCalledWith({ error: 'unauthorized' });
  expect(next).not.toHaveBeenCalled();
});
```

Проверять и статус, и тело ответа, и `next`: не вызван при отказе, вызван без аргументов при успехе, вызван с ошибкой там, где middleware передаёт её дальше.

## React и Testing Library

```tsx
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { LoginForm } from './LoginForm';

it('не отправляет форму с пустым email и показывает ошибку', async () => {
  const user = userEvent.setup();
  const onSubmit = jest.fn();
  render(<LoginForm onSubmit={onSubmit} />);

  await user.click(screen.getByRole('button', { name: 'Войти' }));

  expect(screen.getByRole('alert')).toHaveTextContent('Укажите email');
  expect(onSubmit).not.toHaveBeenCalled();
});
```

- **Свой `render` репозитория** (`test-utils`, `renderWithProviders`) вместо `render` из пакета, если он есть: иначе компонент рендерится без роутера, стора, i18n.
- **`userEvent.setup()` до рендера**, каждый вызов `user.*` - под `await`. user-event, а не `fireEvent`: он воспроизводит полную цепочку событий, как у пользователя.
- **Запросы по приоритету**: `getByRole` (с `name`) → `getByLabelText` → `getByPlaceholderText` → `getByText` → `getByDisplayValue` → `getByAltText` → `getByTitle` → `getByTestId`. `container.querySelector` - нет. `role` и `aria-*` не добавлять только ради теста или некорректно (дубль нативной роли, роль на неинтерактивном элементе); правильный `aria-label` у кнопки-иконки - норма.
- **Варианты запросов**: `getBy*` - элемент должен быть; `queryBy*` - только для проверки отсутствия (`not.toBeInTheDocument()`); `findBy*` - элемент появится асинхронно.
- **`waitFor`** - не для того, что можно найти `findBy*`; внутри одна проверка, без побочных эффектов, коллбэк не пустой.
- **Матчеры jest-dom**: `toBeInTheDocument`, `toBeVisible`, `toBeDisabled`, `toBeChecked`, `toHaveValue`, `toHaveTextContent`, `toHaveAccessibleName` - вместо проверки свойств DOM (`button.disabled`).
- **`screen`** для запросов; `cleanup` не вызывать - он автоматический (если в конфиге не выключены глобалы через `injectGlobals: false` - тогда `afterEach(cleanup)` нужен); `act` вокруг `render` и user-event не нужен - они уже обёрнуты. Предупреждение `act(...)` в выводе - незавершённое обновление: дождаться результата через `findBy*`, а не глушить.
- **Не проверять внутреннее**: state, вызовы внутренних хуков, число рендеров, CSS-классы. Проверять видимое пользователю и ушедшее наружу: колбэки-пропсы, запросы.
- **Сеть в компоненте** - мок модуля API (`jest.mock('../api/users')`) или MSW, если он есть в репозитории. Подмена `global.fetch` руками - крайний случай.

```tsx
jest.mock('../api/users');
const fetchUsersMock = jest.mocked(fetchUsers);

it('показывает ошибку, если список не загрузился', async () => {
  fetchUsersMock.mockRejectedValue(new Error('500'));
  renderWithProviders(<UserList />);

  expect(await screen.findByRole('alert')).toHaveTextContent('Не удалось загрузить');
  expect(screen.queryByRole('list')).not.toBeInTheDocument();
});
```

- **`window.location`** в jsdom 26 (Jest 30) не подменяется через `delete window.location` или `Object.defineProperty`. Навигацию проверять через роутер (`MemoryRouter` и проверка отрисованного экрана) или вынести обращение к `location` в свой модуль и мокать его. Адрес, который код только читает, задать через `window.history.pushState({}, '', '/path?x=1')` в тесте или `testEnvironmentOptions: { url: '...' }` в конфиге.

### Хуки

```ts
import { act, renderHook } from '@testing-library/react';

it('увеличивает счётчик', () => {
  const { result } = renderHook(() => useCounter(0));

  act(() => result.current.increment());

  expect(result.current.count).toBe(1);
});
```

- Хук с логикой без разметки - `renderHook`; провайдеры - опция `wrapper`. Здесь `act` нужен: обновление состояния вызывается вне утилит Testing Library.
- Хук, суть которого во взаимодействии с разметкой, - через компонент, который его использует.

## Снапшоты

- Только маленькие и осмысленные: `toMatchInlineSnapshot()` для сериализованного результата функции (сформированный запрос, текст сообщения). С флагом `--ci` новые снимки не записываются и тест падает: новый снимок записать одним прогоном с `--ci=false` (опция `ci` по умолчанию берётся из переменной окружения `CI`) и точечно (`-t "<имя>"`), прочитать его глазами, дальше - снова с `--ci`.
- Никаких снапшотов целого компонента или страницы: такой дифф никто не читает, тест падает от любой правки разметки, а `-u` гасит заодно и баг.
- Обновление - только осознанное, точечное (`-t "<имя>"`), с прочитанным диффом.

## JavaScript-тесты

Проект на JS или вперемешку TS и JS - те же правила, без синтаксиса TypeScript:
- нет аннотаций, дженериков (`jest.fn<...>`, `requireActual<...>`), `as` и `satisfies`: `jest.fn()`, `jest.requireActual('./ids')`;
- `jest.mocked(fn)` работает и в JS - в рантайме возвращает ту же функцию; импорт TS-модуля из JS-теста работает, если трансформ покрывает оба расширения;
- форма данных моков - по контракту, при `checkJs` её проверяет JSDoc: `/** @type {import('./orders').Mailer} */`;
- `jest.mock` поднимается над `import` только при трансформе (babel-jest или ts-jest); CommonJS без трансформа - писать `jest.mock` до `require`;
- проверка типов: только при `allowJs` и `checkJs` в tsconfig, тогда `tsc` ловит, например, строку вместо числа по JSDoc. Иначе типов нет - линт и прогон;
- новый тест - на языке модуля под тестом; перевод JS-теста на TS - только с согласия пользователя.

Смешанный проект, в котором JS-тесты молча не запускаются или падают на `import`, - `new-setup.md`, «Смешанный TS и JS».

## Версии Jest

Версия - из `package.json` и lock-файла репозитория. API новее неё не использовать.

| API | С версии Jest |
|---|---|
| `it.failing` (он же `test.failing`) | 28.1 |
| `jest.isolateModulesAsync` | 29.4 |
| `--randomize`, `jest.advanceTimersByTimeAsync` | 29.5 |
| `using` со `jest.spyOn`, `%$` в `it.each` с таблицей массивов, `expect.arrayOf`, `jest.advanceTimersToNextFrame` | 30 |

Старые проекты на `react-scripts` (CRA) обычно сидят на Jest 27: флаг новее версии там падает с «Unrecognized CLI Parameter», и это не падение теста.

### Что изменилось в Jest 30

- Удалены алиасы матчеров, остались канонические имена:

| Было | Стало |
|---|---|
| `toBeCalled`, `toBeCalledTimes`, `toBeCalledWith` | `toHaveBeenCalled`, `toHaveBeenCalledTimes`, `toHaveBeenCalledWith` |
| `lastCalledWith`, `nthCalledWith` | `toHaveBeenLastCalledWith`, `toHaveBeenNthCalledWith` |
| `toReturn`, `toReturnTimes`, `toReturnWith` | `toHaveReturned`, `toHaveReturnedTimes`, `toHaveReturnedWith` |
| `lastReturnedWith`, `nthReturnedWith` | `toHaveLastReturnedWith`, `toHaveNthReturnedWith` |
| `toThrowError` | `toThrow` |

  Правило линта `jest/no-alias-methods` заменяет их автоматически.
- `--testPathPattern` → `--testPathPatterns`; `jest.genMockFromModule` → `jest.createMockFromModule`; `jest --init` убран.
- Путь в `jest.mock` чувствителен к регистру имени файла.
- jsdom 26: подмена `window.location` больше не работает (см. «React и Testing Library»).
- Неперечислимые свойства исключены из `toEqual` и других объектных матчеров.
- Строже типы `toHaveBeenCalledWith` и родственных матчеров (с типами `@jest/globals`).
- Новое: `expect.arrayOf(...)`, `%$` в заголовках `it.each` с таблицей массивов, `jest.advanceTimersToNextFrame()`, `using` со `jest.spyOn` (только с типами `@jest/globals`).
- Node 18.14+, 20, 22, 24+ и TypeScript 5.4+. С ts-jest 29.4 - TypeScript ниже 7: TypeScript 7 он не поддерживает (peer `typescript <7`).
- Краткий отчёт для AI-агентов: в среде агента Jest печатает только упавшие файлы и сводку; полный вывод - `--reporters=default` (подробно - SKILL.md, шаг 0). Проверено на 30.5.2.

## Чеклист перед первым прогоном

- [ ] Каждая строка матрицы покрыта тестом или помечена «не покрыто: причина»
- [ ] Тест обращается к модулю только через экспорты
- [ ] Ожидание - литерал или значение из источника ОР, а не вычислено кодом модуля
- [ ] Нет `if`, циклов, `try/catch` вокруг `expect` (параметризация - через `it.each`)
- [ ] Под `await`: `resolves`, `rejects`, `user.*`, `findBy*`, вызовы асинхронных функций
- [ ] Ошибки проверены по классу и сообщению или коду
- [ ] Моки только на границе процесса; вызовы стабов не проверяются; в негативных ветках проверено, что команды наружу не ушло
- [ ] Данные моков - формы из контракта (`satisfies` тип), а не `{}`
- [ ] Ответ мока, заданный в тесте, не протекает в следующий (`resetMocks` вместе с `restoreMocks` или ответ по умолчанию в `beforeEach`); шпионы, окружение, глобалы и фейковые таймеры восстанавливаются
- [ ] Нет `.only`, `.skip` без тикета, `console.log`, закомментированных тестов
- [ ] Нет снапшотов целых компонентов
- [ ] Файл, имена, структура и данные - по `standard.md`
- [ ] Утилиты, фабрики и моки - из репозитория, без дублей
