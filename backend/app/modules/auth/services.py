"""인증 로직. 오류는 전부 AppError 로 던진다."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.accounts.models import User
from app.modules.auth import security
from app.modules.auth.models import PersonalAccessToken, RefreshToken
from app.modules.auth.schemas import PatOut, UserOut, WorkspaceMembershipOut
from app.modules.workspaces import services as workspaces
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.shared.errors import AppError, Forbidden, NotFound, code

_INVALID_LOGIN = "아이디 또는 비밀번호가 올바르지 않습니다."

#: 임시 비밀번호(`must_change_password`)인 사람에게 — 그 로그인 세션이 열어 둔 길(내 정보 ·
#: 비밀번호 변경 · 로그아웃, `shared/auth.py`) 밖을 부를 때와 액세스 토큰을 발급하려 할 때
#: (AUTH-115, SP ADR 0123 B7).
MUST_CHANGE_PASSWORD = code("AUTH", 115)
MUST_CHANGE_PASSWORD_MESSAGE = (
    "임시 비밀번호를 먼저 변경하십시오. 변경하기 전에는 내 정보 조회, 비밀번호 변경, "
    "로그아웃만 할 수 있고 액세스 토큰도 발급할 수 없습니다(화면에서 로그인하면 변경 화면이 "
    "열립니다)."
)


def _now() -> datetime:
    return datetime.now(UTC)


def ensure_can_sign_in(user: User) -> None:
    if user.deleted_at is not None:
        raise Forbidden(code("AUTH", 2), "삭제된 계정입니다. 관리자에게 문의하십시오.")
    if user.status != "active":
        raise Forbidden(code("AUTH", 2), "정지된 계정입니다. 관리자에게 문의하십시오.")


#: 시험이 갈아 끼운다 — 실제로 자면 시험이 30초씩 선다.
_sleep = time.sleep


def login_delay_seconds(failures: int) -> float:
    """이번 실패가 몇 번째인가 -> 몇 초 늦출까. **잠금은 없다.**"""
    settings = get_settings()
    over = failures - settings.login_delay_after + 1
    if over <= 0:
        return 0.0
    return float(
        min(settings.login_delay_step_seconds * over, settings.login_delay_max_seconds)
    )


def _note_failure(db: Session, user: User) -> float:
    settings = get_settings()
    now = _now()
    window = timedelta(minutes=settings.login_failure_window_minutes)
    if user.last_failed_login_at is None or now - user.last_failed_login_at > window:
        user.failed_logins = 0
    user.failed_logins += 1
    user.last_failed_login_at = now
    db.commit()
    return login_delay_seconds(user.failed_logins)


def authenticate(db: Session, email: str, password: str) -> User:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))

    # 계정이 없을 때도 해시 비교를 한 번 수행해 응답 시간으로 계정 존재 여부가 새지 않게.
    if user is None:
        security.verify_password(password, security.hash_password("dummy"))
        raise AppError(code("AUTH", 1), _INVALID_LOGIN, status=401)

    if not security.verify_password(password, user.password_hash):
        delay = _note_failure(db, user)
        if delay > 0:
            _sleep(delay)
        raise AppError(code("AUTH", 1), _INVALID_LOGIN, status=401)

    ensure_can_sign_in(user)
    if user.failed_logins:
        user.failed_logins = 0
        user.last_failed_login_at = None
        db.commit()
    return user


def issue_session(db: Session, user: User, user_agent: str | None) -> tuple[str, int, str]:
    """(access JWT, 만료 초, refresh 평문)."""
    settings = get_settings()
    raw = security.new_opaque_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=security.hash_token(raw),
            expires_at=_now() + timedelta(days=settings.refresh_token_days),
            user_agent=(user_agent or "")[:300] or None,
        )
    )
    db.commit()
    access, expires_in = security.create_access_token(user.id)
    return access, expires_in, raw


#: 회전한 옛 토큰을 **동시 갱신**으로 봐 주는 시간(React StrictMode 의 이중 effect).
REFRESH_GRACE = timedelta(seconds=30)


def rotate_refresh(
    db: Session, raw: str, user_agent: str | None
) -> tuple[User, str, int, str]:
    token = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == security.hash_token(raw))
    )
    if token is None:
        raise AppError(
            code("AUTH", 3), "세션이 만료되었습니다. 다시 로그인하십시오.", status=401
        )

    if token.revoked_at is not None:
        replacement = (
            db.get(RefreshToken, token.replaced_by_id) if token.replaced_by_id else None
        )
        just_rotated = _now() - token.revoked_at <= REFRESH_GRACE
        if replacement is not None and just_rotated and replacement.revoked_at is None:
            token = replacement
        else:
            revoke_all_for_user(db, token.user_id)
            raise AppError(
                code("AUTH", 5),
                "세션이 무효화되었습니다. 다시 로그인하십시오.",
                status=401,
                details={"reason": "reuse_of_revoked_token"},
            )

    if token.expires_at <= _now():
        raise AppError(
            code("AUTH", 3), "세션이 만료되었습니다. 다시 로그인하십시오.", status=401
        )

    user = db.get(User, token.user_id)
    if user is None:
        raise Forbidden(code("AUTH", 2), "삭제된 계정입니다. 관리자에게 문의하십시오.")
    ensure_can_sign_in(user)

    settings = get_settings()
    new_raw = security.new_opaque_token()
    new_token = RefreshToken(
        user_id=user.id,
        token_hash=security.hash_token(new_raw),
        expires_at=_now() + timedelta(days=settings.refresh_token_days),
        user_agent=(user_agent or "")[:300] or None,
    )
    db.add(new_token)
    db.flush()

    token.revoked_at = _now()
    token.replaced_by_id = new_token.id
    db.commit()

    access, expires_in = security.create_access_token(user.id)
    return user, access, expires_in, new_raw


def revoke_refresh(db: Session, raw: str) -> None:
    token = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == security.hash_token(raw))
    )
    if token is not None and token.revoked_at is None:
        token.revoked_at = _now()
        db.commit()


def revoke_all_for_user(db: Session, user_id: uuid.UUID) -> None:
    tokens = db.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)
        )
    ).all()
    for token in tokens:
        token.revoked_at = _now()
    db.commit()


def change_password(db: Session, user: User, current: str, new: str) -> None:
    if not security.verify_password(current, user.password_hash):
        raise AppError(code("AUTH", 4), "현재 비밀번호가 올바르지 않습니다.", status=400)
    if current == new:
        raise AppError(code("AUTH", 6), "이전과 다른 비밀번호를 사용하십시오.", status=400)

    user.password_hash = security.hash_password(new)
    user.must_change_password = False
    db.commit()
    # 비밀번호를 바꾼 이유가 유출일 수 있으므로 기존 세션을 전부 끊는다.
    revoke_all_for_user(db, user.id)


def user_out(db: Session, user: User) -> UserOut:
    """로그인한 사람 — 소속 부서까지(StandardPlatform 의 `user_out` 그대로, ADR 0008)."""
    rows = db.execute(
        select(WorkspaceMember, Workspace)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user.id)
    ).all()
    # 순서와 경로는 **조직도가 정한다** — 이름순이면 부서 선택기의 순서가 부서 관리 화면과
    # 갈린다.
    tree = {node.id: (depth, path) for node, depth, path in workspaces.ordered_tree(db)}
    order = {node_id: index for index, node_id in enumerate(tree)}
    rows = sorted(rows, key=lambda pair: order.get(pair[1].id, 10**6))
    home_slug: str | None = None
    if user.home_workspace_id is not None:
        home = db.get(Workspace, user.home_workspace_id)
        home_slug = home.slug if home else None
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        status=user.status,
        is_system_admin=user.is_system_admin,
        must_change_password=user.must_change_password,
        home_workspace_slug=home_slug,
        memberships=[
            WorkspaceMembershipOut(
                workspace_id=workspace.id,
                slug=workspace.slug,
                name=workspace.name,
                path=tree.get(workspace.id, (0, workspace.name))[1],
                depth=tree.get(workspace.id, (0, workspace.name))[0],
                role=member.role,
            )
            for member, workspace in rows
        ],
    )


# --- PAT ---------------------------------------------------------------------

#: 아는 범위와 뜻. 화면과 MCP 안내가 이것을 읽는다 — 손으로 두 벌 적지 않는다.
SCOPES: dict[str, str] = {
    "read": (
        "조회 권한입니다. 내 작업, 부품, 지그, 작업 상태를 조회하고 레시피를 검증하거나 "
        "미리 볼 수 있습니다."
    ),
    "write": (
        "생성·수정 권한입니다. 작업과 버전을 저장하고, 지그를 생성하며, 부품과 지그를 "
        "등록할 수 있습니다."
    ),
    "act_for_others": (
        "대행 권한입니다. 대상 사용자를 지정하여 해당 사용자의 이름으로 생성합니다. "
        "오케스트레이터(자동화 시스템)용 권한입니다. 서비스 계정이 생성한 항목이 서비스 계정 "
        "소유로만 남으면 실제 사용자가 본인의 활동에서 조회할 수 없기 때문입니다. 다른 "
        "사용자의 이름을 사용하는 권한이므로 꼭 필요한 토큰에만 부여하십시오."
    ),
    # StandardPlatform 에서 들인 온톨로지 · 객체 · 코어 API 의 범위(ADR 0008) — 경로마다 좁게
    # 연다. `write` 는 여전히 모든 쓰기를 연다.
    "ontology:write": (
        "온톨로지 정의 수정 권한입니다. 타입, 속성, 관계, 묶음과 지표 정의를 만들고 고칩니다. "
        "데이터(객체)는 고치지 못합니다."
    ),
    "objects:write": (
        "객체 수정 권한입니다. 온톨로지 객체와 관계를 만들고 고치며, 일괄 입력과 첨부를 "
        "합니다. 정의(타입 · 속성)는 고치지 못합니다."
    ),
    "core:read": (
        "코어 API 조회 권한입니다. 바깥 시스템이 공개된 기준정보(/api/core)만 읽습니다. 다른 "
        "자료는 읽지 못합니다."
    ),
}


def create_pat(
    db: Session, user: User, name: str, expires_in_days: int | None, scopes: list[str]
) -> tuple[str, PatOut]:
    # **임시 비밀번호인 동안은 발급하지 않는다**(SP ADR 0123 B7) — 로그인 세션은 이 길에 닿기
    # 전에 막히지만(`shared/auth._enforce_password_change`), 전에 발급한 토큰으로 새 토큰을
    # 만들거나 이 함수를 부르는 새 길이 생겨도 샌 임시 비밀번호로 오래 사는 자격이 나가지 않게.
    if user.must_change_password:
        raise Forbidden(
            MUST_CHANGE_PASSWORD,
            MUST_CHANGE_PASSWORD_MESSAGE,
            details={"must_change_password": True},
        )
    granted = list(dict.fromkeys(scopes or ["read"]))
    unknown = [one for one in granted if one not in SCOPES]
    if unknown:
        raise AppError(
            code("AUTH", 107),
            f"알 수 없는 범위({', '.join(unknown)})입니다.",
            status=400,
            details={"known": list(SCOPES)},
        )
    # **대행은 남의 이름을 빌리는 일이다** — 아무나 제 토큰에 주면 남의 이름으로 DOE 를 만들고
    # 그 사람의 비공개 조건을 받아 갈 수 있었다(2026-10-04 점검).
    if "act_for_others" in granted and not user.is_system_admin:
        raise Forbidden(
            code("AUTH", 108),
            "대행(act_for_others) 범위는 시스템 관리자만 토큰에 부여할 수 있습니다.",
        )
    raw, prefix, token_hash = security.new_pat()
    pat = PersonalAccessToken(
        user_id=user.id,
        name=name.strip(),
        prefix=prefix,
        token_hash=token_hash,
        scopes=granted,
        expires_at=_now() + timedelta(days=expires_in_days) if expires_in_days else None,
    )
    db.add(pat)
    db.commit()
    db.refresh(pat)
    return raw, PatOut.model_validate(pat)


def list_pats(db: Session, user: User) -> list[PatOut]:
    rows = db.scalars(
        select(PersonalAccessToken)
        .where(PersonalAccessToken.user_id == user.id)
        .order_by(PersonalAccessToken.created_at.desc())
    ).all()
    return [PatOut.model_validate(row) for row in rows]


def revoke_pat(db: Session, user: User, pat_id: uuid.UUID) -> None:
    pat = db.get(PersonalAccessToken, pat_id)
    if pat is None or pat.user_id != user.id:
        raise NotFound(code("AUTH", 7), "토큰을 찾을 수 없습니다.")
    if pat.revoked_at is None:
        pat.revoked_at = _now()
        db.commit()


def resolve_pat(db: Session, raw: str) -> tuple[User, PersonalAccessToken] | None:
    """PAT 평문으로 (사용자, 토큰). 유효하지 않으면 None. 토큰까지 돌려주는 이유: 부르는 쪽이
    범위를 봐야 한다."""
    pat = db.scalar(
        select(PersonalAccessToken).where(
            PersonalAccessToken.token_hash == security.hash_token(raw)
        )
    )
    if pat is None or pat.revoked_at is not None:
        return None
    if pat.expires_at is not None and pat.expires_at <= _now():
        return None
    user = db.get(User, pat.user_id)
    if user is None or not user.can_sign_in:
        return None
    pat.last_used_at = _now()
    db.commit()
    return user, pat
