# tg система

Модульная экосистема из пяти независимых Telegram-ботов: Admin, Blackjack, AI Companion, Anonymous и CAPTCHA Challenge.

Стек: Python 3.11+, aiogram 3, asyncio, SQLite. Локальная языковая модель будет работать отдельным процессом через llama.cpp server.

## Текущее состояние

Созданы общая конфигурация, логирование, SQLite-слой с миграциями, Process Supervisor, Admin Bot, CAPTCHA Challenge Bot, Anonymous Bot и базовая реализация AI Companion.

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

## Проверки

    pytest
    ruff check .
    ruff format --check .

Эти команды пока не запускались в локальном окружении пользователя. Тесты в репозитории — это добавленные проверки, а не подтверждение успешного запуска.

Подробная архитектура: [docs/architecture.md](docs/architecture.md).


## Process Supervisor

The supervisor is a separate process responsible for the lifecycle of the four user-facing bots. It accepts only validated `start`, `stop`, and `restart` commands from the SQLite-backed command queue.

Run it from the project root after installing the package:

```bash
python -m tg_system.supervisor
```

Admin, Anonymous and CAPTCHA bot entry points are now present. AI Companion has an independent entry point and is registered with Supervisor.

Supervisor settings use the `TG_SYSTEM_SUPERVISOR_*` environment prefix. See `.env.example` for the available defaults.


## Admin Bot

The owner-only Admin Bot runs independently:

```bash
python -m tg_system.admin_bot
```

Required environment variables:
- `TG_SYSTEM_ADMIN_BOT_TOKEN`
- `TG_SYSTEM_OWNER_TELEGRAM_ID`

Available commands include process control, whitelist management for Anonymous/CAPTCHA,
global and per-bot blocks, CAPTCHA scores, activity statistics, host metrics, and
verified SQLite backup creation.

The Admin Bot must be started separately from the Supervisor:

```bash
python -m tg_system.supervisor
```

Process start/stop/restart commands are queued in SQLite and handled by Supervisor.


## CAPTCHA Challenge Bot

CAPTCHA Challenge реализован как отдельный асинхронный процесс:

```bash
python -m tg_system.captcha_bot
```

Пользователь должен быть добавлен владельцем в whitelist через Admin Bot. После первого `/start` задание назначается через случайные 5–8 часов. Каждое задание действует 30 минут, допускает повторные попытки и начисляет ровно один балл за правильный ответ. После успеха или истечения срока следующий интервал отсчитывается заново. Состояние и баллы сохраняются в SQLite и переживают перезапуск процесса.

Supervisor может запускать CAPTCHA Bot командой `/startbot captcha`, если в окружении настроен `TG_SYSTEM_CAPTCHA_BOT_TOKEN`.


## Anonymous Bot

Anonymous Bot работает отдельным процессом:

```bash
python -m tg_system.anonymous_bot
```

Владелец добавляет участника в whitelist командой Admin Bot `/add anonymous <telegram_id>`. Участник должен самостоятельно открыть Anonymous Bot и выполнить `/start`, после чего может отправлять обычные текстовые сообщения. Каждое сообщение рассылается другим активным участникам, но не автору. Серверная SQLite-транзакция ограничивает отправку одним сообщением в минуту.

Ответы через Telegram Reply сопоставляются с внутренними сообщениями по сохранённой паре «получатель + Telegram message_id». Для каждого получателя используется именно его собственный ID копии исходного сообщения; если копии нет, бот не создаёт ложную reply-связь. Ошибка доставки одному участнику не останавливает отправку остальным.

Владелец может просматривать административные записи (Telegram ID автора и текст) через Admin Bot: `/anonymous_logs [1..100]`. Между участниками автор остаётся анонимным. На этом этапе поддерживаются текстовые сообщения; медиа и вложения не пересылаются.

Supervisor запускает процесс командой `/startbot anonymous`, если задан `TG_SYSTEM_ANONYMOUS_BOT_TOKEN`.


## AI Companion

AI Companion is an independent asynchronous Telegram process:

```bash
python -m tg_system.ai_companion
```

It accepts private text messages, applies the shared Companion block rules, and keeps a separate, permanent SQLite transcript for each Telegram user. The system prompt is loaded from `config/companion_system_prompt.txt` on every generation, so editing that file affects existing conversations without a code change.

The bot supports two llama.cpp server modes. In `external` mode (default), start llama.cpp separately and set `TG_SYSTEM_COMPANION_API_BASE_URL`. In `managed` mode, Companion starts a separate `llama-server` child process and stops it during graceful shutdown. Set `TG_SYSTEM_COMPANION_SERVER_MODE=managed`, `TG_SYSTEM_COMPANION_MODEL_PATH` to the GGUF file, and `TG_SYSTEM_COMPANION_SERVER_EXECUTABLE` to the executable name or full path. The model server must be installed separately; this project does not download llama.cpp or model weights.

Managed mode exposes the model hardware/runtime options in `.env`: server host/port, GPU layers (`-1` asks llama.cpp to offload all possible layers), CPU threads, batch size, context size, startup/shutdown timeouts, and optional API key. Keep `TG_SYSTEM_COMPANION_API_BASE_URL` host/port identical to `TG_SYSTEM_COMPANION_SERVER_HOST` and `TG_SYSTEM_COMPANION_SERVER_PORT`. The client uses llama.cpp `/apply-template` and `/tokenize` to fit the newest complete turns into the available prompt budget; the full database archive is never truncated. Automatic summarization and archive search are intentionally not implemented.

The initial system prompt is an editable neutral placeholder. Replace its text with the single character/personality prompt selected by the owner.
