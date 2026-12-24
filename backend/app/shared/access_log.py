"""접근 로그 미들웨어 — 상태를 바꾸는 요청과 로그인만 남긴다.

기록은 요청 처리와 별개 세션에서 한다. 로그를 남기다 실패해도 사용자의 요청은 성공해야 한다.
**줄은 모아 넣는다**(`writer`, 아래) — 요청 시간 기록과 같은 틀(`shared/request_timing.py`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.database import SessionLocal
from app.modules.audit.models import AccessLog
from app.shared.request_context import get_request_id
from app.shared.request_timing import BatchWriter

logger = logging.getLogger(__name__)

#: 접근 로그 줄을 **모아서** 넣는다 — 요청 시간 기록과 같은 틀(`shared/request_timing.py`).
#:
#: 요청마다 루프 위에서 세션을 열어 커밋하던 때는, 몰림으로 워커의 DB 연결이 다 나간 순간
#: 쓰기 하나의 접근 로그가 연결을 기다리며(최대 30초) **이벤트 루프 전체를** 세웠다 —
#: 헬스체크 · 다 끝난 응답의 전송까지 멈추고, 다른 요청이 쓴 연결을 돌려주는 일도 루프가 해야
#: 해서 대개 30초를 다 채웠다. 기다린 끝의 시간 초과도 삼켜 그 줄조차 안 남았다(SP ADR 0123
#: B4). 이제 루프는 줄을 맡기기만 하고 따로 도는 스레드가 몇 초마다 넣는다 — 화면에는 몇 초
#: 늦게 보이고, 프로세스가 죽으면 마지막 몇 초가 사라진다.
writer = BatchWriter(AccessLog, name="access-log", label="접근 로그")

#: 인증 의존성이 scope 에 남기는 키. 미들웨어는 인증보다 **바깥**에 있어서 스스로는 누가
#: 불렀는지 알 수 없다.
USER_ID_SCOPE_KEY = "app_user_id"

_RECORDED_METHODS = {"POST", "PATCH", "PUT", "DELETE"}

#: 남기지 않을 경로. **폴링 경로를 만들면 여기에 더한다** — 안 더하면 표가 그 한 줄로 찬다.
_SKIP = ("/api/health", "/api/health/ready")


def _action(path: str) -> str:
    if path.endswith("/auth/login"):
        return "LOGIN"
    if path.endswith("/auth/logout"):
        return "LOGOUT"
    return "API"


def _client_ip(client: Any) -> str | None:
    """원격 주소 — **칸(`access_logs.client_ip`, 45자)에 맞게 자른다.**

    프록시를 믿는 설치는 서버(uvicorn)가 `X-Forwarded-For` 의 맨 앞 값을 **검사 없이** 원격
    주소로 적는다 — 누구나 적는 머리다. 그대로 넣던 때는 칸보다 긴 값 하나로 그 요청의 줄이
    빠져, 남의 아이디에 비밀번호를 대입하는 사람이 제 시도를 접근 로그에서 뺄 수 있었다(SP ADR
    0123 B1). 주소 모양이면 그대로 두는 것으로는 모자란다 — IPv6 의 범위 표시(`fe80::1%…`)는
    주소로 맞으면서 길이 제한이 없다. 그래서 모양은 보지 않고 자르기만 한다."""
    if not client or not client[0]:
        return None
    return str(client[0])[:45]


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        method = str(scope.get("method", ""))
        status_holder = {"status": 0}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(message["status"])
            await send(message)

        await self.app(scope, receive, send_wrapper)

        if not path.startswith("/api/") or path in _SKIP or method not in _RECORDED_METHODS:
            return

        try:
            headers = dict(scope.get("headers") or {})
            # 아무나 적는 머리다 — UTF-8 로 못 푸는 바이트(서버 · nginx 가 그대로 넘긴다)는
            # 바꿔 읽는다. 엄격하게 풀던 때는 그 머리 하나로 줄이 통째로 빠졌다(SP ADR 0123
            # B1).
            agent = (headers.get(b"user-agent") or b"").decode("utf-8", "replace")
            # 세션 공장을 app.state 에서 가져온다 — 테스트가 자기 DB 로 바꿔 끼운다.
            factory = getattr(scope["app"].state, "session_factory", SessionLocal)
            # **DB 는 여기서 안 만진다** — 맡기기만 한다(`writer`).
            writer.add(
                factory,
                {
                    "user_id": scope.get(USER_ID_SCOPE_KEY),
                    "action": _action(path),
                    "path": path[:300],
                    "method": method,
                    "status_code": status_holder["status"],
                    "request_id": get_request_id(),
                    "client_ip": _client_ip(scope.get("client")),
                    "user_agent": agent[:300] or None,
                    # 넣는 때가 아니라 **요청이 끝난 때**다 — 몇 초씩 모아 넣는다.
                    "created_at": datetime.now(UTC),
                },
            )
        except Exception:
            logger.exception("접근 로그 기록 실패 (%s %s)", method, path)
