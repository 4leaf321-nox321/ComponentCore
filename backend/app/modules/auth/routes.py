"""인증 라우터.

**refresh 토큰은 httpOnly 쿠키로만 오간다.** access 토큰은 응답 본문으로만 주고 프론트는
메모리에 둔다. 쿠키 path 를 /api/auth 로 제한해 일반 API 호출에는 실려 나가지 않는다(포털 뒤면
접두어를 붙인 경로 — `cookies`).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.modules.accounts.models import User
from app.modules.auth import services
from app.modules.auth.cookies import clear_refresh_cookie, set_refresh_cookie
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    McpInfoOut,
    PatCreateRequest,
    PatCreateResponse,
    PatOut,
    ProfileUpdateRequest,
    TokenScopesOut,
    UserOut,
)
from app.shared.auth import current_user
from app.shared.errors import AppError, code

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/login",
    response_model=LoginResponse,
    responses={
        401: {"description": "아이디 또는 비밀번호가 틀림 — 계정이 있든 없든 같은 말"},
        429: {
            "description": "로그인 시도 제한 — 그 아이디가 잇단 실패로 막힌 동안(AUTH-0021, "
            "비밀번호를 견주지 않는다) · 로그인 확인이 몰림(AUTH-0022). `Retry-After` 초 뒤에 "
            "다시 보낸다"
        },
    },
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    user = services.authenticate(db, payload.email, payload.password)
    access, expires_in, refresh_raw = services.issue_session(
        db, user, request.headers.get("user-agent")
    )
    set_refresh_cookie(request, response, refresh_raw)
    return LoginResponse(
        access_token=access, expires_in=expires_in, user=services.user_out(db, user)
    )


@router.post("/refresh", response_model=LoginResponse)
def refresh(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> LoginResponse:
    raw = request.cookies.get(get_settings().refresh_cookie_name)
    if not raw:
        raise AppError(code("AUTH", 3), "세션이 없습니다. 로그인하십시오.", status=401)

    user, access, expires_in, new_raw = services.rotate_refresh(
        db, raw, request.headers.get("user-agent")
    )
    set_refresh_cookie(request, response, new_raw)
    return LoginResponse(
        access_token=access, expires_in=expires_in, user=services.user_out(db, user)
    )


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    raw = request.cookies.get(get_settings().refresh_cookie_name)
    if raw:
        services.revoke_refresh(db, raw)
    clear_refresh_cookie(request, response)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user), db: Session = Depends(get_db)) -> UserOut:
    return services.user_out(db, user)


@router.patch("/me", response_model=UserOut)
def update_me(
    payload: ProfileUpdateRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> UserOut:
    user.display_name = payload.display_name.strip()
    db.commit()
    db.refresh(user)
    return services.user_out(db, user)


@router.post("/change-password", status_code=204)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    services.change_password(db, user, payload.current_password, payload.new_password)
    clear_refresh_cookie(request, response)


# --- 개인 토큰(PAT) — 스크립트 · MCP(AI) 용 자격 증명 -----------------------------


@router.get("/mcp-info", response_model=McpInfoOut)
def mcp_info(_: User = Depends(current_user)) -> McpInfoOut:
    """AI 도구 등록 명령에 넣을 MCP 주소 — 설정에 있으면 그것, 없으면 포트만(화면이 호스트를
    안다)."""
    settings = get_settings()
    return McpInfoOut(url=settings.mcp_public_url, port=settings.port + 2)


@router.get("/token-scopes", response_model=TokenScopesOut)
def token_scopes(_: User = Depends(current_user)) -> TokenScopesOut:
    return TokenScopesOut(scopes=list(services.SCOPES), descriptions=dict(services.SCOPES))


@router.post("/tokens", response_model=PatCreateResponse, status_code=201)
def create_token(
    payload: PatCreateRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> PatCreateResponse:
    raw, pat = services.create_pat(
        db, user, payload.name, payload.expires_in_days, payload.scopes
    )
    return PatCreateResponse(token=raw, pat=pat)


@router.get("/tokens", response_model=list[PatOut])
def list_tokens(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[PatOut]:
    return services.list_pats(db, user)


@router.delete("/tokens/{pat_id}", status_code=204)
def revoke_token(
    pat_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> None:
    services.revoke_pat(db, user, pat_id)
