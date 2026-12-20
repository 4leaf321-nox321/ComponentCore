"""자동 파이프라인 서비스 — 서비스 계정 판정과 profile 판 쌓기(ADR 0016 의 1 · 2).

엔진은 사람이 아니라 **서비스 계정**으로 부른다. 그 계정은 `.env` 의 `AUTO_SERVICE_EMAIL`
하나이고, 포털 위임으로 오면 `auto` · `portal` 범위만 받는다(`auth/sso`). 확인 · 제출 · 상태 ·
결과는 그 계정이 `auto` 범위로 부를 때만 돈다 — 사람 토큰으로 남의 작업에 스터디를 만드는 길을
열지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, and_, func, not_, or_, select
from sqlalchemy.orm import Session

from app import version as app_version
from app.config import get_settings
from app.core import conditions as condition_model
from app.core import doe as engine
from app.modules.accounts.models import User
from app.modules.autopipe.models import AutoProfile, AutoProfileVersion, AutoRun
from app.modules.autopipe.schemas import (
    ArtifactRefOut,
    AutoAdminCheckIn,
    AutoCatalogOut,
    AutoCheckIn,
    AutoCheckOut,
    AutoMetricOut,
    AutoProfileBody,
    AutoProfileEntryOut,
    AutoProfileOut,
    AutoProfilePreviewOut,
    AutoProfileVersionOut,
    AutoResultOut,
    AutoRunRowOut,
    AutoServiceOut,
    AutoStatusOut,
    AutoSubject,
    AutoSubmitIn,
    AutoSubmitOut,
    InputOut,
    MissingKind,
    MissingOut,
    RunState,
)
from app.modules.cad import services as cad
from app.modules.doe import services as doe
from app.modules.doe.models import DoePoint, DoeStudy
from app.modules.jobs.models import Job
from app.modules.objects.models import ObjectInstance, ObjectLink
from app.modules.ontology.models import ObjectType
from app.modules.server import settings_store
from app.modules.tagging.models import TAG_RELATION
from app.modules.works.models import Work, WorkVersion
from app.shared import audit, search
from app.shared.errors import AppError, Forbidden, NotFound, code

logger = logging.getLogger(__name__)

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
    share = doe.share_problem()
    email = service_email()
    if not email:
        return AutoServiceOut(
            email="", account="unset", service_identity=False, share_problem=share
        )
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        return AutoServiceOut(
            email=email, account="missing", service_identity=False, share_problem=share
        )
    if user.deleted_at is not None or user.status != "active":
        return AutoServiceOut(
            email=email, account="inactive", service_identity=False, share_problem=share
        )
    return AutoServiceOut(
        email=email, account="active", service_identity=True, share_problem=share
    )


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


def preview_body(db: Session, body: AutoProfileBody) -> AutoProfilePreviewOut:
    """관리 화면의 「미리 보기」 — 저장 때와 **같은 검사**(`normal_body`)를 거쳐 저장될 모양 ·
    해시 · 설계점 수를 보인다. 저장하지 않는다.

    서버 설정의 상한(설계점 · 표본)은 바뀔 수 있어 저장을 막지 않는다 — 넘으면 「엔진이 걸면
    확인에서 막힌다」 고 알리기만 한다."""
    normal = normal_body(body)
    points = _points_asked(normal)
    max_points = settings_store.doe_max_points(db)
    max_samples = settings_store.doe_max_samples(db)
    warnings: list[str] = []
    if normal["method"] in ("lhs", "sobol") and normal["samples"] > max_samples:
        warnings.append(
            f"표본 수 {normal['samples']}개가 서버 상한 {max_samples}개를 초과합니다. "
            "이대로 실행하면 확인 단계에서 차단됩니다."
        )
    elif points > max_points:
        warnings.append(
            f"설계점 {points}개가 서버 상한 {max_points}개를 초과합니다. "
            + (
                "제약을 적용해도 상한을 초과하면 확인 단계에서 차단됩니다."
                if normal["constraints"]
                else "이대로 실행하면 확인 단계에서 차단됩니다."
            )
        )
    return AutoProfilePreviewOut(
        body=normal,
        content_sha256=body_digest(normal),
        points=points,
        max_points=max_points,
        max_samples=max_samples,
        warnings=warnings,
    )


def _current(db: Session, profile: AutoProfile) -> AutoProfileVersion:
    found = db.scalar(
        select(AutoProfileVersion).where(
            AutoProfileVersion.profile_id == profile.id,
            AutoProfileVersion.version == profile.version,
        )
    )
    if found is None:  # 머리만 있고 판이 없는 줄은 만들지 않는다 — 생기면 버그다.
        raise AppError(code("AUTO", 3), f"profile ‘{profile.slug}’의 현재 버전이 없습니다.")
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
        points=_points_asked(current.body),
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


def prepare(
    db: Session, ask: AutoCheckIn, *, disabled_too: bool = False
) -> tuple[list[MissingOut], Prepared | None]:
    """확인 — 신원 다음의 모든 것을 **읽기만으로** 본다(ADR 0016 의 4).

    순서는 profile → 과제 → 작업 → 생성 검사(인자 이름 · 점 수 · 해석 조건) → 재료 → 공유
    폴더다. 앞의 것이 막히면 뒤를 볼 수 없는 것(작업을 못 찾으면 조건을 못 본다)은 거기서
    멈추고, 공유 폴더는 따로라 늘 본다. 생성 검사는 `doe.check_request` — `create_study` 가
    스터디를 만들기 전에 보는 것과 **같은 함수**다.

    `disabled_too` 는 관리 화면의 「이 과제로 확인」 만 쓴다 — 켜기 전에 꺼진 profile 을 맞춰
    본다. 엔진의 길(`check` · `submit`)은 늘 켠 것만 본다."""
    missing: list[MissingOut] = []
    prepared = _prepare(db, ask, missing, disabled_too=disabled_too)
    problem = doe.share_problem()
    if problem:
        missing.append(_miss("infra", "share", problem))
    return (missing, None) if missing else ([], prepared)


def _prepare(
    db: Session, ask: AutoCheckIn, missing: list[MissingOut], *, disabled_too: bool = False
) -> Prepared | None:
    profile = db.scalar(select(AutoProfile).where(AutoProfile.slug == ask.profile))
    if profile is None or not (profile.enabled or disabled_too):
        missing.append(
            _miss(
                "input",
                "profile",
                f"profile ‘{ask.profile}’이(가) 없거나 꺼져 있습니다. auto_profiles의 목록을 "
                "확인하십시오.",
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
                f"CompCore 사본에 과제 ‘{project}’(plm_task)가 없습니다. 구독과 동기화 "
                "상태를 확인하십시오."
                if project
                else "과제 key가 없습니다(subject.project가 null).",
            )
        )
        return None
    works = _works(db, tasks)
    if not works:
        missing.append(
            _miss(
                "input",
                "work",
                f"과제 ‘{project}’ 태그가 있는 작업이 없습니다. 작업에 과제 태그를 "
                "추가하십시오.",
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
                f"과제 ‘{project}’ 태그가 있는 작업이 {len(works)}개입니다({names}{more}). "
                "작업 하나에만 태그를 남기십시오.",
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
                    "재료를 지정하거나 해석에서 제외하십시오.",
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


def check(db: Session, ask: AutoCheckIn, *, disabled_too: bool = False) -> AutoCheckOut:
    """`auto_check` — 준비되면 `inputs` 둘, 아니면 `missing[]`. 아무것도 바꾸지 않는다."""
    missing, prepared = prepare(db, ask, disabled_too=disabled_too)
    return AutoCheckOut(
        ready=prepared is not None,
        missing=missing,
        inputs=prepared.inputs if prepared else [],
    )


def admin_check(db: Session, ask: AutoAdminCheckIn) -> AutoCheckOut:
    """관리 화면의 「이 과제로 확인」 — 엔진이 그 과제로 `auto_check` 를 부르면 받을 답을 미리
    본다. 개발 단계 · 앱별 id 는 형상 DOE 가 보지 않으므로 과제 key 만 받는다."""
    subject = AutoSubject(project=ask.project.strip())
    return check(db, AutoCheckIn(subject=subject, profile=ask.profile), disabled_too=True)


# --- auto_submit --------------------------------------------------------------------

#: 엔진이 짓는 멱등 키의 모양 — 64자 소문자 16진수(계약 v1.3).
IDEM_KEY = re.compile(r"^[0-9a-f]{64}$")

#: 스터디 이름의 길이(`doe_studies.name`).
NAME_MAX = 120

#: 거절 글에 까닭을 몇 개까지 잇나.
WHY_SHOWN = 5


def utc_stamp(moment: datetime) -> str:
    """계약의 시각 — ISO 8601 UTC(`2026-11-27T01:02:03Z`, 계약 §0.3). DB 값은 세션
    시간대(+09:00)로 돌아오므로 UTC 로 옮겨 적는다. SimEngBay 와 같은 꼴이다."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reason(word: str, **extra: Any) -> dict[str, Any]:
    """오류 봉투의 `details` — MCP 가 `reason` 을 계약의 `error` 낱말로 옮긴다(ADR 0016 의
    9)."""
    return {"reason": word, **extra}


def run_state(db: Session, study: DoeStudy, run: AutoRun | None) -> RunState:
    """자동 실행의 상태(ADR 0016 의 7). 다 만들고 내보내기를 기다리는 동안은 `running` 이다 —
    엔진에게 「끝났다」 는 공유 폴더에 놓였다는 뜻이어야 한다."""
    if run is not None:
        if run.export_state == "exported":
            return "done"
        if run.export_state == "failed":
            return "failed"
        if run.export_state == "cancelled":
            return "cancelled"
    job = db.get(Job, study.job_id) if study.job_id else None
    if job is None or job.status == "queued":
        return "queued"
    return "running"


def _run_of(db: Session, study: DoeStudy) -> AutoRun | None:
    return db.scalar(select(AutoRun).where(AutoRun.study_id == study.id))


def _study_name(work: str, profile: str) -> str:
    """`<작업 이름> · <profile>` — 길면 작업 이름을 줄인다(profile 은 남긴다)."""
    tail = f" · {profile}"
    return f"{work.strip()[: NAME_MAX - len(tail)]}{tail}"


def submit(db: Session, service: User, ask: AutoSubmitIn) -> AutoSubmitOut:
    """`auto_submit` — 키로 먼저 찾고 **견주지 않는다**(ADR 0016 의 5).

    없으면 확인(`prepare`)과 같은 검사를 하고, 걸리면 `not_ready` 와 `missing[]` 이다. 스터디의
    주인은 서비스 계정이고, 대상 작업 · 레시피 참조는 작업 주인 기준으로 본다. 자동 실행
    기록은 스터디와 같은 트랜잭션에 들어간다. 접수만 하고 돌아온다 — 설계점은 워커가 만든다."""
    if not IDEM_KEY.match(ask.idem_key):
        raise AppError(
            code("AUTO", 6),
            "idem_key는 64자 소문자 16진수여야 합니다.",
            details=_reason("bad_request"),
        )
    found = doe.study_by_key(db, service, ask.idem_key)
    if found is not None:
        return AutoSubmitOut(
            run_ref=str(found.id),
            state=run_state(db, found, _run_of(db, found)),
            created=False,
        )
    missing, prepared = prepare(db, ask)
    if prepared is None:
        raise AppError(
            code("AUTO", 7),
            "입력이 부족하여 제출하지 않았습니다. "
            + " ".join(one.why[:160] for one in missing[:WHY_SHOWN]),
            status=409,
            details=_reason("not_ready", missing=[one.model_dump() for one in missing]),
        )
    profile, work, version, body = (
        prepared.profile,
        prepared.work,
        prepared.version,
        prepared.body,
    )
    subject = ask.subject.model_dump()
    inputs = [one.model_dump() for one in prepared.inputs]

    def record(study: DoeStudy) -> None:
        db.add(
            AutoRun(
                study_id=study.id,
                service_id=service.id,
                idem_key=ask.idem_key,
                subject=subject,
                profile_id=profile.id,
                profile_slug=profile.slug,
                profile_version=profile.version,
                work_id=work.id,
                work_version=version.number,
                inputs=inputs,
            )
        )

    try:
        study, existed = doe.create_study(
            db,
            owner=service,
            name=_study_name(work.name, profile.slug),
            description=(
                f"자동 파이프라인 — 과제 {subject.get('project')} · profile "
                f"{profile.slug}@{profile.version} · 작업 버전 {version.number}"
            ),
            recipe=version.recipe,
            factors=body.get("factors") or [],
            method=body.get("method", "factorial"),
            samples=int(body.get("samples") or 1),
            seed=int(body.get("seed") or 1),
            work_id=work.id,
            conditions=version.conditions or {},
            idempotency_key=ask.idem_key,
            constraints=body.get("constraints") or [],
            outputs=body.get("outputs") or None,
            works_for=prepared.owner,
            compare=False,
            source_meta={
                "auto": {
                    "subject": subject,
                    "profile": profile.slug,
                    "profile_version": profile.version,
                }
            },
            before_commit=record,
        )
    except AppError as failure:
        # 확인은 지났는데 생성이 막혔다 — 그사이 능력표 · 설정이 바뀌었다.
        raise AppError(
            code("AUTO", 8),
            f"생성이 거절되었습니다: [{failure.code}] {failure.message}",
            status=409,
            details=_reason("rejected", code=failure.code),
        ) from failure
    return AutoSubmitOut(
        run_ref=str(study.id),
        state=run_state(db, study, _run_of(db, study)),
        created=not existed,
    )


# --- 자동 실행 찾기 · 상태 --------------------------------------------------------------


def run_by_ref(db: Session, run_ref: str) -> tuple[DoeStudy, AutoRun]:
    """`run_ref`(스터디 id) → 스터디와 자동 실행. 모르는 값이거나 사람이 만든 스터디면
    `not_found` 다 — 자동 실행이 아닌 스터디는 이 길로 보이지 않는다."""
    try:
        study_id = uuid.UUID(run_ref)
    except ValueError:
        study_id = None
    run = db.scalar(select(AutoRun).where(AutoRun.study_id == study_id)) if study_id else None
    study = db.get(DoeStudy, study_id) if run is not None and study_id else None
    if run is None or study is None:
        raise NotFound(
            code("AUTO", 9),
            f"모르는 run_ref 이거나 자동 실행이 아닙니다: {run_ref[:80]}",
            details=_reason("not_found"),
        )
    return study, run


def _point_counts(db: Session, study: DoeStudy) -> tuple[int, int]:
    """(성공한 점, 실패한 점) — DB 에서 센다."""
    counted: dict[str, int] = {
        str(name): int(how_many)
        for name, how_many in db.execute(
            select(DoePoint.status, func.count())
            .where(DoePoint.study_id == study.id)
            .group_by(DoePoint.status)
        ).all()
    }
    return int(counted.get("ok", 0)), int(counted.get("failed", 0))


def _detail(state: RunState, run: AutoRun) -> str | None:
    """끝난 실행은 그 까닭, 도는 실행은 내보내기 재시도 중인 까닭."""
    if state in ("failed", "cancelled"):
        return run.export_error or None
    if run.export_error:
        return f"내보내기를 재시도하는 중입니다. 마지막 오류: {run.export_error}"
    return None


def status(db: Session, run_ref: str) -> AutoStatusOut:
    """`auto_status` — 읽기만 한다. 여기서 내보내지 않는다(ADR 0016 의 7)."""
    study, run = run_by_ref(db, run_ref)
    state = run_state(db, study, run)
    ok, failed = _point_counts(db, study)
    stamp = run.updated_at or run.created_at
    return AutoStatusOut(
        state=state,
        progress=round((ok + failed) / study.point_count, 4) if study.point_count else None,
        detail=_detail(state, run),
        updated_at=utc_stamp(stamp) if stamp else None,
    )


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _in_state(state: RunState) -> ColumnElement[bool]:
    """`run_state` 를 WHERE 절로 — **같은 셈이어야 한다**(어긋나면 「실패」 로 거른 목록에 실행
    중인 줄이 섞인다). 시험이 상태마다 둘을 견준다. `Job` 은 바깥 조인이다."""
    ended = {"done": "exported", "failed": "failed", "cancelled": "cancelled"}
    if state in ended:
        return AutoRun.export_state == ended[state]
    waiting = AutoRun.export_state.not_in(list(ended.values()))
    queued = or_(Job.id.is_(None), Job.status == "queued")
    return and_(waiting, queued if state == "queued" else not_(queued))


def list_runs(
    db: Session,
    *,
    limit: int,
    offset: int = 0,
    state: RunState | None = None,
    query: str = "",
) -> tuple[list[AutoRunRowOut], int]:
    """관리 화면의 자동 실행 — 최근 것부터, (한 쪽, 전체 수). 읽기만 한다. 상태는 엔진이 받는
    `auto_status` 와 **같은 셈**(`run_state` · `_detail`)이라 사람과 엔진이 다른 것을 보지
    않는다.

    `query` 는 다른 목록과 같은 규칙(`shared/search.py`)으로 실행 이름(작업 · profile) · 과제
    key · profile id 를 본다."""
    statement = (
        select(AutoRun, DoeStudy)
        .join(DoeStudy, DoeStudy.id == AutoRun.study_id)
        .outerjoin(Job, Job.id == DoeStudy.job_id)
    )
    if state is not None:
        statement = statement.where(_in_state(state))
    found = search.matches(
        query,
        columns=[DoeStudy.name, AutoRun.subject["project"].astext, AutoRun.profile_slug],
    )
    if found is not None:
        statement = statement.where(found)
    total = (
        db.scalar(
            select(func.count()).select_from(
                statement.with_only_columns(AutoRun.id).subquery()
            )
        )
        or 0
    )
    rows = db.execute(
        statement.order_by(AutoRun.created_at.desc(), AutoRun.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    if not rows:
        return [], total
    studies = [study.id for _, study in rows]
    counts: dict[tuple[uuid.UUID, str], int] = {
        (study_id, str(name)): int(how_many)
        for study_id, name, how_many in db.execute(
            select(DoePoint.study_id, DoePoint.status, func.count())
            .where(DoePoint.study_id.in_(studies))
            .group_by(DoePoint.study_id, DoePoint.status)
        ).all()
    }
    jobs = {study.job_id for _, study in rows if study.job_id}
    if jobs:  # 한 번에 읽어 두면 `run_state` 의 `db.get` 이 다시 묻지 않는다.
        list(db.scalars(select(Job).where(Job.id.in_(jobs))))
    works = {run.work_id for run, _ in rows if run.work_id}
    work_names: dict[uuid.UUID, str] = (
        {
            work_id: str(name)
            for work_id, name in db.execute(
                select(Work.id, Work.name).where(Work.id.in_(works))
            ).all()
        }
        if works
        else {}
    )
    out: list[AutoRunRowOut] = []
    for run, study in rows:
        state = run_state(db, study, run)
        subject = run.subject or {}
        out.append(
            AutoRunRowOut(
                run_ref=str(study.id),
                name=study.name,
                project=_text_or_none(subject.get("project")),
                revision=_text_or_none(subject.get("revision")),
                profile=f"{run.profile_slug}@{run.profile_version}",
                work_id=run.work_id,
                work_name=work_names.get(run.work_id) if run.work_id else None,
                state=state,
                export_state=run.export_state,
                detail=_detail(state, run),
                points_total=study.point_count,
                points_done=counts.get((study.id, "ok"), 0),
                points_failed=counts.get((study.id, "failed"), 0),
                created_at=run.created_at,
                exported_at=run.exported_at,
                shared_at=study.exported_at,
            )
        )
    return out, total


# --- 저절로 내보내기(ADR 0016 의 6) ----------------------------------------------------

#: 첫 시도부터 이만큼 지나면 `failed` 로 하고 까닭을 남긴다.
EXPORT_GIVE_UP = timedelta(minutes=30)

#: 한 바퀴에 몇 개까지 — 큰 스터디 여럿이 한 바퀴를 오래 붙잡지 않게. 남은 것은 다음 바퀴.
EXPORT_BATCH = 10


def export_waiting(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """내보내기를 기다리는 자동 실행을 한 바퀴 — 옮긴 상태별 개수.

    워커의 살림살이가 30초마다 부른다(자문 잠금 `doe-auto-export` 를 잡은 한 서버만). 생성이
    끝난 것만 집는다. 워커가 재시작해도 `waiting` 이 DB 에 남아 다음 바퀴에 잇는다."""
    moved: Counter[str] = Counter()
    rows = list(
        db.scalars(
            select(AutoRun)
            .where(AutoRun.export_state == "waiting")
            .order_by(AutoRun.created_at)
            .limit(EXPORT_BATCH)
        )
    )
    for run in rows:
        moved[_advance(db, run, now or datetime.now(UTC))] += 1
    return dict(moved)


def _finish(db: Session, run: AutoRun, state: str, why: str = "") -> str:
    run.export_state = state
    run.export_error = why
    db.commit()
    return state


def _advance(db: Session, run: AutoRun, now: datetime) -> str:
    """자동 실행 하나를 한 걸음 — 생성 결과를 보고 내보내거나 끝을 적는다.

    | 생성 결과 | 할 일 |
    | done, 성공한 점이 하나 이상 | 내보낸다 → exported |
    | done, 성공한 점이 없다 | failed(모든 점 실패) |
    | failed | failed(작업의 까닭) |
    | cancelled | cancelled |

    내보내기가 막히면(표지가 없다 · 다른 곳이 내보내는 중 · 쓰지 못함) 다음 바퀴에 다시 한다.
    처음 시도부터 30분이 지나면 failed 다."""
    study = db.get(DoeStudy, run.study_id)
    job = db.get(Job, study.job_id) if study is not None and study.job_id else None
    if study is None or job is None:
        return _finish(db, run, "failed", "생성 작업을 찾을 수 없습니다.")
    if job.status in ("queued", "running"):
        return "waiting"
    if job.status == "cancelled":
        return _finish(db, run, "cancelled", job.error or "생성이 취소되었습니다.")
    if job.status == "failed":
        return _finish(
            db, run, "failed", f"생성 실패: {job.error or '원인이 기록되지 않았습니다.'}"
        )
    ok, failed = _point_counts(db, study)
    if ok == 0:
        return _finish(db, run, "failed", f"모든 설계점이 실패했습니다({failed}개).")
    started = run.export_started_at or now
    run.export_started_at = started
    run.export_tries += 1
    db.commit()
    try:
        doe.export_study(db, study, auto=True)
    except Exception as failure:  # 무엇이든 — 바퀴를 멈추지 않고 다시 시도하거나 끝을 적는다
        db.rollback()
        why = (
            f"[{failure.code}] {failure.message}"
            if isinstance(failure, AppError)
            else f"{type(failure).__name__}: {failure}"
        )
        if not isinstance(failure, AppError):
            logger.exception("자동 내보내기 중 예외 (스터디 %s)", run.study_id)
        if now - started >= EXPORT_GIVE_UP:
            return _finish(
                db, run, "failed", f"30분 동안 내보내지 못했습니다. 마지막 오류: {why}"
            )
        run.export_error = why
        db.commit()
        return "waiting"
    run.exported_at = study.exported_at
    return _finish(db, run, "exported")


# --- auto_result(ADR 0016 의 8) --------------------------------------------------------

#: 형상 생성 단계는 공학 합부를 판정하지 않는다 — 봉투의 첫 메모.
NO_VERDICT = "형상 생성 단계라 공학 합부를 판정하지 않는다"

#: 실패한 점의 까닭 한 줄의 길이.
WHY_MAX = 300


def result(db: Session, run_ref: str) -> AutoResultOut:
    """`auto_result` — 공유 폴더에 놓인 실행의 봉투. 끝나지 않았으면 `not_done`(지금 `state`).

    `folder` 항목은 두지 않는다 — 해석 서버가 여는 경로를 CompCore 는 모른다. 폴더 이름은
    메모에 참고로 적는다. `compcore_study` 의 `location` = 스터디 id 는 SimEngBay 와의
    약속이다(그쪽이 공유 폴더에서 `study.json` 의 id 로 찾는다)."""
    study, run = run_by_ref(db, run_ref)
    state = run_state(db, study, run)
    if state != "done":
        raise AppError(
            code("AUTO", 10),
            f"아직 끝나지 않은 실행입니다(state: {state}).",
            status=409,
            details=_reason("not_done", state=state),
        )
    ok, failed = _point_counts(db, study)
    subject = dict(run.subject or {})
    refs = dict(subject.get("refs") or {})
    if run.work_id is not None:
        refs["compcore"] = str(run.work_id)
    subject["refs"] = refs
    notes = [NO_VERDICT]
    if study.export_dir:
        notes.append(f"공유 폴더: {Path(study.export_dir).name}")
    misses = db.execute(
        select(DoePoint.number, DoePoint.error)
        .where(DoePoint.study_id == study.id, DoePoint.status == "failed")
        .order_by(DoePoint.number)
        .limit(WHY_SHOWN)
    ).all()
    for number, error in misses:
        notes.append(f"p{number:04d} 실패: {(error or '까닭을 남기지 않았습니다.')[:WHY_MAX]}")
    if failed > len(misses):
        notes.append(f"그 밖에 실패한 점 {failed - len(misses)}개")
    finished = run.exported_at or study.exported_at or run.updated_at
    return AutoResultOut(
        run_ref=str(study.id),
        subject=subject,
        profile=run.profile_slug,
        app_version=app_version.current() or "unknown",
        verdict="unknown",
        metrics=[
            AutoMetricOut(
                name="points_total", label="설계점", unit="개", value=study.point_count
            ),
            AutoMetricOut(name="points_done", label="만든 점", unit="개", value=ok),
            AutoMetricOut(name="points_failed", label="실패한 점", unit="개", value=failed),
        ],
        artifacts=[ArtifactRefOut(kind="compcore_study", location=str(study.id))],
        inputs=[InputOut(**one) for one in run.inputs or []],
        notes=notes,
        finished_at=utc_stamp(finished) if finished else "",
    )
