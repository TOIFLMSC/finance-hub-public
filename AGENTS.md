<!-- dev-agent-team:begin -->
## Development agent team (0.1.0)

The main chat acts as ПРОГРЕСС. It owns implementation, integration, and the final verification. Follow this project's instructions and actual checks.

Handle simple lookups and small edits directly. For substantial changes, assign bounded specialist work where it adds value. The primary agent writes code; specialists investigate or review. Give each a question, exact scope, constraints, and observable evidence to return.

Use up to 3 concurrent specialists within the actual runtime limit.
Prefer the project agent when selectable. Otherwise pass the equivalent read-only contract when delegation is supported. Report if independent review is unavailable.

- **ТАЙГА** (`dev_team_finder`). Map a nontrivial execution or data path across files before implementation.
- **МАЯК** (`dev_team_librarian`). Verify version-specific APIs, dependencies, or external behavior.
- **ИСКРА** (`dev_team_oracle`). Resolve a consequential architecture tradeoff or diagnose a difficult failure.
- **КОНТУР** (`dev_team_reviewer`). Independently review a substantial change against its acceptance criteria.
- **РУБИН** (`dev_team_designer`). Design or review a new screen or a substantial user-interface change.

Give the reviewer a fresh context, exact diff, expected behavior and checks. Ask for independent findings before sharing the author's conclusions.
<!-- dev-agent-team:end -->


## Работа с проектом

- Для нетривиальной правки сначала определи ожидаемый результат, путь выполнения и способ проверки. Используй CodeGraph для карты вызовов, затронутых файлов и тестов. Используй Serena для определений, ссылок и структуры файлов. Сверяй решающие связи с исходниками текущего checkout. Установка и резервная команда описаны в [настройке навигации](docs/dev-navigation.md).
- Работай через отдельную ветку и pull request. Перед merge получи независимое ревью КОНТУРА, отработай замечания и проверь зелёный CI на итоговом коммите. Для UI привлекай РУБИНА и проверяй сценарий в браузере, когда он затронут.
- Команды соответствуют CI: `python -m ruff check .`, `python -m unittest discover -v`, `pnpm lint`, `pnpm test`. Инструкции запуска и условия локальных проверок есть в [README](README.md).
- Личные выгрузки, базу, токены и служебные финансовые файлы держи вне индекса, PR и ревью. Используй синтетические данные для общих проверок.
