# Интеграционные тесты экрана (React + Testing Library + MSW)

Пример раздела 3 проверен прогоном в этом виде: React 19.3, Testing Library 16.3 с jest-dom 8.0, user-event 14.6, MSW 3.0.8, `jest-fixed-jsdom` 0.0.11, Jest 30.5.2; мутации «у ошибки нет `role="alert"`» и «повтор не загружает заново» ловятся. Окружение - `network.md`, раздел 3; файлы и имена - `standard.md` скилла unit-tests.

## 1. Что такое тест экрана

Экран рендерится с настоящими дочерними компонентами, стором, роутером, формами и клиентом запросов. Подменяется только сеть - на уровне `fetch` через MSW, по контракту API. Проверяется то, что видит и делает пользователь: тексты, роли, состояние элементов, переходы.

Отличие от модульного теста компонента: там зависимости подменены и проверяется одна единица; здесь проверяется, что части экрана правильно работают вместе с ответами сервера.

## 2. Провайдеры

- Рендер - через свой `render` репозитория с провайдерами (роутер, стор, клиент запросов, i18n, тема). Нет его - собрать обёртку в хелпере тестов, а не повторять провайдеры в каждом файле.
- Стор и клиент запросов (React Query, RTK Query, Apollo) - новый экземпляр на каждый тест: общий кеш переносит данные из теста в тест. У React Query в тестах - `retry: false`, иначе тест ошибки ждёт ретраи.
- Роутер - `MemoryRouter` с `initialEntries` или `createMemoryRouter`: переход проверяется по видимому содержимому новой страницы.

## 3. MSW на экране

```tsx
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setupServer } from 'msw/node';
import { http, HttpResponse } from 'msw/http';
import { HttpNetworkFrame } from 'msw/experimental';
import { OrderSummary } from '../../../src/screens/OrderSummary';

const server = setupServer(http.get('/api/orders/:id', ({ params }) => HttpResponse.json({ id: Number(params.id), total: 900 })));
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
  it('показывает итог заказа', async () => {
    render(<OrderSummary orderId={7} />);

    expect(await screen.findByText('Итого: 900 ₽')).toBeInTheDocument();
  });

  it('показывает ошибку и загружает заказ после повтора', async () => {
    const user = userEvent.setup();
    server.use(http.get('/api/orders/:id', () => new HttpResponse(null, { status: 500 }), { once: true }));
    render(<OrderSummary orderId={7} />);

    expect(await screen.findByRole('alert')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Повторить' }));

    expect(await screen.findByText('Итого: 900 ₽')).toBeInTheDocument();
  });
});
```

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
