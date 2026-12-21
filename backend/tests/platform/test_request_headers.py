"""아무나 적는 요청 머리 하나가 기록을 깨지 않는다(SP ADR 0123 B1).

들어온 `X-Request-ID` 를 검사 없이 쓰던 때는 41자 넘는 값 하나로 감사 · 접근 로그 · 요청 시간
기록의 요청 ID 칸(40자)에 값이 안 들어갔다 — 감사를 남기는 쓰기가 500 이었고, 접근 로그 줄이
빠졌고, 같은 워커의 요청 시간 기록이 남의 것까지 묶음째 버려졌다. UTF-8 이 아닌 `User-Agent`,
칸보다 긴 원격 주소도 접근 로그 줄을 통째로 뺐다.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.types import Message

from app.database import SessionLocal
from app.modules.audit.models import AccessLog, AuditEntry, RequestTiming
from app.shared.request_timing import writer
from tests.platform.conftest import Signed


def test_긴_요청_ID_를_붙여도_쓰기가_서고_감사와_접근_로그가_남는다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    """감사 · 접근 로그의 요청 ID 칸은 40자다. 64자 머리를 그대로 쓰던 때는 감사 저장이 실패해
    쓰기 자체가 500 이었고, 그 요청은 접근 로그에도 안 남았다. 모양이 아닌 ID 는 새로
    만든다."""
    long_id = "a" * 64
    slug = f"rid-{uuid.uuid4().hex[:8]}"
    made = client.post(
        "/api/workspaces",
        json={"slug": slug, "name": "요청 ID 팀"},
        headers={**admin.headers, "X-Request-ID": long_id},
    )
    assert made.status_code == 201, made.text
    rid = made.headers["X-Request-ID"]
    assert rid != long_id and 0 < len(rid) <= 40
    db.expire_all()
    [entry] = db.scalars(
        select(AuditEntry).where(
            AuditEntry.action == "workspace.created",
            AuditEntry.target_id == uuid.UUID(made.json()["id"]),
        )
    )
    assert entry.request_id == rid
    logged = db.scalars(select(AccessLog.request_id).where(AccessLog.request_id == rid))
    assert list(logged) == [rid]


def _raw_login(headers: list[tuple[bytes, bytes]], remote: tuple[str, int]) -> int:
    """없는 아이디로 로그인 하나를 **ASGI 로 손으로** 보낸다 — 답의 상태 코드.

    시험 클라이언트(httpx)는 머리 값을 글자로 다시 지어 보내 UTF-8 이 아닌 바이트를 못 싣고,
    원격 주소(`scope["client"]`)도 못 바꾼다."""
    from app.main import app

    body = json.dumps(
        {"email": f"nobody-{uuid.uuid4().hex[:8]}@example.local", "password": "x"}
    ).encode()
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/auth/login",
        "raw_path": b"/api/auth/login",
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            *headers,
        ],
        "client": remote,
        "server": ("testserver", 80),
        "state": {},
    }
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return int(next(one["status"] for one in sent if one["type"] == "http.response.start"))


def _logged(db: Session, request_id: str) -> list[AccessLog]:
    db.expire_all()
    return list(db.scalars(select(AccessLog).where(AccessLog.request_id == request_id)))


def test_UTF8_이_아닌_User_Agent_를_단_로그인도_접근_로그에_남는다(
    client: TestClient, db: Session
) -> None:
    """`User-Agent` 는 아무나 적는다 — 서버(h11)도 nginx 도 UTF-8 이 아닌 바이트(obs-text)를
    그대로 넘긴다. 엄격하게 풀던 때는 그 머리 하나로 줄이 통째로 빠져, 남의 아이디에 비밀번호를
    대입하는 사람이 제 시도를 접근 로그에서 뺄 수 있었다."""
    rid = f"ua-{uuid.uuid4().hex[:8]}"
    status = _raw_login(
        [(b"x-request-id", rid.encode()), (b"user-agent", b"\xff\xfeprobe")],
        ("127.0.0.1", 1234),
    )
    assert status == 401
    [row] = _logged(db, rid)
    assert (row.action, row.status_code) == ("LOGIN", 401)
    # 못 푸는 바이트만 바꿔 읽는다 — 나머지는 그대로 남는다.
    assert row.user_agent == "\ufffd\ufffdprobe"


@pytest.mark.parametrize(
    "remote",
    [
        "x" * 60,
        # 주소로는 맞는데 칸보다 길다 — IPv6 의 범위 표시(`%…`)는 길이 제한이 없다.
        "fe80::1%" + "a" * 60,
    ],
)
def test_칸보다_긴_원격_주소를_단_로그인도_접근_로그에_남는다(
    client: TestClient, db: Session, remote: str
) -> None:
    """프록시를 믿는 설치는 서버(uvicorn)가 `X-Forwarded-For` 의 맨 앞 값을 검사 없이 원격
    주소로 적는다. 그대로 넣던 때는 원격 주소 칸(45자)보다 긴 값 하나로 그 요청의 줄이
    빠졌다."""
    rid = f"ip-{uuid.uuid4().hex[:8]}"
    assert _raw_login([(b"x-request-id", rid.encode())], (remote, 1234)) == 401
    [row] = _logged(db, rid)
    assert row.action == "LOGIN"
    assert row.client_ip == remote[:45]


def test_보통_원격_주소는_그대로_남는다(client: TestClient, db: Session) -> None:
    rid = f"ip-{uuid.uuid4().hex[:8]}"
    assert _raw_login([(b"x-request-id", rid.encode())], ("10.1.2.3", 1234)) == 401
    [row] = _logged(db, rid)
    assert row.client_ip == "10.1.2.3"
    assert row.user_agent is None


def test_요청_시간_기록의_한_줄이_칸에_안_맞아도_같은_묶음의_다른_줄은_남는다(
    db: Session,
) -> None:
    """묶음을 한 문장으로 넣다 실패하면 묶음째 버리던 때는, 요청 하나의 머리(41자 넘는 요청
    ID)로 그 워커의 몇 초치 기록이 남의 것까지 사라졌다. 한 줄씩 다시 넣어 나쁜 줄만 버린다."""
    writer.flush()  # 앞 시험이 맡겨 둔 줄을 먼저 비운다 — 아래 셈에 섞이지 않게
    route = f"/api/timing-probe/{uuid.uuid4().hex[:8]}"

    def row(request_id: str) -> dict[str, Any]:
        return {
            "created_at": datetime.now(UTC),
            "method": "GET",
            "route": route,
            "path": route,
            "status_code": 200,
            "duration_ms": 1,
            "response_bytes": 1,
            "content_type": None,
            "user_id": None,
            "request_id": request_id,
        }

    writer.add(SessionLocal, row("ok-1"))
    writer.add(SessionLocal, row("x" * 64))
    writer.add(SessionLocal, row("ok-2"))
    assert writer.flush() == 2
    db.expire_all()
    got = db.scalars(select(RequestTiming.request_id).where(RequestTiming.route == route))
    assert sorted(one or "" for one in got) == ["ok-1", "ok-2"]
