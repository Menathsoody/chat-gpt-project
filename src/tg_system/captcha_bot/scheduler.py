"""Single asynchronous scheduler for all CAPTCHA participants."""

import asyncio
import logging

from aiogram import Bot

from tg_system.captcha_bot.service import CaptchaService

logger = logging.getLogger(__name__)


async def run_scheduler(bot: Bot, service: CaptchaService, interval: float = 5.0) -> None:
    """Issue due tasks and close expired ones until cancelled."""
    if interval <= 0:
        raise ValueError("Scheduler interval must be positive")

    while True:
        try:
            for item in await service.expire_due():
                chat_id = item["telegram_id"]
                if chat_id is None:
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
                except Exception:
                    await service.defer_failed_delivery(
                        telegram_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                    )
                    logger.exception(
                        "Could not send CAPTCHA challenge to user %s", telegram_id
                    )
                    continue

                try:
                    saved = await service.set_task_message_id(
                        telegram_id,
                        sent.message_id,
                        challenge_number=number,
                        task_expires_at=expires_at,
                    )
                except Exception:
                    # Telegram accepted the message. Do not invalidate the challenge:
                    # retrying the same number is safer than silently replacing it.
                    logger.exception(
                        "Challenge %s for user %s was sent but its message ID "
                        "could not be persisted; delivery may be repeated",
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
