"""Telegram handlers for the owner-only administration bot."""

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.filters.command import CommandObject
from aiogram.types import Message

from tg_system.admin_bot.monitor import SystemMonitor
from tg_system.core.access import WHITELISTED_BOTS, AccessService
from tg_system.core.bot_lock import BotInstanceLock
from tg_system.core.database import Database
from tg_system.core.telegram_text import split_telegram_text, telegram_text_length
from tg_system.supervisor.command_queue import SupervisorCommandQueue

BOT_NAMES = ("companion", "anonymous", "captcha")
MAX_TELEGRAM_ID = 9_223_372_036_854_775_807
SCORES_PAGE_SIZE = 50
BLOCKS_PAGE_SIZE = 10


def _parse_telegram_id(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        return None
    telegram_id = int(value)
    return telegram_id if 0 < telegram_id <= MAX_TELEGRAM_ID else None


def _parse_anonymous_log_limit(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal() or len(value) > 3:
        return None
    limit = int(value)
    return limit if 1 <= limit <= 100 else None


def _parse_page_number(value: str | None) -> int | None:
    """Parse an optional one-based page number without accepting Unicode digits."""
    if value is None or value == "":
        return 1
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        return None
    page = int(value)
    return page if 1 <= page <= MAX_TELEGRAM_ID else None


async def _load_scores_page(
    database: Database, page: int
) -> tuple[int, int, list[dict[str, int]]]:
    """Load one bounded CAPTCHA score page and its total page count."""
    count_row = await database.fetch_one("SELECT COUNT(*) AS total FROM captcha_scores")
    total = int(count_row["total"]) if count_row is not None else 0
    page_count = (total + SCORES_PAGE_SIZE - 1) // SCORES_PAGE_SIZE
    if total == 0 or page > page_count:
        return total, page_count, []

    rows = await database.fetch_all(
        """SELECT telegram_id, points FROM captcha_scores
           ORDER BY points DESC, telegram_id LIMIT ? OFFSET ?""",
        (SCORES_PAGE_SIZE, (page - 1) * SCORES_PAGE_SIZE),
    )
    return total, page_count, [
        {"telegram_id": int(row["telegram_id"]), "points": int(row["points"])}
        for row in rows
    ]


def _owner_only(owner_id: int):
    async def check(message: Message) -> bool:
        return (
            message.from_user is not None
            and message.from_user.id == owner_id
            and message.chat.type == "private"
        )
    return check


def _bot_instance_status(
    database_path: Path, bot_name: str
) -> tuple[bool, tuple[int, float] | None]:
    """Return live lock state and its owner metadata, if readable."""
    lock = BotInstanceLock(database_path, bot_name)
    if not lock.try_acquire():
        return True, lock.read_owner_metadata()
    lock.release()
    return False, None


async def model_status_line(database: Database) -> str:
    """Describe the latest health report written by the Companion process."""
    row = await database.fetch_one(
        """SELECT mode, model, status, checked_at, detail
           FROM companion_server_status WHERE id = 1"""
    )
    if row is None:
        return "llama.cpp: состояние пока неизвестно (Companion ещё не передал проверку)."
    detail = f"; деталь: {row['detail']}" if row["detail"] else ""
    return (
        f"llama.cpp: {row['status']} | режим: {row['mode']} | "
        f"модель: {row['model']} | проверено: {row['checked_at']}{detail}"
    )


async def process_status_lines(database: Database) -> list[str]:
    """Report live lock state and use the event log only as historical context."""
    lines = ["Состояние процессов (по блокировкам и журналу Supervisor):"]
    query = """SELECT
        (SELECT event_type FROM process_events
         WHERE process_name = ? ORDER BY id DESC LIMIT 1) AS latest_event,
        (SELECT occurred_at FROM process_events
         WHERE process_name = ? AND event_type IN ('started', 'restarted')
         ORDER BY id DESC LIMIT 1) AS started_at,
        (SELECT occurred_at FROM process_events
         WHERE process_name = ? AND event_type = 'crashed'
         ORDER BY id DESC LIMIT 1) AS crashed_at"""
    for name in BOT_NAMES:
        row = await database.fetch_one(query, (name, name, name))
        try:
            active, owner = await asyncio.to_thread(
                _bot_instance_status, database.path, name
            )
        except OSError:
            active = None
            owner = None

        if active is True:
            state = "работает (блокировка активна)"
        elif active is None:
            state = "не удалось проверить; состояние неизвестно"
        elif row is None or row["latest_event"] is None:
            state = "ещё не запускался"
        else:
            latest_event = str(row["latest_event"])
            if latest_event == "stopped":
                state = "остановлен"
            elif latest_event in {"started", "restarted"}:
                state = "не работает (блокировка свободна; событие запуска устарело)"
            else:
                state = "последнее событие — авария; восстановление проверяет Supervisor"

        started_at = row["started_at"] if row is not None else None
        crashed_at = row["crashed_at"] if row is not None else None
        if active and owner is not None:
            pid, started_epoch = owner
            started_at = datetime.fromtimestamp(started_epoch, UTC).isoformat(
                timespec="seconds"
            )
        else:
            pid = None
        lines.append(
            f"• {name}: {state}; PID: {pid if pid is not None else '—'}; "
            f"запуск: {started_at or '—'}; "
            f"последняя авария: {crashed_at or 'не было'}"
        )
    lines.append(await model_status_line(database))
    return lines


def build_router(
    database: Database,
    owner_id: int,
    command_queue: SupervisorCommandQueue,
    backup_directory: Path,
) -> Router:
    router = Router(name="admin")
    access = AccessService(database)
    monitor = SystemMonitor()
    owner_filter = _owner_only(owner_id)

    @router.message(Command("start"), owner_filter)
    async def start(message: Message) -> None:
        await message.answer(
            "Панель управления экосистемой.\n"
            "Основные команды: /bots, /add, /remove, /check, /list, "
            "/block, /unblock, /blocks, /scores, /stats, /anonymous_logs, /backup, /pc, /model."
        )

    @router.message(Command("help"), owner_filter)
    async def help_command(message: Message) -> None:
        await message.answer(
            "/bots — состояние всех ботов\n"
            "/startbot <bot> — запуск\n"
            "/stopbot <bot> — остановка\n"
            "/restartbot <bot> — перезапуск\n"
            "/add <anonymous|captcha|all> <telegram_id> — добавить\n"
            "/remove <anonymous|captcha> <telegram_id> — удалить\n"
            "/check <telegram_id> — whitelist и блокировки\n"
            "/list [anonymous|captcha] — список участников\n"
            "/block <telegram_id> <all|bot> [причина] — блокировка\n"
            "/unblock <telegram_id> [bot] — снять блокировку\n"
            "/blocks <telegram_id> [страница] — список блокировок\n"
            "/scores — таблица баллов CAPTCHA\n"
            "/anonymous_logs [количество] — журнал анонимных сообщений\n"
            "/stats [bot] или /stats <telegram_id> [bot] — статистика активности\n"
            "/backup — создать резервную копию\n"
            "/pc — доступные показатели компьютера\n"
        )

    async def enqueue_process(message: Message, command: CommandObject, action: str) -> None:
        name = (command.args or "").strip().lower()
        if name not in BOT_NAMES:
            await message.answer("Укажи бота: companion, anonymous или captcha.")
            return
        command_id = await command_queue.enqueue(name, action)
        await message.answer(
            f"Команда {action} для {name} принята.\nID: {command_id[:12]}\n"
            "Текущее состояние можно проверить командой /bots."
        )

    @router.message(Command("startbot"), owner_filter)
    async def start_bot(message: Message, command: CommandObject) -> None:
        await enqueue_process(message, command, "start")

    @router.message(Command("stopbot"), owner_filter)
    async def stop_bot(message: Message, command: CommandObject) -> None:
        await enqueue_process(message, command, "stop")

    @router.message(Command("restartbot"), owner_filter)
    async def restart_bot(message: Message, command: CommandObject) -> None:
        await enqueue_process(message, command, "restart")

    @router.message(Command("bots"), owner_filter)
    async def bots_status(message: Message) -> None:
        lines = await process_status_lines(database)
        await message.answer("\n".join(lines))

    @router.message(Command("add"), owner_filter)
    async def add_user(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split()
        telegram_id = _parse_telegram_id(parts[1]) if len(parts) == 2 else None
        if telegram_id is None:
            await message.answer("Формат: /add <anonymous|captcha|all> <положительный telegram_id>")
            return
        target = parts[0]
        if target == "all":
            names = tuple(sorted(WHITELISTED_BOTS))
        elif target in WHITELISTED_BOTS:
            names = (target,)
        else:
            await message.answer("Whitelist существует только для anonymous и captcha.")
            return
        inserted = await access.add_to_whitelist(telegram_id, names)
        await message.answer(
            f"Пользователь {telegram_id}: добавлено записей — {inserted}. "
            "Изменение сразу сохранено в общей базе."
        )

    @router.message(Command("remove"), owner_filter)
    async def remove_user(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split()
        telegram_id = _parse_telegram_id(parts[1]) if len(parts) == 2 else None
        if telegram_id is None:
            await message.answer("Формат: /remove <anonymous|captcha> <положительный telegram_id>")
            return
        target = parts[0]
        if target not in WHITELISTED_BOTS:
            await message.answer("Whitelist существует только для anonymous и captcha.")
            return
        removed = await access.remove_from_whitelist(telegram_id, target)
        await message.answer("Пользователь удалён." if removed else "Записи не было.")

    @router.message(Command("check"), owner_filter)
    async def check_user(message: Message, command: CommandObject) -> None:
        raw_id = (command.args or "").strip()
        telegram_id = _parse_telegram_id(raw_id)
        if telegram_id is None:
            await message.answer("Формат: /check <положительный telegram_id>")
            return
        names = await access.whitelist_status(telegram_id)
        block_count = await database.fetch_one(
            """SELECT COUNT(*) AS total FROM user_blocks
               WHERE telegram_id = ? AND (expires_at IS NULL OR expires_at > ?)""",
            (telegram_id, datetime.now(UTC).isoformat()),
        )
        total_blocks = int(block_count["total"]) if block_count is not None else 0
        await message.answer(
            f"Пользователь {telegram_id}\n"
            f"Whitelist: {', '.join(names) if names else 'нет'}\n"
            f"Активные блокировки: {total_blocks}"
        )

    @router.message(Command("list"), owner_filter)
    async def list_users(message: Message, command: CommandObject) -> None:
        target = (command.args or "").strip().lower() or None
        if target not in (None, *WHITELISTED_BOTS):
            await message.answer("Формат: /list [anonymous|captcha]")
            return
        rows = await access.list_whitelist(target)
        if not rows:
            await message.answer("Список пуст.")
            return
        lines = [f"{row['telegram_id']} — {row['bot_name']}" for row in rows]
        text = "\n".join(lines)
        for offset in range(0, len(text), 3500):
            await message.answer(text[offset:offset + 3500])

    @router.message(Command("block"), owner_filter)
    async def block_user(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split(maxsplit=2)
        telegram_id = _parse_telegram_id(parts[0]) if len(parts) >= 2 else None
        if telegram_id is None:
            await message.answer("Формат: /block <положительный telegram_id> <all|bot> [причина]")
            return
        target = parts[1].lower()
        bot_name = None if target == "all" else target
        if bot_name is not None and bot_name not in BOT_NAMES:
            await message.answer(
                "Неизвестный бот. Допустимо: all, companion, anonymous, captcha."
            )
            return
        reason = parts[2] if len(parts) > 2 else None
        await access.set_block(telegram_id, bot_name, reason)
        await message.answer(f"Блокировка установлена: {telegram_id}, {target}.")

    @router.message(Command("unblock"), owner_filter)
    async def unblock_user(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split()
        telegram_id = _parse_telegram_id(parts[0]) if 1 <= len(parts) <= 2 else None
        if telegram_id is None:
            await message.answer("Формат: /unblock <положительный telegram_id> [bot]")
            return
        target = parts[1].lower() if len(parts) == 2 else None
        if target is not None and target not in BOT_NAMES:
            await message.answer("Неизвестный бот.")
            return
        count = await access.clear_blocks(telegram_id, target)
        await message.answer(f"Снято блокировок: {count}.")

    @router.message(Command("blocks"), owner_filter)
    async def list_blocks(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split()
        telegram_id = _parse_telegram_id(parts[0]) if 1 <= len(parts) <= 2 else None
        page = _parse_page_number(parts[1]) if len(parts) == 2 else 1
        if telegram_id is None or page is None:
            await message.answer("Формат: /blocks <положительный telegram_id> [страница]")
            return

        now = datetime.now(UTC).isoformat()
        count_row = await database.fetch_one(
            """SELECT COUNT(*) AS total FROM user_blocks
               WHERE telegram_id = ? AND (expires_at IS NULL OR expires_at > ?)""",
            (telegram_id, now),
        )
        total = int(count_row["total"]) if count_row is not None else 0
        if total == 0:
            await message.answer("Активных блокировок нет.")
            return

        page_count = (total + BLOCKS_PAGE_SIZE - 1) // BLOCKS_PAGE_SIZE
        if page > page_count:
            await message.answer(f"Такой страницы нет. Всего страниц: {page_count}.")
            return

        blocks = await database.fetch_all(
            """SELECT bot_name, reason, expires_at FROM user_blocks
               WHERE telegram_id = ? AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?""",
            (telegram_id, now, BLOCKS_PAGE_SIZE, (page - 1) * BLOCKS_PAGE_SIZE),
        )
        lines = [
            f"Активные блокировки {telegram_id} — страница {page}/{page_count} "
            f"(всего: {total}):"
        ]
        for block in blocks:
            reason = str(block["reason"] or "—")
            if len(reason) > 120:
                reason = reason[:117] + "..."
            lines.append(
                f"Бот: {block['bot_name'] or 'все'}; причина: {reason}; "
                f"до: {block['expires_at'] or 'бессрочно'}"
            )
        await message.answer("\n".join(lines))

    @router.message(Command("scores"), owner_filter)
    async def scores(message: Message, command: CommandObject) -> None:
        page = _parse_page_number((command.args or "").strip() or None)
        if page is None:
            await message.answer("Формат: /scores [номер_страницы]")
            return

        total, page_count, rows = await _load_scores_page(database, page)
        if total == 0:
            await message.answer("Таблица результатов пока пуста.")
            return
        if page > page_count:
            await message.answer(f"Такой страницы нет. Всего страниц: {page_count}.")
            return

        lines = [f"Результаты CAPTCHA — страница {page}/{page_count} (участников: {total}):"]
        lines.extend(
            f"{(page - 1) * SCORES_PAGE_SIZE + index}. "
            f"{row['telegram_id']} — {row['points']}"
            for index, row in enumerate(rows, start=1)
        )
        await message.answer("\n".join(lines))

    @router.message(Command("anonymous_logs"), owner_filter)
    async def anonymous_logs(message: Message, command: CommandObject) -> None:
        raw_limit = (command.args or "20").strip()
        limit = _parse_anonymous_log_limit(raw_limit)
        if limit is None:
            await message.answer("Формат: /anonymous_logs [количество от 1 до 100]")
            return
        rows = await database.fetch_all(
            """SELECT id, author_telegram_id, text, created_at, reply_to_message_id
               FROM anonymous_messages ORDER BY id DESC LIMIT ?""",
            (limit,),
        )
        if not rows:
            await message.answer("Анонимных сообщений пока нет.")
            return
        chunks: list[str] = [
            "Административный журнал Anonymous (автор виден только владельцу):"
        ]
        current = ""
        for row in rows:
            body_chunks = split_telegram_text(str(row["text"]), 3000)
            body = body_chunks[0] + ("…" if len(body_chunks) > 1 else "")
            item = (
                f"#{row['id']} | автор: {row['author_telegram_id']} | {row['created_at']}\n"
                f"{body}\n"
                f"Ответ на внутреннее сообщение: {row['reply_to_message_id'] or 'нет'}\n\n"
            )
            if current and telegram_text_length(current) + telegram_text_length(item) > 3500:
                chunks.append(current)
                current = ""
            current += item
        if current:
            chunks.append(current)
        for chunk in chunks:
            for safe_chunk in split_telegram_text(chunk, 3500):
                await message.answer(safe_chunk)

    @router.message(Command("stats"), owner_filter)
    async def stats(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split()
        telegram_id: int | None = None
        target: str | None = None
        if len(parts) == 1:
            if parts[0].lower() in BOT_NAMES:
                target = parts[0].lower()
            else:
                telegram_id = _parse_telegram_id(parts[0])
        elif len(parts) == 2:
            telegram_id = _parse_telegram_id(parts[0])
            target = parts[1].lower()
        elif parts:
            telegram_id = None

        if parts and (
            (len(parts) == 1 and telegram_id is None and target is None)
            or (len(parts) == 2 and (telegram_id is None or target not in BOT_NAMES))
            or len(parts) > 2
        ):
            await message.answer("Формат: /stats [bot] или /stats <telegram_id> [bot]")
            return

        if telegram_id is not None:
            query = """SELECT bot_name, started_at, ended_at, last_seen_at
                       FROM bot_activity WHERE telegram_id = ?"""
            parameters: tuple[object, ...] = (telegram_id,)
            if target is not None:
                query += " AND bot_name = ?"
                parameters += (target,)
            query += " ORDER BY started_at DESC, id DESC LIMIT 20"
            rows = await database.fetch_all(query, parameters)
            if not rows:
                await message.answer(f"Нет записей активности для {telegram_id}.")
                return
            lines = [f"Активность пользователя {telegram_id} (последние 20 сессий):"]
            for row in rows:
                started = str(row["started_at"])
                last_seen = str(row["ended_at"] or row["last_seen_at"] or started)
                seconds = max(
                    0,
                    int((
                        datetime.fromisoformat(last_seen)
                        - datetime.fromisoformat(started)
                    ).total_seconds()),
                )
                state = "активна" if row["ended_at"] is None else "завершена"
                lines.append(
                    f"• {row['bot_name']} | {started} — {last_seen} | "
                    f"{seconds // 3600} ч {(seconds % 3600) // 60} мин | {state}"
                )
            await message.answer("\n".join(lines))
            return

        if target is None:
            rows = await database.fetch_all(
                """SELECT bot_name, COUNT(*) AS sessions,
                          SUM(
                              (julianday(COALESCE(ended_at, last_seen_at, started_at))
                               - julianday(started_at)) * 86400
                          ) AS known_seconds,
                          SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) AS active_sessions,
                          MAX(started_at) AS last_started
                   FROM bot_activity GROUP BY bot_name ORDER BY bot_name"""
            )
        else:
            rows = await database.fetch_all(
                """SELECT bot_name, COUNT(*) AS sessions,
                          SUM(
                              (julianday(COALESCE(ended_at, last_seen_at, started_at))
                               - julianday(started_at)) * 86400
                          ) AS known_seconds,
                          SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) AS active_sessions,
                          MAX(started_at) AS last_started
                   FROM bot_activity WHERE bot_name = ? GROUP BY bot_name""",
                (target,),
            )
        if not rows:
            await message.answer(
                "Записей активности пока нет. Продолжительность будет отображаться "
                "только для завершённых сессий, сохранённых ботами."
            )
            return
        lines = ["Статистика активности:"]
        for row in rows:
            seconds = max(0, int(row["known_seconds"] or 0))
            lines.append(
                f"• {row['bot_name']}: сессий {row['sessions']} "
                f"(сейчас активных: {row['active_sessions']}); "
                f"учтённая длительность {seconds // 3600} ч {(seconds % 3600) // 60} мин; "
                f"последний старт {row['last_started'] or '—'}"
            )
        await message.answer("\\n".join(lines))

    @router.message(Command("backup"), owner_filter)
    async def backup(message: Message) -> None:
        destination = (
            backup_directory /
            f"tg_system_{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.sqlite3"
        )
        try:
            saved = await database.backup_to(destination)
        except Exception:
            logging.getLogger(__name__).exception("Admin Bot backup failed")
            await message.answer(
                "Не удалось создать или проверить резервную копию. Подробности в журнале."
            )
            return
        await message.answer(f"Резервная копия создана и проверена: {saved.name}")

    @router.message(Command("model"), owner_filter)
    async def model_status(message: Message) -> None:
        await message.answer(await model_status_line(database))

    @router.message(Command("pc"), owner_filter)
    async def pc_status(message: Message) -> None:
        data = await monitor.snapshot()
        gib = 1024 ** 3
        lines = [
            "Мониторинг компьютера:",
            f"CPU: {data['cpu_percent']:.1f}%",
            f"RAM: {data['ram_percent']:.1f}% "
            f"({data['ram_available_bytes'] / gib:.2f} GiB свободно / "
            f"{data['ram_total_bytes'] / gib:.2f} GiB)",
            f"Uptime: {data['uptime_seconds'] // 3600} ч",
        ]
        if data["cpu_temperature"]:
            lines.append(
                f"Температура CPU/датчиков (макс.): "
                f"{data['cpu_temperature']['available_max_c']:.1f} °C"
            )
        else:
            lines.append("Температура CPU: недоступна на этой платформе.")
        if data["gpu"]:
            gpu = data["gpu"]
            lines.append(
                f"GPU: {gpu['name']} — {gpu['utilization_percent']}%\n"
                f"VRAM: {gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB; "
                f"температура: {gpu['temperature_c']} °C"
            )
        else:
            lines.append("GPU/VRAM/температура GPU: данные недоступны.")
        for disk in data["disks"]:
            lines.append(
                f"Диск {disk['mount']}: {disk['free_bytes'] / gib:.1f} / "
                f"{disk['total_bytes'] / gib:.1f} GiB свободно/всего"
            )
        await message.answer("\n".join(lines))

    return router
