# Jest в репозитории с нуля

Читать, когда Jest в репозитории нет или он не настроен под TypeScript или React.

## 0. До первой команды

Сначала проверь согласованные решения, локальный `package.json`, lock-файл, Node.js и CI. Для автономного модуля место тестов и три команды заданы в `module.md`. Уточни только отсутствующие сведения, необходимые для текущего шага. Добавление и установку зависимостей согласуй. Используй принятый менеджер пакетов.

**Приоритет для автономного модуля.** Сохрани три скрипта по [правилам модуля](module.md), даже при настройке с нуля. Примеры ниже с единым `test: jest` и `--onlyChanged` относятся к обычному репозиторию с историей. Для двух уровней используй разные конфиги. Например, для конфигов на один уровень ниже корня модуля в принятой папке `test/` задай `rootDir: '..'`, unit `testMatch: ['<rootDir>/test/unit/**/*.test.js']` с `testPathIgnorePatterns: ['/node_modules/', '[.]int[.]test[.]js$']`, integration `testMatch: ['<rootDir>/test/integration/**/*.int.test.js']`. Учти реальные расширения, каталоги и существующие исключения. Проверь оба `--listTests` и полный состав. Если CI или версии неизвестны, не подставляй последний релиз.

Уточни версии по локальным источникам. Только при разрешении на доступ к проверенному реестру используй `npm view <пакет> version engines peerDependencies`. Обязательна сверка с версиями Node и TypeScript проекта. Jest 30 требует Node 18.14+ и TypeScript 5.4+; у свежих мажоров jest-dom и Testing Library свои требования к Node и peer-пакетам.

## 1. Трансформ

| Ситуация | Трансформ | Типы при прогоне |
|---|---|---|
| TypeScript, Babel в проекте нет | `ts-jest` | проверяет, если не включён режим только транспиляции |
| Babel уже есть (старый React-проект) | `babel-jest` + `@babel/preset-typescript` | не проверяет - нужен `tsc --noEmit` в CI |
| Важна скорость, SWC уже есть | `@swc/jest` | не проверяет - нужен `tsc --noEmit` в CI |
| Фронт на Vite | Jest потребует отдельного трансформа и замены `import.meta.env`; сказать пользователю до настройки | - |

Версия TypeScript:
- ts-jest 29.4 поддерживает TypeScript ниже 7 (peer `typescript <7`); TypeScript 7 с ним не работает.
- TypeScript 6+: поле `types` по умолчанию пустое, и установленный `@types/jest` сам не подключится (`Cannot find name 'describe'`). Прописать `"types": ["jest", "node"]` в tsconfig, который видят тесты, или импортировать всё из `@jest/globals`. TypeScript 5.x подключал `@types/*` сам.
- TypeScript 6+: `moduleResolution: node` устарел и даёт ошибку TS5107 - перейти на `node16`/`nodenext` (или `bundler` для фронта на сборщике), временно - `"ignoreDeprecations": "6.0"`.

## 2. Пакеты

- Общие: `jest`; типы - `@types/jest` (глобалы) или `@jest/globals` (явный импорт); трансформ из таблицы.
- Фронт: `jest-environment-jsdom` (с Jest 28 не входит в `jest`), `@testing-library/react`, `@testing-library/dom` (с RTL 16 ставится отдельно), `@testing-library/user-event`, `@testing-library/jest-dom`.
- Линт: `eslint-plugin-jest`; для фронта `eslint-plugin-testing-library`, `eslint-plugin-jest-dom`.
- По желанию, только с согласия: `@stryker-mutator/core`, `@stryker-mutator/jest-runner`, для TypeScript `@stryker-mutator/typescript-checker`.

## 3. Конфиг

Опции проекта (`testEnvironment`, `transform`, `clearMocks`, `restoreMocks`, `setupFilesAfterEnv`, `moduleNameMapper`, `testMatch`) при наличии `projects` задаются внутри каждого проекта: с верхнего уровня проекты их не наследуют. На верхнем уровне - глобальные опции (покрытие, пороги).

Далее пример для обычного приложения с двумя проектами. `jest.config.js` для CommonJS-репозитория. При `"type": "module"` - `export default config` вместо `module.exports`, а файлы на `module.exports` (`global-setup`, `file-stub`) - с расширением `.cjs` и такими же путями в конфиге:

```js
/** @type {import('jest').Config} */
const shared = {
  resetMocks: true,
  restoreMocks: true,
  transform: { '^.+\\.tsx?$': 'ts-jest' },
};

/** @type {import('jest').Config} */
const config = {
  collectCoverageFrom: [
    '<rootDir>/{server,web}/src/**/*.{js,jsx,ts,tsx}',
    '!**/*.d.ts',
    '!**/index.ts',
    '!**/*.{test,spec}.{js,jsx,ts,tsx}',
    '!**/__tests__/**',
    '!**/__mocks__/**',
  ],
  // пороги - фактическое покрытие на момент настройки (числа для примера)
  coverageThreshold: { global: { branches: 62, lines: 70 } },
  globalSetup: '<rootDir>/test/global-setup.js',
  projects: [
    {
      ...shared,
      displayName: 'server',
      testEnvironment: 'node',
      testMatch: ['<rootDir>/server/**/*.test.ts'],
    },
    {
      ...shared,
      displayName: 'web',
      testEnvironment: 'jsdom',
      testMatch: ['<rootDir>/web/**/*.test.{ts,tsx}'],
      setupFilesAfterEnv: ['<rootDir>/web/jest.setup.ts'],
      moduleNameMapper: { '\\.(css|scss|svg|png)$': '<rootDir>/test/file-stub.js' },
    },
  ],
};

module.exports = config;
```

- Конфиг проверен на Jest 30, ts-jest 29.4, React 19. Размещение и имена файлов - по `standard.md`.
- `resetMocks` снимает реализации и ответы всех моков перед каждым тестом: ответ из одного теста не протечёт в другой. Реализации из фабрик `jest.mock` тоже обнулятся - задавать их в `beforeEach`. `restoreMocks` возвращает оригиналы шпионам `spyOn`; без него после `resetMocks` шпионы остаются на месте и возвращают `undefined` - поэтому флаги вместе. Мягкий вариант - `clearMocks` вместо `resetMocks` (чистит только историю вызовов) и правило «у каждого мока ответ по умолчанию в `beforeEach`».
- `test/global-setup.js` - часовой пояс для всего прогона:

```js
module.exports = async () => {
  process.env.TZ = 'UTC';
};
```

- `test/file-stub.js` - заглушка для стилей и картинок: `module.exports = {};`.
- `web/jest.setup.ts` - матчеры jest-dom: `import '@testing-library/jest-dom';` (при типах из `@jest/globals` - `import '@testing-library/jest-dom/jest-globals';`).
- ts-jest и JSX: в `tsconfig`, который видит ts-jest, нужен `"jsx": "react-jsx"`.
- Алиасы путей из `tsconfig` (`@/…`) - продублировать в `moduleNameMapper` каждого проекта.
- Пороги покрытия - от фактического покрытия на момент настройки, а не с потолка; поднимать по мере роста.
- Если в обычном проекте тесты лежат рядом с кодом, из `collectCoverageFrom` исключи сами тесты, `__tests__` и `__mocks__` (и свои тестовые утилиты): иначе тестовые файлы считаются непокрытым кодом, покрытие проседает в разы и порог падает ложно.

### Смешанный TS и JS

С конфигом выше JS-тесты не запускаются вовсе: `testMatch` только для `.ts`. Если расширить `testMatch`, они падают на `import` с «Cannot use import statement outside a module»: заданный `transform` целиком заменяет стандартный babel-jest. Рабочий вариант:

```js
testMatch: ['<rootDir>/server/**/*.test.{js,ts}'],
transform: { '^.+\\.[jt]sx?$': ['ts-jest', { tsconfig: '<rootDir>/tsconfig.jest.json' }] },
```

- `tsconfig.jest.json` - `extends` на основной tsconfig и `"allowJs": true`. Без `allowJs` ts-jest только предупреждает, пропускает JS без транспиляции, и тест падает на `import`.
- В проекте уже есть конфиг Babel для JS - вместо этого `'^.+\\.jsx?$': 'babel-jest'` рядом с ts-jest для `.tsx?`.
- В `collectCoverageFrom` - и `js`, `jsx`, иначе JS-модули не попадут в отчёт.
- Типы JS-тестов `tsc` проверяет только с `"checkJs": true` (по JSDoc).

## 4. Скрипты

```json
{
  "scripts": {
    "test": "jest",
    "test:ci": "jest --ci --coverage",
    "test:changed": "jest --onlyChanged"
  }
}
```

## 5. Линт (flat config)

Каждый плагин - отдельным объектом: при слиянии в один объект ключ `plugins` перезапишется.

```js
import jest from 'eslint-plugin-jest';
import jestDom from 'eslint-plugin-jest-dom';
import testingLibrary from 'eslint-plugin-testing-library';

export default [
  // ...конфиг проекта
  { files: ['**/*.test.{ts,tsx}'], ...jest.configs['flat/recommended'] },
  { files: ['web/**/*.test.tsx'], ...testingLibrary.configs['flat/react'] },
  { files: ['web/**/*.test.tsx'], ...jestDom.configs['flat/recommended'] },
];
```

Пропущенный `await` у `resolves`/`rejects` ловит `jest/valid-expect`; у остальных промисов - type-aware `@typescript-eslint/no-floating-promises`, если он включён.

## 6. Stryker (только с согласия)

Пример `stryker.config.json` для того же обычного приложения с server и web. В автономном модуле подставь путь к фактическому конфигу из design.md.

```json
{
  "testRunner": "jest",
  "jest": { "projectType": "custom", "configFile": "jest.config.js" },
  "checkers": ["typescript"],
  "tsconfigFile": "tsconfig.json",
  "mutate": ["server/src/**/*.ts", "web/src/**/*.{ts,tsx}", "!**/*.test.{ts,tsx}"]
}
```

Запуск по изменённым модулям: `npx --no -- stryker run --mutate "<путь к модулю>" --incremental`. Полный прогон на большом проекте идёт долго - запускать в фоне, отчёт смотреть в HTML (папка `reports/mutation`).

- Нативный ESM - добавить `"testRunnerNodeArgs": ["--experimental-vm-modules"]`.
- Тестовые файлы с докблоком `@jest-environment jsdom` - Stryker требует свою обёртку окружения (`@stryker-mutator/jest-runner/jest-env/jsdom`), рецепт - в документации jest-runner.
- До запуска - `ls -d reports .stryker-tmp 2>/dev/null`. После - удалять только созданное этим запуском (`reports/mutation/`, `reports/stryker-incremental.json`, `.stryker-tmp/`) и только если до запуска этих путей не было; иначе сказать пользователю. Внести их в `.gitignore` - с согласия.

## 7. Инструкции репозитория

В автономном модуле проверь собственный `package.json`, две непересекающиеся выборки и три команды по `module.md`, раздел 3. Если команда просила документацию, используй `standard.md`, раздел 9.
