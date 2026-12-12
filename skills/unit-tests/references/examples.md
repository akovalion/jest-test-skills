# Примеры Node.js и React

Общие правила и фабрика данных в [паттернах](patterns.md). Длинные примеры показывают технику. Не копируй учебные пояснения в итоговые тесты.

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
