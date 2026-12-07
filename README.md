# tg система

Модульная экосистема независимых Telegram-приложений: Admin Bot, Blackjack, AI Companion, Anonymous Bot и CAPTCHA Challenge. Каждый бот запускается отдельным процессом; общая инфраструктура использует SQLite и Supervisor.

Стек: Python 3.11+, aiogram 3, asyncio, SQLite. AI Companion может запускать локальный llama.cpp server отдельным процессом или подключаться к внешнему совместимому API.

## Текущее состояние

Созданы общая конфигурация, логирование, SQLite-слой с миграциями, Process Supervisor, Admin Bot, CAPTCHA Challenge Bot, Anonymous Bot и базовая реализация AI Companion. **Blackjack Bot реализован как самостоятельная одиночная игра** против 1 или 3 ИИ-соперников, с сохранением партии, предметами, событиями и управлением через Supervisor. События выбираются случайно в раундах 4, 8, 12 и далее через каждые четыре раунда; каждое действует один раунд. Реализованы «Игра до 17», «Открытые карты», «Двойная цена» (удваивает урон за проигрыш, но не отдельный штраф за перебор) и «Три карты».

## Установка

    python -m venv .venv

Windows PowerShell:

    .venv\Scripts\Activate.ps1

Linux/macOS:

    source .venv/bin/activate

    python -m pip install --upgrade pip
    pip install -e ".[dev]"

## Настройка

Скопируй `.env.example` в `.env` и заполни значения.

PowerShell:

    Copy-Item .env.example .env

Linux/macOS:

    cp .env.example .env

Не отправляй `.env` в Git и не вставляй реальные токены в исходный код.

## Обновление проекта

Пошаговая инструкция безопасного обновления (резервная копия, остановка процессов, получение изменений, миграции БД, Docker и откат) находится в [docs/update.md](docs/update.md).

## Мониторинг и резервные копии

Admin Bot периодически проверяет доступные показатели CPU, RAM, максимальную температуру доступных датчиков, температуру GPU и заполнение VRAM. Уведомления отправляются после двух последовательных критических измерений; повторные сообщения ограничены cooldown. Пороговые значения и интервал настраиваются через `TG_SYSTEM_MONITOR_*` в `.env`. Недоступные датчики пропускаются, а не трактуются как нулевые значения.

После успешной проверки новой резервной копии Admin Bot удаляет только автоматически созданные файлы формата `tg_system_YYYYMMDDTHHMMSSffffffZ.sqlite3`, оставляя не более 30 копий не старше 30 дней по умолчанию. Самая новая копия сохраняется всегда. Safety-копии перед восстановлением и прочие файлы не затрагиваются. Параметры: `TG_SYSTEM_BACKUP_RETENTION_DAYS` и `TG_SYSTEM_BACKUP_MAX_COUNT`.

## Проверки

    pytest
    ruff check .

Эти команды пока не запускались в локальном окружении пользователя. Тесты в репозитории — это добавленные проверки, а не подтверждение успешного запуска.

Подробная архитектура: [docs/architecture.md](docs/architecture.md).


## Process Supervisor

The supervisor is a separate process responsible for the lifecycle of all four user-facing bots (AI Companion, Anonymous, CAPTCHA and Blackjack). It accepts only validated `start`, `stop`, and `restart` commands from the SQLite-backed command queue.

Run it from the project root after installing the package:

```bash
python -m tg_system.supervisor
```

Admin, Anonymous and CAPTCHA bot entry points are present. AI Companion has an independent entry point and is registered with Supervisor.

Supervisor settings use the `TG_SYSTEM_SUPERVISOR_*` environment prefix. It holds an OS-level exclusive lock beside the configured SQLite file, preventing a second Supervisor from managing the same child set. The lock is released automatically if the process exits or crashes. The default child stop timeout is 20 seconds; Docker allows 90 seconds for the complete Supervisor shutdown. See `.env.example` for the available defaults. Supervisor-launched bots also monitor the exact parent process identity (PID plus creation time). If Supervisor crashes unexpectedly, managed bots cancel their main lifecycle and run normal resource cleanup instead of remaining as orphaned pollers. Supervisor also persists descendant process identities (PID plus creation time) in SQLite while bots are running. On the next Supervisor startup, it revalidates and terminates any surviving recorded descendants before accepting new start commands; PID reuse is checked before termination. If recovery cannot be verified, startup fails closed rather than launching a second model server. Direct/manual bot launches are not tied to a Supervisor and do not receive this extra descendant cleanup after an abrupt kill. Each user-facing bot also holds its own OS-level lock beside the canonical SQLite path. Manual and Supervisor-managed launches therefore cannot poll Telegram simultaneously for the same bot/database; a managed child waits asynchronously for an existing manual instance to exit, while a second manual launch exits with a warning. Different bots use separate locks and can run concurrently.


## Admin Bot

The owner-only Admin Bot runs independently:

```bash
python -m tg_system.admin_bot
```

Required environment variables:
- `TG_SYSTEM_ADMIN_BOT_TOKEN`
- `TG_SYSTEM_OWNER_TELEGRAM_ID`

Available commands include process control, whitelist management for Anonymous/CAPTCHA,
global and per-bot blocks, CAPTCHA scores, aggregate and per-user activity history (`/activity`), host metrics, and
verified SQLite backup creation and offline restore.

The Admin Bot must be started separately from the Supervisor:

```bash
python -m tg_system.admin_bot
```

Process start/stop/restart commands are queued in SQLite and handled by Supervisor.

The queue provides **at-least-once execution**, not exactly-once execution. Supervisor returns any command left in `processing` to `pending` at the start of each monitor cycle, recovering both after a Supervisor restart and after a temporary database failure while saving a result. If a process action succeeds but its result is not committed, that action may run again; `start` and `stop` converge safely, while a queued `restart` can cause an additional restart. Per-bot OS locks prevent two instances from polling Telegram simultaneously, but they do not make process actions exactly-once. A command marked `done` means Supervisor completed the requested lifecycle operation; it does not guarantee that the Telegram bot will remain healthy afterward.


## Blackjack Bot

Blackjack запускается отдельно и не использует whitelist. Добавь токен в `.env` как `TG_SYSTEM_BLACKJACK_BOT_TOKEN`. Запустить через Admin Bot: `/startbot blackjack`; остановить: `/stopbot blackjack`. Игрок начинает через `/newgame` (три ИИ-соперника по умолчанию) или `/newgame 1`; продолжить сохранённую игру — `/resume`. Игровое состояние сохраняется в SQLite.

Реализованы карты, раунды, фишки, предметы (включая использование ИИ-соперниками в их ход), сохранение и восстановление игры, защита от устаревших callback-кнопок, а также все четыре события. «Игра до 17» устанавливает предел перебора 17; «Открытые карты» показывает карты соперников; «Двойная цена» удваивает фиксированный урон раунда; «Три карты» раздаёт каждому активному игроку три карты. События выбираются случайно в раундах 4, 8, 12 и далее через каждые четыре раунда. Подробности: [docs/blackjack-events.md](docs/blackjack-events.md).

## CAPTCHA Challenge Bot

CAPTCHA Challenge реализован как отдельный асинхронный процесс:

```bash
python -m tg_system.captcha_bot
```

Пользователь должен быть добавлен владельцем в whitelist через Admin Bot. После первого `/start` задание назначается через случайные 5–8 часов. Каждое задание действует 30 минут, допускает повторные попытки и начисляет ровно один балл за правильный ответ. После успеха или истечения срока следующий интервал отсчитывается заново. Состояние и баллы сохраняются в SQLite и переживают перезапуск процесса.

Supervisor может запускать CAPTCHA Bot командой `/startbot captcha`, если в окружении настроен `TG_SYSTEM_CAPTCHA_BOT_TOKEN`. Перед сетевой отправкой задание атомарно переводится в `sending`. После успешного ответа Telegram ID сообщения сохраняется вместе с `task_delivered_at`, а 30-минутное окно ответа начинается именно от этого момента. После перезапуска задания, оставшиеся в `sending`, консервативно переводятся в `uncertain` и автоматически не отправляются повторно: это исключает дубликаты, если Telegram успел принять запрос до аварии. Если сообщение фактически дошло, пользователь всё ещё может ответить в течение 30 минут после фиксации неопределённого результата; если не дошло, задание тихо истечёт. Подтверждённый Telegram 429 повторяется с учётом `retry_after`, но только если повтор укладывается в исходное окно доставки. При `Forbidden` и `BadRequest` тот же challenge откладывается на 30 минут и повторяется без сброса очков; для неоднозначных сетевых ошибок повторная отправка отключена, чтобы не создавать дубликаты. Миграция 12 также помечает старые активные задания без сохранённого message ID как `uncertain`, чтобы не отправлять их вслепую.


## Anonymous Bot

Anonymous Bot работает отдельным процессом:

```bash
python -m tg_system.anonymous_bot
```

Владелец добавляет участника в whitelist командой Admin Bot `/add anonymous <telegram_id>`. Участник должен самостоятельно открыть Anonymous Bot и выполнить `/start`, после чего может отправлять обычные текстовые сообщения. Каждое сообщение рассылается другим активным участникам, но не автору. Серверная SQLite-транзакция ограничивает отправку одним сообщением в минуту. Исходящие копии ограничены 20 отправками в секунду глобально и интервалом не менее 1,05 секунды на одного получателя. Очередь ограничена параметрами `TG_SYSTEM_ANONYMOUS_OUTBOX_MAX_PENDING` (по умолчанию 5000 заданий) и `TG_SYSTEM_ANONYMOUS_MAX_RECIPIENTS` (по умолчанию 100 получателей на сообщение). Если лимит превышен, сообщение целиком отклоняется до записи в БД и обновления минутного rate limit; бот сообщает отправителю, что сообщение не принято и не будет доставлено позже. Очередь учитывает задания `pending` и `sending`.

Ответы через Telegram Reply сопоставляются с внутренними сообщениями по сохранённой паре «получатель + Telegram message_id». Для каждого получателя используется именно его собственный ID копии исходного сообщения; если копии нет, бот не создаёт ложную reply-связь. Каждая отправка сначала атомарно записывается в SQLite outbox со статусом `pending`, затем перед сетевым запросом переводится в `sending`; успешная отправка и Reply-связь фиксируются одной транзакцией как `sent`. Перед каждой отправкой право получателя повторно проверяется по текущему whitelist и блокировкам; удалённые или заблокированные участники не получают оставшиеся в очереди копии. После перезапуска бот автоматически продолжает только `pending`-задания. Задания, оставшиеся в `sending` после аварии, переводятся в `uncertain` и не отправляются повторно автоматически, чтобы не создавать дубликаты. Однозначные Telegram-отказы записываются как `failed`. Если Telegram вернул message_id, но запись связи временно не удалась, бот сохраняет известный ID в outbox и пытается восстановить Reply-связь при следующем запуске. Ошибка доставки одному участнику не останавливает отправку остальным.

Владелец может просматривать административные записи (Telegram ID автора, текст и сводку доставки по статусам) через Admin Bot: `/anonymous_logs [1..100]`. Неопределённые и неудачные доставки видны владельцу, но автоматически не переотправляются. Между участниками автор остаётся анонимным. На этом этапе поддерживаются текстовые сообщения; медиа и вложения не пересылаются.

### Global anti-spam

Companion, Anonymous and Blackjack share one anti-spam counter: 10 incoming messages within a rolling 2-second window create a 30-minute block for all three bots. The check includes commands and unsupported message types. Anonymous also keeps its separate one-message-per-minute sending limit. CAPTCHA is deliberately excluded from this anti-spam guard: users may make unlimited attempts during an active 30-minute challenge. The anti-spam event table stores only the recent rolling window and is cleaned as new messages arrive.

Supervisor запускает процесс командой `/startbot anonymous`, если задан `TG_SYSTEM_ANONYMOUS_BOT_TOKEN`.


## Docker deployment

Docker Compose runs Admin Bot and Supervisor in separate containers. Supervisor starts and monitors the four independent bot processes (AI Companion, Anonymous, CAPTCHA and Blackjack) inside its container. The Admin Bot and child bots share one named Docker volume for the SQLite database.

Prerequisites:
- Docker Engine and the Docker Compose v2 plugin.
- A configured `.env` file (copy `.env.example`).
- The model weights and llama.cpp server binary are supplied separately; they are not included in the image.

Build and start the infrastructure:

```bash
docker compose build
docker compose up -d
docker compose logs -f
```

The Admin container receives only its own Telegram token and the settings it needs. Supervisor receives the worker configuration (including values loaded from the local `.env` by Pydantic), then builds each child environment from an allowlist: shared database/logging settings, that bot's own `TG_SYSTEM_*` settings, required OS variables, and selected proxy/certificate/GPU runtime variables. Unrelated host secrets such as cloud or API keys are not inherited. Managed children also disable dotenv reload, preventing them from reading sibling bots' secrets from the shared local `.env` file.

The stack starts Admin Bot and Supervisor. Start the user-facing bots from the owner-only Admin Bot using `/startbot companion`, `/startbot anonymous`, or `/startbot captcha`. They can be stopped and restarted independently. A supervisor restart stops its child processes; after the stack returns, start the required bots again from Admin Bot.

Stop the stack without deleting persistent data:

```bash
docker compose down
```

The named volume `tg_system_data` stores the SQLite database. The host directory `./backups` is mounted read-write into Admin Bot and read-only into Supervisor for restore operations. The host `./config` directory is mounted read-only into Supervisor so edits to the Companion system prompt take effect on the next generation without rebuilding or restarting the container. On Linux, create it before starting and grant UID/GID 10001 write access (for example, `mkdir -p backups && sudo chown 10001:10001 backups`). On POSIX systems, the application restricts the SQLite database, WAL/SHM files, backups, and pre-restore safety copies to owner-only permissions (`0600`). On Windows, filesystem ACLs are inherited from the containing directories, so restrict access to the account running the application. Docker container logs are rotated at 10 MiB per file with three files retained for each service. Do not use `docker compose down -v` unless you intentionally want to delete the database volume and its data.

### Verified offline database restore

The Admin Bot creates consistent, integrity-checked backups with `/backup`. Restore is intentionally an offline CLI operation: replacing a database file while any bot or Supervisor still has it open can cause processes to keep writing to an old file handle.

1. Stop the stack cleanly: `docker compose down` (do not add `-v`).
2. Copy the desired backup into a location accessible to the host.
3. Restore using the same `.env` database path:
   ```bash
   python -m tg_system.core.restore_backup --backup ./backups/tg_system_backup.sqlite3 --confirm RESTORE
   ```
4. Check the printed pre-restore safety-copy path, then start the stack: `docker compose up -d`.

For Docker deployments, place the backup in the project's `backups` directory and, while the stack is down, run:
```bash
docker compose run --rm --no-deps admin python -m tg_system.core.restore_backup --backup /backups/your-backup.sqlite3 --confirm RESTORE
```

The restore utility checks SQLite integrity, foreign-key consistency, the complete migration history, and the exact schema expected by this application. After the restore attempt it sends the success/failure result to the owner through Telegram when Admin Bot credentials are available; the console and logs remain the fallback if notification delivery fails. Unexpected tables, indexes, views, or triggers are rejected. Before touching the database, it acquires the OS locks used by Supervisor and all four bot processes, including Admin Bot; it refuses to continue if any service is running and holds those locks until the replacement finishes. If a database already exists, it first creates a timestamped `.pre-restore-*.sqlite3` safety copy in the persistent data directory. A failed validation leaves the configured database untouched. The Docker Admin service writes backups to the host-mounted `./backups` directory using `TG_SYSTEM_BACKUP_DIRECTORY=/backups`; Supervisor mounts the same directory read-only at `/backups` for restore operations.

### llama.cpp connection from Docker

- **External mode (recommended to start):** run llama.cpp separately and set `TG_SYSTEM_COMPANION_API_BASE_URL` to an HTTPS endpoint reachable from the bot container, for example `https://host.docker.internal:8443`. Configure a trusted TLS reverse proxy in front of the host llama.cpp server, provide a certificate trusted by the container, and set `TG_SYSTEM_COMPANION_API_KEY`. The Compose file adds the `host.docker.internal:host-gateway` mapping for Linux hosts. Non-loopback HTTP endpoints are rejected because bearer keys would otherwise be sent unencrypted.
- **Managed mode:** set `TG_SYSTEM_COMPANION_SERVER_MODE=managed`, `TG_SYSTEM_COMPANION_SERVER_HOST=127.0.0.1`, `TG_SYSTEM_COMPANION_SERVER_PORT=8080`, `TG_SYSTEM_COMPANION_API_BASE_URL=http://127.0.0.1:8080`, `TG_SYSTEM_COMPANION_SERVER_EXECUTABLE=/opt/llama.cpp/llama-server`, and `TG_SYSTEM_COMPANION_MODEL_PATH=/models/your-model.gguf`. Put the executable in the local `llama.cpp` directory and the GGUF file in `models`. Both directories are mounted read-only into the Supervisor container.

For NVIDIA GPU access with managed mode, install a compatible NVIDIA driver and NVIDIA Container Toolkit on the Docker host, then launch with the GPU override:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build
```

The GPU override builds `Dockerfile.gpu` on the NVIDIA CUDA 12.8.1 runtime image, uses that image for both services, reserves all available NVIDIA GPUs for Supervisor, and supplies CUDA library paths to the managed child process. The host driver must support CUDA 12.8.1; check `nvidia-smi` and choose a CUDA runtime image no newer than the driver supports. If your driver supports an older CUDA version, change the base image tag in `Dockerfile.gpu` and build `llama-server` against a compatible runtime. The host driver and NVIDIA Container Toolkit are not installed by the image. If GPU access is unavailable, use CPU settings or external mode. A managed server in this Linux container requires a Linux `llama-server` executable; a Windows `llama-server.exe` cannot run inside this Linux image.

When Admin Bot runs in Docker, `/pc` reports metrics visible from its container, not a complete view of the Docker host. GPU telemetry may be unavailable there. Use host-level monitoring when you need physical host temperatures or full GPU telemetry.

SQLite should remain on the local Docker named volume. Do not place the database on an arbitrary network filesystem shared by multiple hosts.

### Docker troubleshooting

```bash
docker compose config
docker compose ps
docker compose logs --tail=200 supervisor admin
```

The project CI checks Python lint and tests. Docker image builds and actual container/GPU operation must still be verified on the target machine.

## AI Companion

AI Companion is an independent asynchronous Telegram process:

```bash
python -m tg_system.ai_companion
```

It accepts private text messages, applies the shared Companion block rules, and keeps a separate, permanent SQLite transcript for each Telegram user. The system prompt is loaded from `config/companion_system_prompt.txt` on every generation, so editing that file affects existing conversations without a code change.

The bot supports two llama.cpp server modes. In `external` mode (default), start llama.cpp separately and set `TG_SYSTEM_COMPANION_API_BASE_URL`. In `managed` mode, Companion starts a separate `llama-server` child process and stops it during graceful shutdown. Set `TG_SYSTEM_COMPANION_SERVER_MODE=managed`, `TG_SYSTEM_COMPANION_MODEL_PATH` to the GGUF file, and `TG_SYSTEM_COMPANION_SERVER_EXECUTABLE` to the executable name or full path. The model server must be installed separately; this project does not download llama.cpp or model weights.

Managed mode exposes the model hardware/runtime options in `.env`: server host/port, GPU layers (`-1` asks llama.cpp to offload all possible layers), CPU threads, batch size, context size, startup/shutdown timeouts, and optional API key. A managed server is restricted to a loopback bind address and plain HTTP on that loopback interface; it cannot be exposed directly on `0.0.0.0` or a LAN address. For a remote server, use external mode with HTTPS and `TG_SYSTEM_COMPANION_API_KEY`; a bearer key sent over plain HTTP is not encrypted. For a managed server, the API key is passed through llama.cpp’s documented `LLAMA_API_KEY` environment variable rather than a command-line argument. The model server receives a restricted environment containing required OS/GPU variables and its own API key, not the Telegram bot tokens or unrelated service secrets. During shutdown, Companion rejects queued requests and cancels in-flight generations before stopping the managed server, so a long model request cannot hold the Supervisor child open indefinitely. Keep `TG_SYSTEM_COMPANION_API_BASE_URL` host/port identical to `TG_SYSTEM_COMPANION_SERVER_HOST` and `TG_SYSTEM_COMPANION_SERVER_PORT`. The client uses llama.cpp `/apply-template` and `/tokenize` to fit the newest complete turns into the available prompt budget; the full database archive is never truncated. Automatic summarization and archive search are intentionally not implemented.

The initial system prompt is an editable neutral placeholder. Replace its text with the single character/personality prompt selected by the owner.
