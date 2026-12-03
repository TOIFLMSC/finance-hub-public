# Команда и навигация по коду

Профиль проекта `ui` задаёт роли ПРОГРЕСС, ТАЙГА, МАЯК, ИСКРА, КОНТУР и РУБИН. Настройки ролей хранятся в `.codex/dev-team.toml` и `.codex/agents/`. Открой свежий доверенный сеанс Codex из корня checkout, чтобы загрузить проектные роли и MCP. Текущий сеанс может продолжать использовать набор инструментов, который загрузил при старте.

## Локальная установка на Windows

Запусти из корня нужного checkout в PowerShell. Нужны Python 3.12, Node.js 24 и pnpm версии из `package.json`. Установка кладёт инструменты в `.tools/dev-navigation/`, отдельно от зависимостей приложения.

```powershell
$navigation = Join-Path (Get-Location).Path '.tools/dev-navigation'
$graphPackage = Join-Path $navigation 'codegraph'
$graphStore = Join-Path $navigation 'pnpm-store'
New-Item -ItemType Directory -Force -Path $graphPackage | Out-Null
pnpm --dir $graphPackage --store-dir $graphStore add --ignore-scripts --save-exact '@colbymchenry/codegraph@1.6.7' 'npm@11.19.0'
python -m venv (Join-Path $navigation 'serena')
& (Join-Path $navigation 'serena/Scripts/python.exe') -m pip install 'serena-agent==2.1.0' 'uv==0.12.23'
python tools/dev_navigation.py codegraph init --local-only --yes
```

При первом запуске Serena может загрузить версии языковых серверов, закреплённые в Serena. И CodeGraph, и Serena получают корень от расположения загрузчика. Повтори установку в отдельном worktree, чтобы его индекс и язык смотрели на его исходники. Папки `private-data/`, `.tools/` и зависимости исключены из индексации. Serena предоставляет только чтение символов. CodeGraph не отправляет телеметрию и не проверяет обновления при запуске через загрузчик.

Обычный запуск CodeGraph использует платформенный пакет, установленный `pnpm`. Загрузчик отключает автоматическое скачивание бинарника при запуске и задаёт путь для его резервного кэша внутри `.tools/dev-navigation/codegraph-install/`. Если пакет для платформы отсутствует, повтори шаг установки `pnpm` с включёнными optional-зависимостями.

Pyright получает Python-исходники из корня проекта и `tools/` через `pyrightconfig.json`. TypeScript Language Server получает JavaScript из `web/`, `chrome-sync/` и `eslint.config.js` через `jsconfig.json`. Оба конфига исключают личные данные, зависимости и локальные индексы из сканирования исходников. Держи импорты приложения внутри этих исходников и объявленных зависимостей. При появлении новой папки с кодом обнови список включённых исходников.

## Проверка и использование

```powershell
python tools/dev_navigation.py codegraph status
python tools/dev_navigation.py codegraph node SyncService
codex mcp list
```

В свежем сеансе Codex запроси у Serena `find_symbol` для `SyncService` с `relative_path=sync_service.py`. Оба инструмента должны найти определение в `sync_service.py` этого checkout. Выбирай CodeGraph для обзора зависимостей и Serena для точной цепочки определения и ссылок. Если MCP не загрузился, доступен CLI CodeGraph, затем чтение исходников и поиск `rg`.

[Документация CodeGraph](https://github.com/colbymchenry/codegraph/blob/main/site/src/content/docs/reference/cli.md) · [Проекты Serena](https://oraios.github.io/serena/02-usage/040_workflow.html)
