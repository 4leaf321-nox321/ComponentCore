"""로그인 시도 제한 — **재우지 않고**, 계정이 있든 없든 **입력한 아이디마다** 센다
(SP ADR 0123 B2 · B8).

재우던 때(`time.sleep`, 2~30초)는 틀린 로그인이 몰리면 잠든 요청이 스레드 자리를 다 쥐어 서비스
전체가 멈췄고(B2), 계정 행에 세어 있는 아이디만 5번째부터 늦어 응답 시간으로 아이디가 있는지
갈렸다(B8). 막힌 동안은 비밀번호를 견주지 않고 곧바로 429 · `Retry-After` 다.

막는 시간은 시험에서 60초로 늘린다 — 기본 2초면 느린 기계에서 다음 요청 전에 풀릴 수 있다.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.auth import security
from app.modules.auth import services as auth_services
from app.modules.auth.models import LoginThrottle
from app.shared.errors import AppError
from tests.api.conftest import PASSWORD, Signed, make_user

THROTTLED = "CCR-AUTH-0021"
BUSY = "CCR-AUTH-0022"


@pytest.fixture(autouse=True)
def _long_block(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "login_delay_step_seconds", 60)
    monkeypatch.setattr(get_settings(), "login_delay_max_seconds", 120)


@pytest.fixture
def compared(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """비밀번호를 견준 횟수 — 막힌 동안은 늘지 않아야 한다."""
    calls: list[str] = []
    original = security.verify_password

    def counting(password: str, hashed: str) -> bool:
        calls.append(password)
        return original(password, hashed)

    monkeypatch.setattr(security, "verify_password", counting)
    yield calls


def _login(client: TestClient, email: str, password: str) -> Any:
    return client.post("/api/auth/login", json={"email": email, "password": password})


def _failures(db: Session, login_id: str) -> int | None:
    db.expire_all()
    found = db.scalar(
        select(LoginThrottle.failures).where(
            LoginThrottle.key == security.login_key(login_id.strip().lower())
        )
    )
    db.rollback()
    return found


def _fail(client: TestClient, email: str, times: int) -> None:
    for _ in range(times):
        got = _login(client, email, "wrong-password")
        assert got.status_code == 401, got.text


def test_있는_아이디는_문턱부터_곧바로_429이고_비밀번호를_견주지_않는다(
    client: TestClient, db: Session, compared: list[str]
) -> None:
    user = make_user(db, label="t", is_system_admin=False)
    _fail(client, user.email, 5)
    assert _failures(db, user.email) == 5
    compared.clear()

    blocked = _login(client, user.email, "wrong-password")
    assert blocked.status_code == 429, blocked.text
    body = blocked.json()["error"]
    assert body["code"] == THROTTLED
    wait = int(blocked.headers["Retry-After"])
    assert 0 < wait <= 60
    assert body["details"]["retry_after"] == wait
    # 맞는 비밀번호도 막힌 동안은 기다린다 — 견주지 않으므로 알 수 없다.
    right = _login(client, user.email, PASSWORD)
    assert right.status_code == 429
    assert right.json()["error"]["code"] == THROTTLED
    assert compared == []
    # 막힌 동안의 시도는 실패로 세지 않는다.
    assert _failures(db, user.email) == 5


def test_없는_아이디도_같은_문턱에서_같은_429(client: TestClient, db: Session) -> None:
    """계정 행에 세던 때는 없는 아이디가 늘 빨라 응답으로 있는 아이디가 갈렸다."""
    ghost = f"ghost-{uuid.uuid4().hex[:8]}@example.local"
    _fail(client, ghost, 5)
    blocked = _login(client, ghost, "wrong-password")
    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["error"]["code"] == THROTTLED
    assert blocked.headers["Retry-After"]


def test_공백과_대문자가_달라도_같은_아이디로_센다(client: TestClient, db: Session) -> None:
    user = make_user(db, label="c", is_system_admin=False)
    _fail(client, f"  {user.email.upper()} ", 3)
    assert _failures(db, user.email) == 3


def test_열쇠는_아이디의_HMAC이라_원문이_남지_않는다(client: TestClient, db: Session) -> None:
    """아이디 칸에 비밀번호를 잘못 치는 사람이 흔하다 — 그 비밀번호가 표에 평문으로 남지
    않게."""
    typed = f"MySecret-{uuid.uuid4().hex[:6]}"
    _fail(client, typed, 1)
    keys = list(db.scalars(select(LoginThrottle.key)))
    db.rollback()
    assert security.login_key(typed.lower()) in keys
    assert not any(typed.lower() in key or typed in key for key in keys)
    assert all(len(key) == 64 for key in keys)


def test_맞는_비밀번호로_들어오면_실패를_지운다(client: TestClient, db: Session) -> None:
    user = make_user(db, label="ok", is_system_admin=False)
    _fail(client, user.email, 3)
    assert _login(client, user.email, PASSWORD).status_code == 200
    assert _failures(db, user.email) is None


def test_관리자가_비밀번호를_초기화하면_막힘이_풀린다(
    client: TestClient, db: Session, admin: Signed
) -> None:
    user = make_user(db, label="reset", is_system_admin=False)
    _fail(client, user.email, 5)
    assert _login(client, user.email, PASSWORD).status_code == 429
    reset = client.post(f"/api/accounts/{user.id}/reset-password", headers=admin.headers)
    assert reset.status_code == 200, reset.text
    temporary = reset.json()["temporary_password"]
    assert _login(client, user.email, temporary).status_code == 200


def test_창이_지나면_처음부터_센다(client: TestClient, db: Session) -> None:
    user = make_user(db, label="w", is_system_admin=False)
    _fail(client, user.email, 4)
    db.execute(
        update(LoginThrottle)
        .where(LoginThrottle.key == security.login_key(user.email))
        .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db.commit()
    _fail(client, user.email, 1)
    assert _failures(db, user.email) == 1
    # 문턱 전이라 다음 시도도 견준다.
    assert _login(client, user.email, PASSWORD).status_code == 200


def test_한_프로세스에서_같은_아이디는_둘_모두는_여덟까지만_동시에_확인한다() -> None:
    """넘으면 기다리지 않고 곧바로 429 — 기다리게 하면 그 기다림이 다시 스레드를 쥔다."""
    slots = auth_services._LoginSlots()
    with slots.hold("a"), slots.hold("a"):
        with pytest.raises(AppError) as refused, slots.hold("a"):
            pass  # pragma: no cover - 위에서 막힌다
        assert refused.value.status == 429
        assert refused.value.code == BUSY
        assert refused.value.headers == {"Retry-After": "1"}
        # 다른 아이디는 자리가 남아 있다.
        with slots.hold("b"):
            pass
    held = [slots.hold(f"k{index}") for index in range(auth_services.LOGIN_SLOTS)]
    for one in held:
        one.__enter__()
    try:
        with pytest.raises(AppError), slots.hold("other"):
            pass  # pragma: no cover - 위에서 막힌다
    finally:
        for one in held:
            one.__exit__(None, None, None)
    # 다 놓으면 다시 받는다.
    with slots.hold("other"):
        pass
