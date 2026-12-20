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


class AutoProfilePreviewOut(BaseModel):
    """저장하기 전에 본 profile 내용 — 저장 때와 같은 검사를 거친 모양 · 해시 · 설계점 수.
    **아무것도 저장하지 않는다.**"""

    body: dict[str, Any]
    """저장될 모양(제약은 읽어 고친 글, `outputs` 는 정렬)."""
    content_sha256: str
    """저장되면 이 판의 해시 — 지금 판과 같으면 저장해도 판이 오르지 않는다."""
    points: int
    """제약을 거르기 전 설계점 수(`cost.points` 와 같은 셈)."""
    max_points: int
    max_samples: int
    warnings: list[str]
    """저장은 되지만 엔진이 걸면 확인에서 막힐 것 — 서버 설정의 상한은 바뀔 수 있어 막지
    않고 알리기만 한다."""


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
    points: int
    """지금 판으로 걸면 만들 설계점 수 — `auto_profiles` 의 `cost.points` 와 같은 셈."""
    created_at: datetime
    updated_at: datetime


class AutoServiceOut(BaseModel):
    """관리 화면의 서비스 계정 상태 — 무엇이 빠져 `service_identity` 가 거짓인지 보인다."""

    email: str
    """`.env` 의 `AUTO_SERVICE_EMAIL`. 비면 자동 파이프라인이 꺼져 있다."""
    account: Literal["missing", "inactive", "active", "unset"]
    service_identity: bool
    share_problem: str | None = None
    """공유 폴더가 왜 안 되는지(표지 `.compcore-share` · 쓰기 권한). null 이면 된다 — 안 되면
    `auto_check` 가 `infra`/`share` 로 막는다."""


class AutoProfileEntryOut(BaseModel):
    """`auto_profiles` 의 profile 하나 — 엔진이 규칙에 적을 id 와 판."""

    id: str
    title: str
    version: int
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    """앞 단계에서 받아야 하는 것 — 형상 DOE 는 첫 단계라 없다."""
    sync: bool = False
    outputs: list[str] = Field(default_factory=list)
    cost: dict[str, Any] | None = None
    """대략치 — 포털의 그림자 모드가 「무엇을 얼마나 냈을지」 세는 데 쓴다. 형상 DOE 는 설계점
    수(`points`, 제약을 거르기 전)를 싣는다. 걸리는 시간은 도면마다 달라 싣지 않는다."""


class AutoCatalogOut(BaseModel):
    app_version: str
    service_identity: bool
    profiles: list[AutoProfileEntryOut]


class AutoSubject(BaseModel):
    """엔진이 넘기는 대상 — 과제 key(과제코드) · 개발 단계 · 앱별 id. **받은 글자 그대로**
    돌려주고 견준다. 모르면 null 이고, 짐작해서 채우지 않는다."""

    project: str | None = Field(default=None, max_length=200)
    revision: str | None = Field(default=None, max_length=40)
    refs: dict[str, Any] = Field(default_factory=dict)


class AutoCheckIn(BaseModel):
    subject: AutoSubject
    profile: str = Field(min_length=1, max_length=64)
    upstream: dict[str, Any] | None = None
    """앞 단계의 결과 봉투 — 형상 DOE 는 첫 단계라 쓰지 않는다."""


#: 계약의 `missing[].kind` — 규격 01 의 표 그대로.
MissingKind = Literal["project_key", "revision", "input", "human_input", "infra", "permission"]


class MissingOut(BaseModel):
    kind: MissingKind
    name: str
    why: str


class InputOut(BaseModel):
    kind: str
    ref: str
    sha256: str


class AutoCheckOut(BaseModel):
    ready: bool
    missing: list[MissingOut]
    inputs: list[InputOut]


class AutoSubmitIn(AutoCheckIn):
    idem_key: str = Field(min_length=1, max_length=200)
    """엔진이 지은 64자 소문자 16진수 — 모양은 서비스가 본다(`bad_request` 로 답하려고)."""


#: 자동 실행의 상태 — 계약의 다섯 낱말(ADR 0016 의 7).
RunState = Literal["queued", "running", "done", "failed", "cancelled"]


class AutoSubmitOut(BaseModel):
    run_ref: str
    """스터디 id — `auto_status` · `auto_result` 가 받는다."""
    state: RunState
    created: bool
    """새로 만들었나. 같은 키로 다시 오면 false 이고 같은 `run_ref` 다."""


class AutoStatusOut(BaseModel):
    state: RunState
    progress: float | None = None
    """(성공한 점 + 실패한 점) ÷ 전체 — 0 ~ 1."""
    detail: str | None = None
    """사람이 읽을 한 줄 — `failed` · `cancelled` 면 까닭, 내보내기를 다시 시도하는 중이면 그
    까닭."""
    updated_at: str | None = None


class AutoMetricOut(BaseModel):
    name: str
    label: str
    unit: str
    """늘 채운다 — 개수는 「개」(계약 3.3)."""
    value: int | float


class ArtifactRefOut(BaseModel):
    kind: str
    location: str


class AutoResultOut(BaseModel):
    """결과 봉투(ADR 0016 의 8) — 설계점 표는 싣지 않는다(봉투 100만 자 상한)."""

    run_ref: str
    subject: dict[str, Any]
    """첫 `auto_submit` 이 받은 그대로에 `refs.compcore`(작업 id)를 더한 것."""
    profile: str
    app_version: str
    verdict: Literal["pass", "fail", "marginal", "unknown"]
    metrics: list[AutoMetricOut]
    artifacts: list[ArtifactRefOut]
    inputs: list[InputOut]
    notes: list[str]
    finished_at: str


class AutoAdminCheckIn(BaseModel):
    """관리 화면의 「이 과제로 확인」 — 엔진의 `auto_check` 와 같은 검사를 사람이 미리 본다.
    **꺼진 profile 도** 본다(켜기 전에 맞춰 보려고)."""

    project: str = Field(min_length=1, max_length=200)
    profile: str = Field(min_length=1, max_length=64)


class AutoRunRowOut(BaseModel):
    """관리 화면의 자동 실행 한 줄 — 엔진이 받는 `auto_status` 와 같은 상태에 사람이 볼
    것(과제 · 작업 · 점 수)을 더한다."""

    run_ref: str
    name: str
    project: str | None
    revision: str | None
    profile: str
    """`slug@판`."""
    work_id: uuid.UUID | None
    work_name: str | None
    state: RunState
    export_state: str
    detail: str | None
    points_total: int
    points_done: int
    points_failed: int
    created_at: datetime
    exported_at: datetime | None
    """저절로 내보낸 때 — 이때 엔진에 `done` 이 갔다."""
    shared_at: datetime | None
    """공유 폴더에 마지막으로 놓인 때(사람의 「보내기」 까지). 실패한 실행을 사람용으로 다시
    내보내도 엔진에는 실패로 남는다 — 엔진은 끝 상태를 다시 묻지 않는다."""
