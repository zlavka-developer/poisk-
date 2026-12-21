import os

import pytest


@pytest.fixture
def no_claude_access(monkeypatch, tmp_path):
    """Компьютер, на котором доступа к Claude нет: ни ключа в переменных, ни входа `ant auth login`."""
    for name in list(os.environ):
        if name.startswith("ANTHROPIC_"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    return tmp_path
