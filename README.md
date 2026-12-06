# tg система

Модульная экосистема из пяти независимых Telegram-ботов: Admin, Blackjack, AI Companion, Anonymous и CAPTCHA Challenge.

Стек: Python 3.11+, aiogram 3, asyncio, SQLite. Локальная языковая модель будет работать отдельным процессом через llama.cpp server.

## Текущее состояние

Созданы централизованная конфигурация, логирование, асинхронный слой SQLite, первая миграция общей схемы и начальные тесты базы данных. Сами боты, Supervisor и их бизнес-логика пока не реализованы.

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
