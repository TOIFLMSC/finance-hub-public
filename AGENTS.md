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
- Работай через отдельную ветку и pull request. Когда PR готов, получено независимое ревью КОНТУРА, замечания устранены, обязательные тесты пройдены и все проверки CI зелёные на последнем SHA, сразу мёржи без дополнительного подтверждения владельца. Перед merge сверь HEAD, отсутствие конфликтов, открытых блокирующих замечаний и ограничений ветки. Если HEAD изменился, повтори затронутые проверки и ревью. Соблюдай явную просьбу владельца остановиться до merge, паузу выпуска и согласованные этапы. Для UI привлекай РУБИНА и проверяй сценарий в браузере, когда он затронут.
- Команды соответствуют CI: `python -m ruff check .`, `python -m unittest discover -v`, `pnpm lint`, `pnpm test`. Инструкции запуска и условия локальных проверок есть в [README](README.md).
- Личные выгрузки, базу, токены и служебные финансовые файлы держи вне индекса, PR и ревью. Используй синтетические данные для общих проверок.

## Toinex · единый выпуск

Для рабочего Finance Hub используй только публичный TOIFLMSC/finance-hub-public и [совместную поставку](deploy/finance-hub/toinex.md#обычный-выпуск-основного-сервера-и-портала). Любое изменение сервера или клиента выпускается вместе с отдельным порталом из одного проверенного артефакта текущего main. После merge дождись зелёного push CI в main и автоматического совместного выпуска через finance-hub-release.service. Таймер вызывает координатор, который проверяет артефакт, запускает штатный Pull CD и сверяет домен. Не запускай отдельный poll в обход координатора. Не завершай выпуск до совпадения SHA основной службы, пакета, /opt/finance-toinex, ресурсов через сокет и HTTPS, отказов и сценариев после входа. Архивная ревизия не ограничивает разработку. Для отката используй подтверждённую предыдущую сборку и сохраняй текущие данные, права и профиль. Проверяй Linux с PrivateNetwork, обоими сокетами, ACL, возобновлением выгрузки и возвратом двух компонентов. Финансовые операции только на синтетике с тестовым брокером. Допуски, Caddy, привилегированные шаги и настройки рабочей службы без согласования не меняй.
