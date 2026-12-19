"""자동 파이프라인의 profile — **판을 쌓는다**(ADR 0016 의 2).

profile 하나는 「어느 인자를 어떻게 훑을까」(`factors` · `method` · `samples` · `seed` ·
`constraints` · `outputs`)다. 레시피와 해석 조건은 담지 않는다 — 그것은 과제에 이어진 작업의
현재 버전에서 읽는다. 엔진은 id 만 고르고, 조건은 여기 있다.

**고치면 새 판이다.** 이미 낸 실행은 제 판을 가리켜야 「그때 무엇으로 돌았나」 를 되짚는다.
한 줄을 덮어쓰면 엔진이 받은 `inputs[].sha256` 이 가리키는 내용이 사라진다.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AutoProfile(Base):
    """profile 의 머리 — slug · 제목 · 켜짐 · 현재 판."""

    __tablename__ = "auto_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    """엔진이 고르는 id(`profile`). 규칙에 적히므로 **바꾸지 않는다** — 바꾸면 규칙이
    끊긴다."""
    title: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    """켠 것만 `auto_profiles` 에 나온다(D5). **만들면 꺼져 있다** — 만들다 만 것이 엔진에
    보이면 안 된다. 끄면 새 확인 · 제출만 막히고 이미 도는 실행은 그대로 간다."""
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    """현재 판 — `auto_profile_versions` 의 가장 큰 판과 같다."""
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AutoProfileVersion(Base):
    """profile 의 한 판 — 내용과 그 해시. 한 번 쓰면 고치지 않는다."""

    __tablename__ = "auto_profile_versions"
    __table_args__ = (
        UniqueConstraint("profile_id", "version", name="uq_auto_profile_versions_pair"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("auto_profiles.id", ondelete="CASCADE"),
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    """`factors` · `method` · `samples` · `seed` · `constraints` · `outputs`."""
    content_sha256: Mapped[str] = mapped_column(String(64))
    """키를 정렬한 `body` JSON 의 해시 — `inputs[]` 의 `compcore_profile` 이 싣는다."""
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
