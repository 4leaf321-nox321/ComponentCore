"""자동 파이프라인 서비스 — 서비스 계정 판정과 profile 판 쌓기(ADR 0016 의 1 · 2).

엔진은 사람이 아니라 **서비스 계정**으로 부른다. 그 계정은 `.env` 의 `AUTO_SERVICE_EMAIL`
하나이고, 포털 위임으로 오면 `auto` · `portal` 범위만 받는다(`auth/sso`). 확인 · 제출 · 상태 ·
결과는 그 계정이 `auto` 범위로 부를 때만 돈다 — 사람 토큰으로 남의 작업에 스터디를 만드는 길을
열지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import version as app_version
from app.config import get_settings
from app.core import doe as engine
from app.modules.accounts.models import User
from app.modules.autopipe.models import AutoProfile, AutoProfileVersion
from app.modules.autopipe.schemas import (
    AutoCatalogOut,
    AutoProfileBody,
    AutoProfileEntryOut,
    AutoProfileOut,
    AutoProfileVersionOut,
    AutoServiceOut,
)
from app.shared import audit
from app.shared.errors import AppError, Forbidden, NotFound, code

#: 자동 파이프라인 범위 — `/api/auto/` 아래만 읽고 쓴다(`main.register_platform`).
SCOPE = "auto"

#: 형상 DOE 단계가 엔진에 넘기는 것 — `artifacts` 의 `compcore_study` 와 봉투의 `metrics`.
OUTPUTS = ["compcore_study", "metrics"]


# --- 서비스 계정 ---------------------------------------------------------------------


def service_email() -> str:
    return get_settings().auto_service_email.strip().lower()


def is_service_email(email: str) -> bool:
    """이 이메일이 서비스 계정인가 — 위임 토큰의 범위를 고르는 데 쓴다(`auth/sso`)."""
    wanted = service_email()
    return bool(wanted) and email.strip().lower() == wanted


def service_status(db: Session) -> AutoServiceOut:
    """서비스 계정이 준비됐나. 계정 줄은 운영자가 먼저 만든다(자동 가입이 꺼져 있으면 위임이
    막힌다) — 그래서 「설정은 했는데 계정이 없다」 를 따로 말한다."""
    email = service_email()
    if not email:
        return AutoServiceOut(email="", account="unset", service_identity=False)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        return AutoServiceOut(email=email, account="missing", service_identity=False)
    if user.deleted_at is not None or user.status != "active":
        return AutoServiceOut(email=email, account="inactive", service_identity=False)
    return AutoServiceOut(email=email, account="active", service_identity=True)


def require_service(user: User, token_scopes: list[str]) -> None:
    """**설정된 서비스 계정이 `auto` 범위로** 부를 때만 — 아니면 `permission`.

    둘 다 본다. 이메일만 보면 그 계정의 다른 토큰(사람이 만든 `write`)이 같은 길을 쓰고, 범위만
    보면 관리자가 `auto` 를 붙여 만든 남의 토큰이 남의 작업에 스터디를 만든다."""
    if not is_service_email(user.email) or SCOPE not in token_scopes:
        raise Forbidden(
            code("AUTO", 1),
            "자동 파이프라인 서비스 계정만 부를 수 있습니다(auto 범위의 위임 토큰).",
            details={"reason": "permission"},
        )


# --- profile -----------------------------------------------------------------------


def body_digest(body: dict[str, Any]) -> str:
    """키를 정렬한 JSON 의 해시 — 같은 내용이면 같은 값이 나온다(공백 · 순서와 무관)."""
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normal_body(body: AutoProfileBody) -> dict[str, Any]:
    """저장할 모양 — 인자 · 제약을 DOE 와 **같은 함수**로 미리 읽어 본다.

    작업의 도면 변수와 맞는지는 여기서 모른다(작업은 실행마다 다르다). 그것은 확인 때 본다.
    여기서는 「어느 작업에도 못 거는 profile」(모르는 방식 · 끝이 시작보다 작은 범위 · 못 읽는
    제약)만 막는다."""
    out = body.model_dump()
    try:
        engine.parse_factors(out["factors"])
    except engine.DoeError as failure:
        raise AppError(code("AUTO", 2), f"인자: {failure}") from failure
    try:
        out["constraints"] = engine.parse_constraints(out["constraints"])
    except engine.DoeError as failure:
        raise AppError(code("AUTO", 2), f"제약: {failure}") from failure
    out["outputs"] = sorted(set(out["outputs"]))
    return out


def _current(db: Session, profile: AutoProfile) -> AutoProfileVersion:
    found = db.scalar(
        select(AutoProfileVersion).where(
            AutoProfileVersion.profile_id == profile.id,
            AutoProfileVersion.version == profile.version,
        )
    )
    if found is None:  # 머리만 있고 판이 없는 줄은 만들지 않는다 — 생기면 버그다.
        raise AppError(code("AUTO", 3), f"profile ‘{profile.slug}’의 현재 판이 없습니다.")
    return found


def _names(db: Session, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {one for one in ids if one is not None}
    if not wanted:
        return {}
    return {
        user_id: display or email
        for user_id, display, email in db.execute(
            select(User.id, User.display_name, User.email).where(User.id.in_(wanted))
        )
    }


def _version_out(
    row: AutoProfileVersion, names: dict[uuid.UUID, str]
) -> AutoProfileVersionOut:
    return AutoProfileVersionOut(
        version=row.version,
        body=row.body,
        content_sha256=row.content_sha256,
        created_at=row.created_at,
        created_by=names.get(row.created_by_id) if row.created_by_id else None,
    )


def profile_out(db: Session, profile: AutoProfile) -> AutoProfileOut:
    current = _current(db, profile)
    return AutoProfileOut(
        id=profile.id,
        slug=profile.slug,
        title=profile.title,
        enabled=profile.enabled,
        version=profile.version,
        current=_version_out(current, _names(db, {current.created_by_id})),
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


def get_profile(db: Session, slug: str) -> AutoProfile:
    found = db.scalar(select(AutoProfile).where(AutoProfile.slug == slug))
    if found is None:
        raise NotFound(code("AUTO", 4), f"profile ‘{slug}’이(가) 없습니다.")
    return found


def list_profiles(db: Session) -> list[AutoProfile]:
    return list(db.scalars(select(AutoProfile).order_by(AutoProfile.slug)))


def versions(db: Session, profile: AutoProfile) -> list[AutoProfileVersionOut]:
    rows = list(
        db.scalars(
            select(AutoProfileVersion)
            .where(AutoProfileVersion.profile_id == profile.id)
            .order_by(AutoProfileVersion.version.desc())
        )
    )
    names = _names(db, {one.created_by_id for one in rows})
    return [_version_out(one, names) for one in rows]


def _add_version(
    db: Session, profile: AutoProfile, body: dict[str, Any], actor: User
) -> AutoProfileVersion:
    row = AutoProfileVersion(
        profile_id=profile.id,
        version=profile.version,
        body=body,
        content_sha256=body_digest(body),
        created_by_id=actor.id,
    )
    db.add(row)
    return row


def create_profile(
    db: Session, *, slug: str, title: str, body: AutoProfileBody, actor: User
) -> AutoProfile:
    """새 profile — **꺼진 채로** 판 1 을 만든다. 켜는 것은 따로 한다(만들다 만 것이 엔진에
    보이지 않게)."""
    if db.scalar(select(AutoProfile.id).where(AutoProfile.slug == slug)) is not None:
        raise AppError(code("AUTO", 5), f"profile ‘{slug}’이(가) 이미 있습니다.", status=409)
    normal = normal_body(body)
    profile = AutoProfile(
        slug=slug, title=title.strip(), enabled=False, version=1, created_by_id=actor.id
    )
    db.add(profile)
    db.flush()
    _add_version(db, profile, normal, actor)
    audit.record(
        db,
        action="auto_profile.create",
        actor=actor,
        target_table="auto_profiles",
        target_id=profile.id,
        target_label=slug,
        changes={"title": profile.title, "version": 1, "body": normal},
    )
    db.commit()
    db.refresh(profile)
    return profile


def update_profile(
    db: Session,
    profile: AutoProfile,
    *,
    title: str | None,
    body: AutoProfileBody | None,
    actor: User,
) -> AutoProfile:
    """제목은 그 자리에서, 내용은 **새 판으로** — 내용이 그대로면 판을 올리지 않는다(같은
    해시의 판 둘은 「바뀌었다」 고 거짓말한다)."""
    changes: dict[str, Any] = {}
    if title is not None and title.strip() != profile.title:
        changes["title"] = {"from": profile.title, "to": title.strip()}
        profile.title = title.strip()
    if body is not None:
        normal = normal_body(body)
        if body_digest(normal) != _current(db, profile).content_sha256:
            profile.version += 1
            _add_version(db, profile, normal, actor)
            changes["version"] = profile.version
            changes["body"] = normal
    if not changes:
        return profile
    audit.record(
        db,
        action="auto_profile.update",
        actor=actor,
        target_table="auto_profiles",
        target_id=profile.id,
        target_label=profile.slug,
        changes=changes,
    )
    db.commit()
    db.refresh(profile)
    return profile


def set_enabled(db: Session, profile: AutoProfile, enabled: bool, actor: User) -> AutoProfile:
    """켜고 끈다(D5, 시스템 관리자). 끄면 새 확인 · 제출이 막히고 이미 도는 실행은 그대로다."""
    if profile.enabled == enabled:
        return profile
    profile.enabled = enabled
    audit.record(
        db,
        action="auto_profile.enable" if enabled else "auto_profile.disable",
        actor=actor,
        target_table="auto_profiles",
        target_id=profile.id,
        target_label=profile.slug,
        changes={"enabled": enabled, "version": profile.version},
    )
    db.commit()
    db.refresh(profile)
    return profile


# --- auto_profiles ------------------------------------------------------------------


def catalog(db: Session) -> AutoCatalogOut:
    """`auto_profiles` — **켠 것만** 현재 판으로. 읽기만 한다."""
    rows = db.scalars(
        select(AutoProfile).where(AutoProfile.enabled.is_(True)).order_by(AutoProfile.slug)
    )
    return AutoCatalogOut(
        app_version=app_version.current() or "unknown",
        service_identity=service_status(db).service_identity,
        profiles=[
            AutoProfileEntryOut(
                id=one.slug,
                title=one.title,
                version=one.version,
                inputs=[],
                sync=False,
                outputs=list(OUTPUTS),
            )
            for one in rows
        ],
    )
