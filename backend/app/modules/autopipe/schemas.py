"""자동 파이프라인의 요청 · 응답 모양(ADR 0016)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.doe.schemas import FactorIn


class AutoProfileBody(BaseModel):
    """profile 한 판의 내용 — DOE 생성 요청에서 레시피 · 조건을 뺀 것과 같은 칸이다.

    표 방식(`table`)은 받지 않는다 — 점마다 값을 적어야 해 profile 하나를 여러 작업에 걸 수
    없다."""

    factors: list[FactorIn] = Field(default_factory=list, max_length=40)
    """훑을 인자 — 이름은 과제에 이어진 작업의 도면 변수와 맞아야 한다(확인 때 본다). 비면 지금
    도면 그대로 설계점 하나다."""
    method: Literal["factorial", "lhs", "sobol"] = "factorial"
    samples: int = Field(default=20, ge=1, le=100000)
    """LHS · Sobol 의 표본 수. 상한은 확인 때 서버 설정(`doe_max_samples`)으로 본다."""
    seed: int = 1
    constraints: list[str] = Field(default_factory=list, max_length=20)
    outputs: list[Literal["midsurface"]] = Field(default_factory=list)


class AutoProfileIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    """엔진이 고르는 id — 소문자 · 숫자 · `-`. 만든 뒤에는 바꾸지 않는다."""
    title: str = Field(min_length=1, max_length=120)
    body: AutoProfileBody


class AutoProfilePatch(BaseModel):
    """제목만 바꾸면 판이 그대로고, 내용(`body`)을 바꾸면 새 판이 생긴다."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    body: AutoProfileBody | None = None


class AutoProfileEnabledIn(BaseModel):
    enabled: bool


class AutoProfileVersionOut(BaseModel):
    version: int
    body: dict[str, Any]
    content_sha256: str
    created_at: datetime
    created_by: str | None = None


class AutoProfileOut(BaseModel):
    id: uuid.UUID
    slug: str
    title: str
    enabled: bool
    version: int
    current: AutoProfileVersionOut
    created_at: datetime
    updated_at: datetime


class AutoServiceOut(BaseModel):
    """관리 화면의 서비스 계정 상태 — 무엇이 빠져 `service_identity` 가 거짓인지 보인다."""

    email: str
    """`.env` 의 `AUTO_SERVICE_EMAIL`. 비면 자동 파이프라인이 꺼져 있다."""
    account: Literal["missing", "inactive", "active", "unset"]
    service_identity: bool


class AutoProfileEntryOut(BaseModel):
    """`auto_profiles` 의 profile 하나 — 엔진이 규칙에 적을 id 와 판."""

    id: str
    title: str
    version: int
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    """앞 단계에서 받아야 하는 것 — 형상 DOE 는 첫 단계라 없다."""
    sync: bool = False
    outputs: list[str] = Field(default_factory=list)


class AutoCatalogOut(BaseModel):
    app_version: str
    service_identity: bool
    profiles: list[AutoProfileEntryOut]
