"""인증 로직. 오류는 전부 AppError 로 던진다."""

from __future__ import annotations

import contextlib
import functools
import math
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.accounts.models import User
from app.modules.auth import security
from app.modules.auth.models import LoginThrottle, PersonalAccessToken, RefreshToken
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


def login_delay_seconds(failures: int) -> float:
    """이번 실패가 몇 번째인가 -> 그 아이디의 다음 시도를 몇 초 동안 받지 않을까. 문턱 전은 0.

    **잠금은 없다** — 관리자 복구가 서버 콘솔뿐인 시스템에서 잠금은 자해다. 막는 시간은
    길어야 `LOGIN_DELAY_MAX_SECONDS` 라 비밀번호를 아는 사람은 한 번 기다리면 된다. 무차별
    시도는 막힘이 풀리는 순간마다 프로세스 하나에서 아이디당 `LOGIN_SLOTS_PER_ID` 번까지만
    비밀번호를 견준다."""
    settings = get_settings()
    over = failures - settings.login_delay_after + 1
    if over <= 0:
        return 0.0
    return float(
        min(settings.login_delay_step_seconds * over, settings.login_delay_max_seconds)
    )


#: 한 프로세스에서 동시에 도는 로그인 확인의 상한 — 아이디 하나에 · 전부에(SP ADR 0123 B2).
#: 로그인은 동기 라우트라 스레드 자리(anyio 기본 프로세스마다 40)를 쓰고, 화면 · MCP ·
#: 헬스체크도 같은 자리를 쓴다 — 로그인이 그 자리를 다 쥐지 못하게 한다. 막힌 동안에는
#: 비밀번호를 견주지 않으므로 한 번은 수 ms 이고, 견줘도 bcrypt 한 번(1초 안)이다.
#:
#: **원격 주소로는 세지 않는다.** 프록시 뒤(`TRUST_PROXY`)면 원격 주소는 `X-Forwarded-For` 의
#: 맨 앞이라 누구나 바꿔 적을 수 있고, 프록시 뒤인데 끄면 모두가 프록시 주소 하나다 — 주소로
#: 세면 비껴가거나 아래의 「전부」 와 같아진다.
LOGIN_SLOTS_PER_ID = 2
LOGIN_SLOTS = 8
#: 자리가 없을 때의 「다시 시도하십시오」 까지(초, `Retry-After`).
RETRY_AFTER_LOGIN_BUSY = 1
#: 실패 하나가 지우는 지난 줄의 상한 — 공격이 끝나고 한참 조용하다 온 실패 하나가 쌓인 줄을
#: 한꺼번에 지우느라 오래 쥐지 않게.
_SWEEP_LIMIT = 500


class _LoginSlots:
    """지금 이 프로세스에서 도는 로그인 확인 — 아이디(열쇠)마다 · 전부. 자리가 없으면 기다리지
    않고 곧바로 429(기다리게 하면 그 기다림이 다시 스레드를 쥔다)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, int] = {}
        self._total = 0

    @contextlib.contextmanager
    def hold(self, key: str) -> Iterator[None]:
        with self._lock:
            mine = self._held.get(key, 0)
            free = mine < LOGIN_SLOTS_PER_ID and self._total < LOGIN_SLOTS
            if free:
                self._held[key] = mine + 1
                self._total += 1
        if not free:
            raise AppError(
                code("AUTH", 22),
                f"지금 로그인 요청이 몰려 있습니다. {RETRY_AFTER_LOGIN_BUSY}초 뒤에 다시 "
                "시도하십시오.",
                status=429,
                details={"retry_after": RETRY_AFTER_LOGIN_BUSY},
                headers={"Retry-After": str(RETRY_AFTER_LOGIN_BUSY)},
            )
        try:
            yield
        finally:
            with self._lock:
                left = self._held[key] - 1
                if left:
                    self._held[key] = left
                else:
                    del self._held[key]
                self._total -= 1


_login_slots = _LoginSlots()


def _refuse_while_blocked(db: Session, key: str) -> None:
    """그 아이디가 막힌 동안이면 **비밀번호를 견주지 않고** 곧바로 429 와 `Retry-After`.

    재우던 때(`time.sleep`, 2~30초)는 늦춘 요청 하나가 그동안 스레드를 쥐어, 아는 아이디 하나에
    틀린 비밀번호를 동시에 수백 번 보내면 프로세스의 스레드 자리가 잠든 요청으로 다 차 화면 ·
    MCP · 헬스체크까지 멈췄다(SP ADR 0123 B2). 맞는 비밀번호도 막힌 동안은 기다린다 — 견주지
    않으므로 알 수 없다. 이 시도는 실패로 세지 않는다."""
    until = db.scalar(select(LoginThrottle.blocked_until).where(LoginThrottle.key == key))
    now = _now()
    if until is None or until <= now:
        return
    wait = max(1, math.ceil((until - now).total_seconds()))
    raise AppError(
        code("AUTH", 21),
        f"로그인 실패가 잇달아 이 아이디는 잠시 로그인을 받지 않습니다. {wait}초 뒤에 다시 "
        "시도하십시오.",
        status=429,
        details={"retry_after": wait},
        headers={"Retry-After": str(wait)},
    )


def _note_failure(db: Session, key: str) -> None:
    """실패를 세고, 문턱부터는 그 아이디의 다음 시도를 몇 초 동안 막는다. 창이 지났으면
    처음부터.

    **계정이 있든 없든 입력한 아이디로 센다**(SP ADR 0123 B8) — 계정 행에 세던 때는 있는
    아이디만 5번째 응답부터 2초 넘게 늦어, 후보 아이디마다 대여섯 번 틀려 보면 있는 아이디가
    갈렸다."""
    settings = get_settings()
    now = _now()
    window = timedelta(minutes=settings.login_failure_window_minutes)
    # 지난 줄부터 지운다 — **따로 커밋하고, 남이 쥔 줄은 건너뛴다**(SKIP LOCKED). 아래 줄을 쥔
    # 채 지우거나 남의 지우기 · 세기를 기다리면, 동시에 실패한 여럿이 서로를 기다리며 스레드를
    # 쥔다. 한 번에 지우는 줄도 한정한다 — 실패 하나가 줄을 하나만 만드니 그래도 쌓이지 않는다.
    expired = (
        select(LoginThrottle.key)
        .where(LoginThrottle.expires_at < now)
        .limit(_SWEEP_LIMIT)
        .with_for_update(skip_locked=True)
    )
    db.execute(delete(LoginThrottle).where(LoginThrottle.key.in_(expired.scalar_subquery())))
    db.commit()
    # 동시에 틀린 여럿이 하나도 잃지 않게 DB 가 센다(그 줄의 잠금이 차례를 세운다).
    failures = db.execute(
        pg_insert(LoginThrottle)
        .values(key=key, failures=1, expires_at=now + window)
        .on_conflict_do_update(
            index_elements=[LoginThrottle.key],
            set_={
                "failures": case(
                    (LoginThrottle.expires_at < now, 1),
                    else_=LoginThrottle.failures + 1,
                ),
                "expires_at": func.greatest(LoginThrottle.blocked_until, now + window),
            },
        )
        .returning(LoginThrottle.failures)
    ).scalar_one()
    delay = login_delay_seconds(failures)
    if delay > 0:
        until = now + timedelta(seconds=delay)
        db.execute(
            update(LoginThrottle)
            .where(LoginThrottle.key == key)
            .values(
                blocked_until=func.greatest(LoginThrottle.blocked_until, until),
                expires_at=func.greatest(LoginThrottle.expires_at, until),
            )
        )
    db.commit()


def forget_login_failures(db: Session, login_id: str) -> None:
    """그 아이디의 잇단 실패 · 막힘을 지운다 — 맞는 비밀번호로 들어왔을 때 · 관리자가
    비밀번호를 초기화할 때 · 콘솔 복구 도구(`scripts/set_admin.py`). **커밋하지 않는다.**"""
    key = security.login_key(normalize_login_id(login_id))
    db.execute(delete(LoginThrottle).where(LoginThrottle.key == key))


def normalize_login_id(email: str) -> str:
    """로그인 아이디를 견줄 모양으로 — 앞뒤 공백을 떼고 소문자."""
    return email.strip().lower()


@functools.cache
def _dummy_hash() -> str:
    """없는 계정과 견줄 해시 — 한 번만 만든다. 요청마다 새로 만들면(bcrypt 한 번 더) 없는
    계정 쪽이 두 배 느려져 응답 시간으로 계정이 있는지 샌다(SP ADR 0123 B8)."""
    return security.hash_password("dummy")


def authenticate(db: Session, email: str, password: str) -> User:
    login_id = normalize_login_id(email)
    key = security.login_key(login_id)
    with _login_slots.hold(key):
        _refuse_while_blocked(db, key)
        user = db.scalar(select(User).where(User.email == login_id))

        # 계정이 없을 때도 해시 비교를 **한 번만** 수행하고 같은 길로 실패를 세어, 응답
        # 시간으로 계정 존재 여부가 새지 않게 한다 — 미리 만든 해시와 견준다(`_dummy_hash`).
        if user is None:
            security.verify_password(password, _dummy_hash())
            _note_failure(db, key)
            raise AppError(code("AUTH", 1), _INVALID_LOGIN, status=401)

        if not security.verify_password(password, user.password_hash):
            # **세고 나서 거절한다.** 거절부터 하면 다음 시도가 막기 전에 온다.
            _note_failure(db, key)
            raise AppError(code("AUTH", 1), _INVALID_LOGIN, status=401)

    ensure_can_sign_in(user)
    forget_login_failures(db, login_id)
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
