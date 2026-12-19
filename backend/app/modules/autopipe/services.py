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
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import version as app_version
from app.config import get_settings
from app.core import conditions as condition_model
from app.core import doe as engine
from app.modules.accounts.models import User
from app.modules.autopipe.models import AutoProfile, AutoProfileVersion
from app.modules.autopipe.schemas import (
    AutoCatalogOut,
    AutoCheckIn,
    AutoCheckOut,
    AutoProfileBody,
    AutoProfileEntryOut,
    AutoProfileOut,
    AutoProfileVersionOut,
    AutoServiceOut,
    InputOut,
    MissingKind,
    MissingOut,
)
from app.modules.cad import services as cad
from app.modules.doe import services as doe
from app.modules.objects.models import ObjectInstance, ObjectLink
from app.modules.ontology.models import ObjectType
from app.modules.tagging.models import TAG_RELATION
from app.modules.works.models import Work, WorkVersion
from app.shared import audit
from app.shared.errors import AppError, Forbidden, NotFound, code

#: 자동 파이프라인 범위 — `/api/auto/` 아래만 읽고 쓴다(`main.register_platform`).
SCOPE = "auto"

#: 형상 DOE 단계가 엔진에 넘기는 것 — `artifacts` 의 `compcore_study` 와 봉투의 `metrics`.
OUTPUTS = ["compcore_study", "metrics"]

#: 과제를 비추는 온톨로지 타입 — key 가 과제코드다(PLM 사본, 2026-12-19 확인).
PLM_TASK = "plm_task"

#: 작업이 여럿일 때 이름을 몇 개까지 적나.
NAMES_SHOWN = 5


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
                cost={"points": _points_asked(_current(db, one).body)},
            )
            for one in rows
        ],
    )


def _points_asked(body: dict[str, Any]) -> int:
    """profile 이 내는 설계점 수 — **제약을 거르기 전**, 작업을 모르는 채로 센 대략치. 인자가
    없으면 지금 도면 그대로 하나다(`doe.create_study` 의 「설계 하나」)."""
    factors = body.get("factors") or []
    if not factors:
        return 1
    try:
        return engine.count(
            engine.parse_factors(factors),
            body.get("method", "factorial"),
            int(body.get("samples") or 1),
        )
    except engine.DoeError:  # 저장 때 읽어 본 것이라 오지 않는다 — 오면 세지 않는다.
        return 0


# --- auto_check ---------------------------------------------------------------------


#: DOE 생성 검사의 오류 → `missing[]` 의 이름. 레시피 자체(DOE-4)는 작업 탓, 해석
#: 조건(DOE-15)은 조건 탓, 나머지(방식 · 인자 이름 · 점 수 · 제약)는 profile 의 인자 탓이다.
_DOE_MISSING = {
    code("DOE", 4): "work",
    code("DOE", 15): "conditions",
}


@dataclass
class Prepared:
    """확인을 지난 한 벌 — 제출이 같은 값으로 스터디를 만든다(확인과 제출이 따로 놀지 않게)."""

    profile: AutoProfile
    body: dict[str, Any]
    work: Work
    version: WorkVersion
    owner: User
    points: int
    inputs: list[InputOut] = field(default_factory=list)


def _miss(kind: MissingKind, name: str, why: str) -> MissingOut:
    return MissingOut(kind=kind, name=name, why=why)


def _tasks(db: Session, project: str) -> list[uuid.UUID]:
    """그 key 의 과제 — 받은 글자 **그대로** 견준다(이름 · 정규화로 넓히지 않는다)."""
    return list(
        db.scalars(
            select(ObjectInstance.id)
            .join(ObjectType, ObjectType.id == ObjectInstance.type_id)
            .where(
                ObjectType.slug == PLM_TASK,
                ObjectInstance.key == project,
                ObjectInstance.deleted_at.is_(None),
                ObjectInstance.owner_workspace_id.is_(None),
            )
        )
    )


def _works(db: Session, tasks: list[uuid.UUID]) -> list[Work]:
    """과제 태그가 붙은 작업 — 태그 선을 거꾸로 따라간다. 휴지통에 간 작업은 뺀다."""
    return list(
        db.scalars(
            select(Work)
            .join(ObjectLink, ObjectLink.src_id == Work.id)
            .where(
                ObjectLink.relation == TAG_RELATION,
                ObjectLink.dst_id.in_(tasks),
                Work.deleted_at.is_(None),
            )
            .distinct()
            .order_by(Work.name, Work.id)
        )
    )


def digest(value: Any) -> str:
    """키를 정렬한 JSON 의 해시 — `inputs[].sha256`."""
    return body_digest(value)


def prepare(db: Session, ask: AutoCheckIn) -> tuple[list[MissingOut], Prepared | None]:
    """확인 — 신원 다음의 모든 것을 **읽기만으로** 본다(ADR 0016 의 4).

    순서는 profile → 과제 → 작업 → 생성 검사(인자 이름 · 점 수 · 해석 조건) → 재료 → 공유
    폴더다. 앞의 것이 막히면 뒤를 볼 수 없는 것(작업을 못 찾으면 조건을 못 본다)은 거기서
    멈추고, 공유 폴더는 따로라 늘 본다. 생성 검사는 `doe.check_request` — `create_study` 가
    스터디를 만들기 전에 보는 것과 **같은 함수**다."""
    missing: list[MissingOut] = []
    prepared = _prepare(db, ask, missing)
    problem = doe.share_problem()
    if problem:
        missing.append(_miss("infra", "share", problem))
    return (missing, None) if missing else ([], prepared)


def _prepare(db: Session, ask: AutoCheckIn, missing: list[MissingOut]) -> Prepared | None:
    profile = db.scalar(select(AutoProfile).where(AutoProfile.slug == ask.profile))
    if profile is None or not profile.enabled:
        missing.append(
            _miss(
                "input",
                "profile",
                f"profile ‘{ask.profile}’이(가) 없거나 꺼져 있습니다(auto_profiles 로 켠 것을 "
                "확인하십시오).",
            )
        )
        return None
    body = _current(db, profile).body
    project = (ask.subject.project or "").strip()
    tasks = _tasks(db, project) if project else []
    if not tasks:
        missing.append(
            _miss(
                "project_key",
                "project",
                f"CompCore 사본에 과제 ‘{project}’(plm_task)가 없습니다. 구독 · 동기화를 "
                "확인하십시오."
                if project
                else "과제 key 가 없습니다(subject.project 가 null).",
            )
        )
        return None
    works = _works(db, tasks)
    if not works:
        missing.append(
            _miss(
                "input",
                "work",
                f"과제 ‘{project}’ 태그가 붙은 작업이 없습니다. 작업에 과제 태그를 "
                "붙이십시오.",
            )
        )
        return None
    if len(works) > 1:
        names = ", ".join(f"‘{one.name}’" for one in works[:NAMES_SHOWN])
        more = f" 외 {len(works) - NAMES_SHOWN}개" if len(works) > NAMES_SHOWN else ""
        missing.append(
            _miss(
                "human_input",
                "work",
                f"과제 ‘{project}’ 태그가 붙은 작업이 {len(works)}개입니다({names}{more}). "
                "하나만 남기십시오.",
            )
        )
        return None
    work = works[0]
    version = (
        db.scalar(
            select(WorkVersion).where(
                WorkVersion.work_id == work.id, WorkVersion.number == work.current_version
            )
        )
        if work.current_version
        else None
    )
    owner = db.get(User, work.owner_id)
    if version is None or owner is None:
        missing.append(_miss("input", "work", f"작업 ‘{work.name}’에 저장된 버전이 없습니다."))
        return None
    recipe, conditions = version.recipe, version.conditions or {}
    try:
        # 레시피가 가리키는 것은 **작업 주인** 기준 — 사람이 자기 작업에서 쓸 수 있던 것.
        cad.require_references(db, recipe, owner)
        checked = doe.check_request(
            db,
            recipe=recipe,
            conditions=conditions,
            factors=body.get("factors") or [],
            method=body.get("method", "factorial"),
            samples=int(body.get("samples") or 1),
            seed=int(body.get("seed") or 1),
            constraints=body.get("constraints") or [],
            outputs=body.get("outputs") or None,
        )
    except AppError as failure:
        name = _DOE_MISSING.get(failure.code) or (
            "work" if failure.code.startswith("CCR-CAD") else "factors"
        )
        missing.append(_miss("input", name, f"작업 ‘{work.name}’: {failure.message}"))
        return None
    if conditions and checked.bodies:
        bare = condition_model.unmaterialed(conditions, checked.bodies)
        if bare:
            missing.append(
                _miss(
                    "human_input",
                    "material",
                    f"작업 ‘{work.name}’에 재료가 없는 파트가 있습니다: {', '.join(bare)}. "
                    "재료를 붙이거나 해석 제외로 두십시오.",
                )
            )
            return None
    return Prepared(
        profile=profile,
        body=body,
        work=work,
        version=version,
        owner=owner,
        points=len(checked.points),
        inputs=[
            InputOut(
                kind="compcore_work",
                ref=f"{work.id}@{version.number}",
                sha256=digest({"recipe": recipe, "conditions": conditions}),
            ),
            InputOut(
                kind="compcore_profile",
                ref=f"{profile.slug}@{profile.version}",
                sha256=_current(db, profile).content_sha256,
            ),
        ],
    )


def check(db: Session, ask: AutoCheckIn) -> AutoCheckOut:
    """`auto_check` — 준비되면 `inputs` 둘, 아니면 `missing[]`. 아무것도 바꾸지 않는다."""
    missing, prepared = prepare(db, ask)
    return AutoCheckOut(
        ready=prepared is not None,
        missing=missing,
        inputs=prepared.inputs if prepared else [],
    )
