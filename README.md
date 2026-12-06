# tg система

Модульная экосистема из пяти независимых Telegram-ботов: Admin, Blackjack, AI Companion, Anonymous и CAPTCHA Challenge.

Стек: Python 3.11+, aiogram 3, asyncio, SQLite. Локальная языковая модель будет работать отдельным процессом через llama.cpp server.

## Текущее состояние

Созданы общая конфигурация, логирование, SQLite-слой с миграциями, Process Supervisor и начальная реализация Admin Bot. Остальные четыре пользовательских бота пока находятся на следующих этапах разработки.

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

The bot entry-point modules are added in their respective implementation stages. Until then, the supervisor infrastructure and command queue can be tested, but bot processes cannot yet be launched.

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
