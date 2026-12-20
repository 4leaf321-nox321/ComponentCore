"""자동 파이프라인 라우터 — `/api/auto/`(ADR 0016).

- `GET /auto/profiles` — `auto_profiles`. 로그인한 누구나 읽는다(엔진이 서비스 계정을 받기
  전에도 「아직 못 받는다」 를 알려야 한다).
- `/auto/admin/…` — profile 만들기 · 고치기 · 켜기, 서비스 계정 · 공유 폴더 상태, 자동
  실행 목록, 「이 과제로 확인」. **시스템 관리자만**(D5).
  포털 위임 토큰은 관리자 표시를 내리므로 CompCore 화면에 직접 로그인해서 한다.
- `POST /auto/check` — `auto_check`. **서비스 계정이 `auto` 범위로**만 부른다. 읽기만 한다.
- `POST /auto/submit` — `auto_submit`. 같은 조건. 새로 내도 같은 키로 다시 와도 200 이고
  `created` 가 가른다.
- `GET /auto/runs/{run_ref}/status` — `auto_status`. 같은 조건. 읽기만 한다.
- `GET /auto/runs/{run_ref}/result` — `auto_result`. 같은 조건. 끝나지 않았으면 409 `not_done`.

서비스 계정 토큰(`auto` 범위)은 이 경로 아래만 읽고 쓴다(`main.register_platform`).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.modules.accounts.models import User
from app.modules.autopipe import services
from app.modules.autopipe.schemas import (
    AutoAdminCheckIn,
    AutoCatalogOut,
    AutoCheckIn,
    AutoCheckOut,
    AutoProfileBody,
    AutoProfileEnabledIn,
    AutoProfileIn,
    AutoProfileOut,
    AutoProfilePatch,
    AutoProfilePreviewOut,
    AutoProfileVersionOut,
    AutoResultOut,
    AutoRunRowOut,
    AutoServiceOut,
    AutoStatusOut,
    AutoSubmitIn,
    AutoSubmitOut,
    RunState,
)
from app.shared.auth import current_user, granted_scopes, require_system_admin
from app.shared.pagination import Page, clamp_limit

router = APIRouter(prefix="/auto", tags=["autopipe"])


@router.get("/profiles", response_model=AutoCatalogOut)
def auto_profiles(
    _user: User = Depends(current_user), db: Session = Depends(get_db)
) -> AutoCatalogOut:
    """켠 profile · `service_identity` · `app_version`. 읽기만 한다."""
    return services.catalog(db)


@router.post("/check", response_model=AutoCheckOut)
def auto_check(
    payload: AutoCheckIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AutoCheckOut:
    """준비됐나 — 과제의 작업 · profile · 해석 조건 · 재료 · 공유 폴더. **아무것도 바꾸지
    않는다**(POST 인 것은 본문이 있어서다)."""
    services.require_service(user, granted_scopes(request))
    return services.check(db, payload)


@router.post("/submit", response_model=AutoSubmitOut)
def auto_submit(
    payload: AutoSubmitIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AutoSubmitOut:
    """스터디를 서비스 계정 명의로 접수한다 — 설계점은 워커가 만들고, 다 되면 저절로
    내보낸다. 같은 `idem_key` 면 새로 만들지 않고 같은 `run_ref` 를 준다."""
    services.require_service(user, granted_scopes(request))
    return services.submit(db, user, payload)


@router.get("/runs/{run_ref}/status", response_model=AutoStatusOut)
def auto_status(
    run_ref: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AutoStatusOut:
    """자동 실행의 상태 — 만드는 중 · 내보내기를 기다리는 중은 `running`, 공유 폴더에 놓였으면
    `done`."""
    services.require_service(user, granted_scopes(request))
    return services.status(db, run_ref)


@router.get("/runs/{run_ref}/result", response_model=AutoResultOut)
def auto_result(
    run_ref: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AutoResultOut:
    """결과 봉투 — 설계점 수 · 만든 점 · 실패한 점과 스터디 id(`compcore_study`). 합부는
    판정하지 않는다(`verdict: unknown`)."""
    services.require_service(user, granted_scopes(request))
    return services.result(db, run_ref)


@router.get("/admin/service", response_model=AutoServiceOut)
def service_status(
    _admin: User = Depends(require_system_admin), db: Session = Depends(get_db)
) -> AutoServiceOut:
    return services.service_status(db)


@router.get("/admin/runs", response_model=Page[AutoRunRowOut])
def list_runs(
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    state: RunState | None = Query(default=None),
    q: str = Query(default="", max_length=120),
    _admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> Page[AutoRunRowOut]:
    """자동 실행 — 최근 것부터. 상태는 엔진이 받는 `auto_status` 와 같은 셈이고, `state` 로
    거른다. `q` 는 실행 이름 · 과제 key · profile id 를 본다."""
    size = clamp_limit(limit)
    items, total = services.list_runs(db, limit=size, offset=offset, state=state, query=q)
    return Page(items=items, total=total, limit=size, offset=offset)


@router.post("/admin/check", response_model=AutoCheckOut)
def admin_check(
    payload: AutoAdminCheckIn,
    _admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AutoCheckOut:
    """「이 과제로 확인」 — 엔진의 `auto_check` 와 같은 검사. 꺼진 profile 도 본다. **아무것도
    바꾸지 않는다.**"""
    return services.admin_check(db, payload)


@router.get("/admin/profiles", response_model=list[AutoProfileOut])
def list_profiles(
    _admin: User = Depends(require_system_admin), db: Session = Depends(get_db)
) -> list[AutoProfileOut]:
    return [services.profile_out(db, one) for one in services.list_profiles(db)]


@router.post("/admin/profiles", response_model=AutoProfileOut, status_code=201)
def create_profile(
    payload: AutoProfileIn,
    admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AutoProfileOut:
    """새 profile 은 **꺼진 채로** 판 1 이다."""
    profile = services.create_profile(
        db, slug=payload.slug, title=payload.title, body=payload.body, actor=admin
    )
    return services.profile_out(db, profile)


@router.post("/admin/profiles/preview", response_model=AutoProfilePreviewOut)
def preview_profile(
    payload: AutoProfileBody,
    _admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AutoProfilePreviewOut:
    """저장하기 전에 — 저장 때와 같은 검사, 저장될 모양 · 해시 · 설계점 수. **아무것도 저장하지
    않는다.**"""
    return services.preview_body(db, payload)


@router.get("/admin/profiles/{slug}", response_model=AutoProfileOut)
def get_profile(
    slug: str, _admin: User = Depends(require_system_admin), db: Session = Depends(get_db)
) -> AutoProfileOut:
    return services.profile_out(db, services.get_profile(db, slug))


@router.get("/admin/profiles/{slug}/versions", response_model=list[AutoProfileVersionOut])
def profile_versions(
    slug: str, _admin: User = Depends(require_system_admin), db: Session = Depends(get_db)
) -> list[AutoProfileVersionOut]:
    return services.versions(db, services.get_profile(db, slug))


@router.patch("/admin/profiles/{slug}", response_model=AutoProfileOut)
def update_profile(
    slug: str,
    payload: AutoProfilePatch,
    admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AutoProfileOut:
    """제목은 그 자리에서, 내용은 새 판으로. 이미 낸 실행은 제 판을 가리킨다."""
    profile = services.update_profile(
        db, services.get_profile(db, slug), title=payload.title, body=payload.body, actor=admin
    )
    return services.profile_out(db, profile)


@router.post("/admin/profiles/{slug}/enabled", response_model=AutoProfileOut)
def set_enabled(
    slug: str,
    payload: AutoProfileEnabledIn,
    admin: User = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> AutoProfileOut:
    profile = services.set_enabled(db, services.get_profile(db, slug), payload.enabled, admin)
    return services.profile_out(db, profile)
