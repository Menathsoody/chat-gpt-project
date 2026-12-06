"""Process supervision for the independent Telegram bot applications."""

from tg_system.supervisor.manager import ProcessManager, ProcessSnapshot
from tg_system.supervisor.registry import ProcessDefinition, default_registry

__all__ = [
    "ProcessDefinition",
    "ProcessManager",
    "ProcessSnapshot",
    "default_registry",
]
