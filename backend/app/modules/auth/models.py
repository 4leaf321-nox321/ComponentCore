"""refresh 토큰 — 폐기할 수 있어야 하므로 JWT 가 아니라 DB 의 한 행이다.

원문은 어디에도 저장하지 않는다. sha256 해시만 둔다.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("refresh_tokens.id", ondelete="SET NULL"),
        nullable=True,
    )
    """회전 이력. 폐기된 토큰이 다시 쓰이면 탈취 신호로 볼 수 있다 — 그 판정에 "방금
    회전한 것인가" 를 물으려면 사슬이 필요하다(services.rotate_refresh)."""

    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)


class PersonalAccessToken(Base):
    """스크립트 · MCP(AI) 가 API 를 부를 때 쓰는 자격 증명.

    사람 세션(refresh)과 기계 자격(PAT)은 수명과 폐기 방식이 다르므로 표를 나눈다. 원문은
    저장하지 않는다 — sha256 해시만.
    """

    __tablename__ = "personal_access_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    """어디에 쓰는 토큰인지 — 폐기할 때 이것만 보고 판단한다. 버전 출처에도 남는다."""
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default='["read"]')
    """`read` 는 조회, `write` 는 만들고 고치기(작업 · 버전 · 지그 생성 · 승격). 기본은
    읽기뿐."""
    prefix: Mapped[str] = mapped_column(String(64), index=True)
    """평문의 앞자리 — 목록에서 어느 토큰인지 알아보는 용도."""
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SsoUsedJti(Base):
    """포털 launch 토큰의 `jti` — **한 번만 쓴다.** 워커가 여럿이라 메모리 집합으로 막으면
    같은 토큰을 다른 워커로 다시 보내는 재생이 통과한다(ReportArchive 와 같은 까닭). 만료가
    지난 줄은 다음 로그인 때 지운다."""

    __tablename__ = "sso_used_jti"

    jti: Mapped[str] = mapped_column(String(128), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class LoginThrottle(Base):
    """**입력한 로그인 아이디마다** 잇단 실패와 다음 시도를 받을 때 — 로그인 시도 제한
    (SP ADR 0123 B2 · B8).

    실패를 계정 행(`users.failed_logins`)에 세고 그 요청의 스레드를 재워(`time.sleep`, 2~30초)
    늦추던 때는 둘이 샜다. 아는 아이디 하나에 틀린 비밀번호를 동시에 수백 번 보내면 잠든 요청이
    프로세스의 스레드 자리(40)를 다 쥐어 화면 · MCP · 헬스체크가 모두 멈췄고(B2), 늦추기가 있는
    계정에만 걸려 5번째 응답이 2초 늦으면 그 아이디가 있다는 것이 샜다(B8). 이제 **자지 않고**
    `blocked_until` 전의 시도를 비밀번호를 견주지 않고 곧바로 429(`Retry-After`)로 돌려보내며,
    계정이 **있든 없든 입력한 아이디로** 센다.

    **메모리가 아니라 DB 에 둔다** — 워커(프로세스)가 여럿이면 메모리로 세는 문턱과 막는 시간이
    그 수만큼 무르다. 아이디는 원문 대신 HMAC(`security.login_key`)을 둔다 — 아이디 칸에
    비밀번호를 잘못 친 사람의 비밀번호가 표에 평문으로 남지 않게. `expires_at` 이 지난 줄은
    다음 실패가 지운다.
    """

    __tablename__ = "login_throttles"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    failures: Mapped[int] = mapped_column(Integer)
    """창(`LOGIN_FAILURE_WINDOW_MINUTES`) 안에서 잇단 실패 수 — 창이 지나 실패하면 처음부터."""
    blocked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    """이때 전의 시도는 비밀번호를 견주지 않고 429. 문턱(`LOGIN_DELAY_AFTER`) 전에는
    비어 있다."""
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    """이때가 지나면 이 줄은 뜻이 없다 — 마지막 실패 + 창(막는 동안보다 이르지 않게)."""
