import os
import sys

if os.name == "nt":
    os.system("")

_COLORS = {
    "cyan": "\033[36m",
    "blue": "\033[34m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "magenta": "\033[35m",
    "bold": "\033[1m",
    "dim": "\033[2m",
}
_RESET = "\033[0m"
_USE_COLOR = (
    sys.stdout.isatty()
    and "NO_COLOR" not in os.environ
    and os.environ.get("TERM") != "dumb"
)


def paint(text: str, color: str) -> str:
    if not _USE_COLOR or color not in _COLORS:
        return text
    return f"{_COLORS[color]}{text}{_RESET}"


def _emit(emoji: str, tag: str, message: str, color: str) -> None:
    print(f"{emoji} {paint(f'[{tag}]', color)} {message}", flush=True)


def launch(tag: str, message: str) -> None:
    _emit("🚀", tag, message, "magenta")


def info(tag: str, message: str) -> None:
    _emit("ℹ️", tag, message, "cyan")


def channel(tag: str, message: str) -> None:
    _emit("📺", tag, message, "blue")


def stats(tag: str, message: str) -> None:
    _emit("📊", tag, message, "green")


def mem(tag: str, message: str) -> None:
    _emit("🧠", tag, message, "cyan")


def ok(tag: str, message: str) -> None:
    _emit("✅", tag, message, "green")


def warn(tag: str, message: str) -> None:
    _emit("⚠️", tag, message, "yellow")


def error(tag: str, message: str) -> None:
    _emit("❌", tag, message, "red")


def bye(tag: str, message: str) -> None:
    _emit("👋", tag, message, "magenta")
