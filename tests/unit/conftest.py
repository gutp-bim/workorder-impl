from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_bos import FakeBos, forget  # noqa: E402

from workorder import state  # noqa: E402
from workorder.auth import Auth  # noqa: E402


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    for name in ("INTAKE_POINTS", "WO_DB_PATH", "BUILDING_OS_TOKEN", "BUILDING_OS_TOKEN_URL",
                 "WO_AUTH_ISSUER", "WO_AUTH_CLIENT_ID", "WO_AUTH_JWKS_URL", "PORTAL_API_URL", "SMTP_HOST",
                 "WO_EXPORT_DIR", "WO_SYNTHETIC", "WO_VERSION",
                 "AUTO_WORK_TYPE_MAP", "AUTO_START_TIMEOUT_MIN", "AUTO_MAX_TIMEOUTS",
                 "AUTO_CHECK_INTERVAL_SEC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WO_AUTH", "off")  # 認証は test_auth.py で確かめる
    forget()
    state.auth = Auth()
    yield
    forget()


@pytest.fixture
def bos():
    fake = FakeBos()
    fake.url = fake.start()
    yield fake
    fake.stop()
