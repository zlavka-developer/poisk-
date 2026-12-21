"""Как бот выбирает, кто разбирает сайты: Claude (доступ задан) или правила (ключа нет)."""

import subprocess
import sys
from pathlib import Path

import pytest

import bot as bot_module
from analysis import CLAUDE_VARIABLES, claude_configured
from rules import Rules

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.usefixtures("no_claude_access")


async def test_rules_without_access():
    assert not claude_configured()
    analyst = bot_module.choose_analyst()
    assert isinstance(analyst, Rules)
    assert analyst.name == "" and "без Claude" in analyst.about
    await analyst.close()


async def test_claude_with_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-test")
    analyst = bot_module.choose_analyst()
    assert analyst.name == "Claude" and analyst.about == "Модель Claude: claude-test"
    await analyst.close()


@pytest.mark.parametrize("name", CLAUDE_VARIABLES)
def test_any_variable_means_access(monkeypatch, name):
    monkeypatch.setenv(name, "value")
    assert claude_configured()
    # Пустая переменная (в Railway её легко создать случайно) — всё равно что её нет
    monkeypatch.setenv(name, "  ")
    assert not claude_configured()


async def test_empty_profile_folder_means_rules(no_claude_access):
    """Папка входа есть, а самого входа нет (например, после выхода из аккаунта)."""
    folder = no_claude_access / ("AppData/Anthropic" if sys.platform == "win32" else ".config/anthropic")
    folder.mkdir(parents=True)
    assert claude_configured()
    assert isinstance(bot_module.choose_analyst(), Rules)


def test_anthropic_is_not_loaded_without_key():
    """Библиотека anthropic занимает около 50 МБ памяти: без ключа платить за неё незачем."""
    code = "import sys, bot; bot.choose_analyst(); print('anthropic' in sys.modules, 'claude_ai' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "False False", done.stderr
