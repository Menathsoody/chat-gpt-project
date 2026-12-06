"""Allow-listed process definitions.

Only these fixed Python module entry points may be launched by the supervisor.
No command text is accepted from Telegram users or the database.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProcessDefinition:
    """A managed application and its fixed launch arguments."""

    name: str
    module: str
    args: tuple[str, ...] = ()


def default_registry() -> dict[str, ProcessDefinition]:
    """Return the four independently managed Telegram bot applications."""
    definitions = (
        ProcessDefinition("blackjack", "tg_system.blackjack_bot"),
        ProcessDefinition("companion", "tg_system.ai_companion_bot"),
        ProcessDefinition("anonymous", "tg_system.anonymous_bot"),
        ProcessDefinition("captcha", "tg_system.captcha_bot"),
    )
    return {definition.name: definition for definition in definitions}
