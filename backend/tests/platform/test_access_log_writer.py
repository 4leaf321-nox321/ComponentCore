"""접근 로그 — **이벤트 루프 위에서 DB 를 만지지 않는다**(SP ADR 0123 B4).

요청마다 루프 위에서 세션을 열어 커밋하던 때는, 몰림으로 워커의 DB 연결이 다 나간 순간 쓰기
하나의 접근 로그가 연결을 기다리며(최대 30초) 그 워커의 루프 전체를 세웠다 — 헬스체크 · 다
끝난 응답의 전송까지. 이제 루프는 줄을 맡기기만 하고, 따로 도는 스레드가 몇 초마다 모아 넣는다.

시험은 보통 접근 로그를 그 자리에서 넣는다(`tests/conftest.py`) — 여기서는 그것을 끄고 본다.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.modules.audit.models import AccessLog
from app.shared.access_log import writer
from app.shared.request_timing import BatchWriter


def _on_loop() -> bool:
    """지금 이 스레드에서 이벤트 루프가 돌고 있나 — 루프 위에서 DB 를 기다리면 그 워커의 모든
    요청이 선다."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_접근_로그는_루프_위에서_DB_를_안_만지고_모아서_넣는다(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """루프 위에서 세션을 열던 때는 연결 풀이 바닥난 순간 그 대기(최대 30초)가 워커의 모든
    요청을 세웠다. 이제 요청은 줄을 맡기기만 하고, 세션은 루프 밖(따로 도는 스레드)에서
    연다."""
    from app.main import app

    monkeypatch.setattr(writer, "immediate", False)
    opened: list[bool] = []

    def factory() -> Session:
        opened.append(_on_loop())
        return SessionLocal()

    monkeypatch.setattr(app.state, "session_factory", factory)

    got = client.post(
        "/api/auth/login",
        json={"email": f"nobody-{uuid.uuid4().hex[:8]}@example.local", "password": "x"},
    )
    assert got.status_code == 401, got.text
    rid = got.headers["x-request-id"]
    # 요청을 다 처리하고도 세션을 연 적이 없다 — 줄을 맡기기만 했다.
    assert opened == []
    count = select(func.count()).select_from(AccessLog).where(AccessLog.request_id == rid)
    assert db.scalar(count) == 0

    # 따로 도는 스레드가 할 일(여기서는 시험이 부른다) — 루프 밖에서 넣는다.
    assert writer.flush() == 1
    assert opened == [False]
    db.expire_all()
    row = db.scalars(select(AccessLog).where(AccessLog.request_id == rid)).one()
    assert (row.action, row.method, row.path, row.status_code) == (
        "LOGIN",
        "POST",
        "/api/auth/login",
        401,
    )
    assert row.user_id is None
    # 넣은 때가 아니라 요청이 끝난 때다.
    assert abs(datetime.now(UTC) - row.created_at) < timedelta(minutes=1)


def test_접근_로그_한_줄이_나빠도_같은_묶음의_다른_줄은_남는다(db: Session) -> None:
    """모아 넣으면 한 줄의 잘못이 묶음 전체를 버릴 수 있다 — 요청마다 넣던 때는 그 줄만 빠졌다.
    한 문장으로 못 넣으면 한 줄씩 다시 넣어 나쁜 줄만 버린다."""
    path = f"/api/access-probe/{uuid.uuid4().hex[:8]}"
    queue = BatchWriter(AccessLog, name="access-log-probe", label="접근 로그")
    queue.background = False

    def row(request_id: str, user_id: uuid.UUID | None = None) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "action": "API",
            "path": path,
            "method": "POST",
            "status_code": 200,
            "request_id": request_id,
            "client_ip": None,
            "user_agent": None,
            "created_at": datetime.now(UTC),
        }

    queue.add(SessionLocal, row("ok-1"))
    queue.add(SessionLocal, row("x" * 64))  # 요청 ID 칸(40자)에 안 맞는다
    queue.add(SessionLocal, row("ok-2", uuid.uuid4()))  # 없는 계정 — 외래키
    queue.add(SessionLocal, row("ok-3"))
    assert queue.flush() == 2
    got = db.scalars(select(AccessLog.request_id).where(AccessLog.path == path))
    assert sorted(one or "" for one in got) == ["ok-1", "ok-3"]
