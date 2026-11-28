import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from monitor.config import load_config  # noqa: E402
from monitor.db import Database  # noqa: E402


@pytest.fixture
def cfg():
    c = load_config()
    c["monitoramento"]["serpapi"]["buscas_por_mes"] = 100000
    return c


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SERPAPI_KEY", "teste")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.delenv("DUFFEL_TOKEN", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
