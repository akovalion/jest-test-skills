# Интеграционные тесты экрана (React + Testing Library + MSW)

Пример для MSW 3, Testing Library с jest-dom и user-event. Сверь стек с проектом по `network.md`, раздел 3. Имена и размещение файлов смотри в `standard.md` скилла unit-tests.

## 1. Что такое тест экрана

Экран рендерится с настоящими дочерними компонентами, стором, роутером, формами и клиентом запросов. Подменяется только сеть - на уровне `fetch` через MSW, по контракту API. Проверяется то, что видит и делает пользователь: тексты, роли, состояние элементов, переходы.

Отличие от модульного теста компонента: там зависимости подменены и проверяется одна единица; здесь проверяется, что части экрана правильно работают вместе с ответами сервера.

## 2. Провайдеры

- Рендер - через свой `render` репозитория с провайдерами (роутер, стор, клиент запросов, i18n, тема). Нет его - собрать обёртку в хелпере тестов, а не повторять провайдеры в каждом файле.
- Стор и клиент запросов (React Query, RTK Query, Apollo) - новый экземпляр на каждый тест: общий кеш переносит данные из теста в тест. У React Query в тестах - `retry: false`, иначе тест ошибки ждёт ретраи.
- Роутер - `MemoryRouter` с `initialEntries` или `createMemoryRouter`: переход проверяется по видимому содержимому новой страницы.

## 3. MSW на экране

В учебном контракте заказ 7 стоит 900 ₽, заказ 8 стоит 450 ₽. При ошибке 500 экран показывает «Не удалось загрузить заказ» и кнопку повтора. После успешного повтора сообщение исчезает. Используй значения и поведение из требований модуля.

```tsx
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setupServer } from 'msw/node';
import { http, HttpResponse } from 'msw/http';
import { HttpNetworkFrame } from 'msw/experimental';
import { OrderSummary } from '../../../src/screens/OrderSummary';

const server = setupServer(
  http.get('/api/orders/7', () => HttpResponse.json({ id: 7, total: 900 })),
  http.get('/api/orders/8', () => HttpResponse.json({ id: 8, total: 450 })),
);
const unhandled: string[] = [];
beforeAll(() => server.listen({
  onUnhandledFrame({ frame }) {
    const what = frame instanceof HttpNetworkFrame ? `${frame.data.request.method} ${frame.data.request.url}` : frame.protocol;
    unhandled.push(what);
    throw new Error(`Незамоканный запрос: ${what}`); // defaults.error() в MSW 3 только печатает и пропускает запрос в сеть
  },
}));
afterEach(() => {
  server.resetHandlers();
  const list = unhandled.splice(0);
  if (list.length) throw new Error(`Незамоканные запросы: ${list.join(', ')}`);
});
afterAll(() => server.close());

describe('OrderSummary', () => {
  it.each([
    { orderId: 7, expected: 'Итого: 900 ₽' },
    { orderId: 8, expected: 'Итого: 450 ₽' },
  ])('показывает итог заказа $orderId', async ({ orderId, expected }) => {
    render(<OrderSummary orderId={orderId} />);

    expect(await screen.findByText(expected)).toBeInTheDocument();
  });

  it('показывает ошибку и загружает заказ после повтора', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/orders/7', () => HttpResponse.json({ id: 7, total: 900 }, { status: 500 }), { once: true }));
    render(<OrderSummary orderId={7} />);

    expect(await screen.findByRole('alert')).toHaveTextContent(/^Не удалось загрузить заказ$/);
    expect(screen.queryByText('Итого: 900 ₽')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Повторить' }));

    expect(await screen.findByText('Итого: 900 ₽')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
```

- Для 500 в примере допустимо тело успешного ответа. Так игнорирование статуса приведёт к ошибке теста. Если контракт требует отдельное тело, подставь точный формат ошибки и отдельно проверь поведение при неверном JSON.
- Незамоканный запрос валит тест в `afterEach`: экран, получивший сетевую ошибку вместо ответа, покажет то же сообщение, что и при 500, и тест ошибки пройдёт зелёным при опечатке в адресе хендлера.
- MSW 2: стратегия `onUnhandledRequest(request, print)` с той же записью и `print.error()`, `http` и `HttpResponse` - из `msw` (`network.md`, раздел 1). Опция чужой мажорной версии молча игнорируется - версию брать из `node_modules/msw/package.json`. Загрузка MSW в Jest - `network.md`, раздел 2.
- Хендлеры счастливого пути - в общем файле (`test/msw/handlers`), ошибки и пустые ответы - `server.use` в тесте; `{ once: true }` - только первый запрос, повтор получает обычный ответ.
- Данные ответов - по контракту API (OpenAPI, типы клиента), а не выдуманные поля: экран, зелёный на выдуманном ответе, сломается на настоящем.
- Не проверять, что запрос ушёл: проверять, что пользователь увидел результат. Тело запроса формы - часть контракта: проверить в хендлере и ответить 400 с ошибкой, если оно неверное, - тест увидит это на экране.
- Файл примера - `test/integration/screens/OrderSummary.int.test.tsx`; свой `render` с провайдерами (раздел 2) - вместо `render` из пакета, если он есть. Матчеры jest-dom подключаются в `setupFilesAfterEnv` (`import '@testing-library/jest-dom'`).

## 4. Строки матрицы экрана

- загрузка: индикатор есть, затем пропал;
- успех: данные из ответа на экране в нужном формате;
- пусто: пустой список или 404 - понятное сообщение;
- ошибка сервера и сети (`HttpResponse.error()`): сообщение, кнопка повтора работает;
- форма: ошибки валидации от сервера (400 с полями) у нужных полей, кнопка отправки заблокирована на время запроса, двойной клик не шлёт два запроса (проверка через состояние экрана или счётчик в хендлере);
- права: экран для роли без доступа показывает отказ или перенаправляет;
- переход: после успешной отправки - новая страница по её содержимому.

## 5. Действия и ожидания

- Действия - `userEvent` (`const user = userEvent.setup()` в начале теста), каждое под `await`.
- Поиск - по роли и доступному имени (`getByRole('button', { name: 'Повторить' })`), затем по label и тексту; `data-testid` - если иначе нельзя.
- Появление после запроса - `findBy*` или `waitFor` с одной проверкой внутри; исчезновение - `waitForElementToBeRemoved`. Не `setTimeout` и не фейковые таймеры ради ожидания сети.
- Предупреждение «not wrapped in act(...)» - тест не дождался обновления после запроса: ждать результат через `findBy*`, а не глушить предупреждение.

## 6. Чего не делать

- Не мокать хуки данных и клиент запросов (`jest.mock('./useOrder')`) - это модульный тест экрана без сети.
- Не проверять внутреннее состояние стора вместо экрана.
- Не снимать снапшот дерева экрана.
- Не использовать реальный бэкенд или стенд: это уже E2E, не этот скилл.
