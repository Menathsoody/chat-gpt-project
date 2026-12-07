"""Single asynchronous scheduler for all CAPTCHA participants."""

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from tg_system.captcha_bot.service import CaptchaService

logger = logging.getLogger(__name__)


async def _persist_message_id(
    service: CaptchaService,
    telegram_id: int,
    message_id: int,
    *,
    challenge_number: int,
    task_expires_at: str,
) -> bool:
    """Finish the DB mapping after a Telegram send, even during graceful cancellation."""
    task = asyncio.create_task(
        service.set_task_message_id(
            telegram_id,
            message_id,
            challenge_number=challenge_number,
            task_expires_at=task_expires_at,
        )
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except Exception:
            logger.exception(
                "Could not finish CAPTCHA message ID persistence during shutdown "
                "for user %s",
                telegram_id,
            )
        raise


async def run_scheduler(bot: Bot, service: CaptchaService, interval: float = 5.0) -> None:
    """Issue due tasks and close expired ones until cancelled."""
    if interval <= 0:
        raise ValueError("Scheduler interval must be positive")

    pending_persistence: dict[int, tuple[int, str, int]] = {}
    recovered = await service.recover_uncertain_deliveries()
    if recovered:
        logger.warning(
            "Marked %s CAPTCHA deliveries uncertain after process restart; "
            "they will not be resent automatically",
            recovered,
        )

    while True:
        try:
            for item in await service.expire_due():
                chat_id = item["telegram_id"]
                if chat_id is None:
                    continue
                pending = pending_persistence.pop(chat_id, None)
                if item["message_id"] is None and pending is None:
                    # No Telegram message ID and no in-memory evidence of a
                    # successful send: avoid notifying users about unseen tasks.
                    continue
                try:
                    await bot.send_message(
                        chat_id,
                        "Время задания истекло. Следующее появится через случайные 5–8 часов.",
                    )
                except Exception:
                    logger.exception(
                        "Could not notify user %s about expired CAPTCHA", chat_id
                    )

            # Retry only persistence for sends confirmed by Telegram during this
            # process. A restart converts leftover "sending" states to "uncertain".
            for telegram_id, pending in list(pending_persistence.items()):
                number, expires_at, message_id = pending
                try:
                    saved = await _persist_message_id(
                        service,
                        telegram_id,
                        message_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                    )
                except Exception:
                    logger.exception(
                        "Could not persist previously delivered CAPTCHA "
                        "message ID for user %s; will retry without resending",
                        telegram_id,
                    )
                    continue
                pending_persistence.pop(telegram_id, None)
                if not saved:
                    logger.warning(
                        "Previously delivered CAPTCHA challenge for user %s "
                        "is no longer pending",
                        telegram_id,
                    )

            for telegram_id in await service.due_user_ids():
                challenge = await service.activate_due(telegram_id)
                if challenge is None:
                    continue
                number, expires_at = challenge

                try:
                    sent = await bot.send_message(
                        telegram_id,
                        f"CAPTCHA-задание: напиши число {number}. На ответ есть 30 минут.",
                    )
                except TelegramRetryAfter as exc:
                    retry_delay = timedelta(seconds=max(1, exc.retry_after))
                    if retry_delay >= timedelta(minutes=30):
                        await service.mark_delivery_uncertain(
                            telegram_id,
                            challenge_number=number,
                            task_expires_at=expires_at,
                        )
                        logger.warning(
                            "Telegram rate limit for user %s exceeds the CAPTCHA "
                            "delivery retry window; automatic resend disabled",
                            telegram_id,
                        )
                    else:
                        await service.defer_failed_delivery(
                            telegram_id,
                            challenge_number=number,
                            task_expires_at=expires_at,
                            retry_delay=retry_delay,
                        )
                        logger.warning(
                            "Telegram rate-limited CAPTCHA delivery to user %s; "
                            "retrying after %s seconds",
                            telegram_id,
                            exc.retry_after,
                        )
                    continue
                except (TelegramForbiddenError, TelegramBadRequest) as exc:
                    retry_delay = timedelta(minutes=30)
                    await service.defer_failed_delivery(
                        telegram_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                        retry_delay=retry_delay,
                    )
                    logger.warning(
                        "Telegram rejected CAPTCHA delivery to user %s (%s); "
                        "the same challenge will be retried after %s minutes",
                        telegram_id,
                        type(exc).__name__,
                        int(retry_delay.total_seconds() // 60),
                    )
                    continue
                except Exception:
                    await service.mark_delivery_uncertain(
                        telegram_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                    )
                    logger.exception(
                        "CAPTCHA delivery outcome is uncertain for user %s; "
                        "automatic resend disabled to avoid duplicate challenges",
                        telegram_id,
                    )
                    continue

                try:
                    saved = await _persist_message_id(
                        service,
                        telegram_id,
                        sent.message_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                    )
                except Exception:
                    # Telegram accepted the message. Do not invalidate the challenge:
                    # retrying the same number is safer than silently replacing it.
                    pending_persistence[telegram_id] = (
                        number,
                        expires_at,
                        sent.message_id,
                    )
                    logger.exception(
                        "Challenge %s for user %s was sent but its message ID "
                        "could not be persisted; will retry persistence without "
                        "sending another copy",
                        number,
                        telegram_id,
                    )
                    continue

                if not saved:
                    logger.warning(
                        "Challenge %s for user %s was sent but is no longer pending",
                        number,
                        telegram_id,
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("CAPTCHA scheduler iteration failed")

        await asyncio.sleep(interval)
