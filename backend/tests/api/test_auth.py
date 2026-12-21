from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.auth import services as auth_services
from app.modules.auth.models import PersonalAccessToken
from app.shared.errors import Forbidden, code
from tests.api.conftest import PASSWORD, Signed, make_user

MUST_CHANGE = code("AUTH", 115)


def test_로그인_후_me(client: TestClient, member: Signed) -> None:
    got = client.get("/api/auth/me", headers=member.headers)
    assert got.status_code == 200, got.text
    assert got.json()["email"] == member.email


def test_틀린_비밀번호는_401_봉투(client: TestClient, db: Session) -> None:
    user = make_user(db, label="x", is_system_admin=False)
    got = client.post("/api/auth/login", json={"email": user.email, "password": "nope"})
    assert got.status_code == 401
    body = got.json()["error"]
    assert body["code"] == "CCR-AUTH-0001"
    assert body["request_id"]


def test_토큰_없이는_401(client: TestClient) -> None:
    assert client.get("/api/auth/me").status_code == 401


def test_refresh_쿠키로_세션이_이어진다(client: TestClient, db: Session) -> None:
    user = make_user(db, label="r", is_system_admin=False)
    login = client.post("/api/auth/login", json={"email": user.email, "password": PASSWORD})
    assert login.status_code == 200
    refreshed = client.post("/api/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["user"]["email"] == user.email
    # 로그아웃하면 쿠키가 지워져 더는 갱신되지 않는다.
    assert client.post("/api/auth/logout").status_code == 204
    assert client.post("/api/auth/refresh").status_code == 401


def test_비밀번호_변경은_세션을_끊는다(client: TestClient, db: Session) -> None:
    user = make_user(db, label="p", is_system_admin=False)
    login = client.post("/api/auth/login", json={"email": user.email, "password": PASSWORD})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    changed = client.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "another-one"},
        headers=headers,
    )
    assert changed.status_code == 204, changed.text
    assert client.post("/api/auth/refresh").status_code == 401
    again = client.post(
        "/api/auth/login", json={"email": user.email, "password": "another-one"}
    )
    assert again.status_code == 200


def test_계정_관리는_관리자만(client: TestClient, admin: Signed, member: Signed) -> None:
    assert client.get("/api/accounts", headers=member.headers).status_code == 403
    created = client.post(
        "/api/accounts",
        json={"email": "newbie", "display_name": "새 사람"},
        headers=admin.headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["temporary_password"]
    assert body["account"]["must_change_password"] is True


# --- 임시 비밀번호(강제 변경) -----------------------------------------------------------


def _session(client: TestClient, email: str, password: str) -> dict[str, str]:
    login = client.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _tokens_of(db: Session, user_id: object) -> list[object]:
    return list(
        db.scalars(
            select(PersonalAccessToken.id).where(PersonalAccessToken.user_id == user_id)
        )
    )


def test_임시_비밀번호로_받은_세션은_변경부터_하고_토큰도_못_만든다(
    client: TestClient, db: Session, admin: Signed
) -> None:
    """강제 변경을 화면의 이동 가드(`ProtectedRoute`)만 지켰다 — 「샜다」 는 신고로 초기화한
    임시 비밀번호를 본 사람이 API 로 로그인하면 바꾸지 않고 자료를 읽고 액세스 토큰까지
    발급했고, 원래 사람이 뒤에 비밀번호를 변경해도 끊기는 것은 세션뿐이라 그 토큰이 그대로
    통했다(SP ADR 0123 B7). 이제 그 세션은 내 정보 · 비밀번호 변경 · 로그아웃만 한다."""
    user = make_user(db, label="temporary", is_system_admin=False)
    reset = client.post(f"/api/accounts/{user.id}/reset-password", headers=admin.headers)
    assert reset.status_code == 200, reset.text
    temporary = reset.json()["temporary_password"]
    access = _session(client, user.email, temporary)

    me = client.get("/api/auth/me", headers=access)
    assert me.status_code == 200, me.text
    assert me.json()["must_change_password"] is True

    read = client.get("/api/notices", headers=access)
    assert read.status_code == 403, read.text
    error = read.json()["error"]
    assert error["code"] == MUST_CHANGE
    assert "비밀번호를 먼저 변경" in error["message"]
    assert error["details"]["must_change_password"] is True
    assert "POST /api/auth/change-password" in error["details"]["allowed"]

    minted = client.post("/api/auth/tokens", json={"name": "몰래 만든 토큰"}, headers=access)
    assert minted.status_code == 403, minted.text
    assert minted.json()["error"]["code"] == MUST_CHANGE
    assert _tokens_of(db, user.id) == []
    # 내 정보의 수정 · 토큰 목록도 변경한 뒤에 — 열어 둔 것은 셋뿐이다.
    assert (
        client.patch("/api/auth/me", json={"display_name": "남"}, headers=access).status_code
        == 403
    )
    assert client.get("/api/auth/tokens", headers=access).status_code == 403
    # 로그아웃도 열려 있다(refresh 만 폐기한다 — 받은 세션으로 아래 변경은 그대로 된다).
    assert client.post("/api/auth/logout", headers=access).status_code == 204

    changed = client.post(
        "/api/auth/change-password",
        json={"current_password": temporary, "new_password": "my-own-password"},
        headers=access,
    )
    assert changed.status_code == 204, changed.text

    fresh = _session(client, user.email, "my-own-password")
    me = client.get("/api/auth/me", headers=fresh)
    assert me.status_code == 200 and me.json()["must_change_password"] is False
    assert client.get("/api/notices", headers=fresh).status_code == 200
    made = client.post("/api/auth/tokens", json={"name": "내 스크립트"}, headers=fresh)
    assert made.status_code == 201, made.text


def test_관리자가_만든_계정은_첫_로그인에서_변경하기_전에는_내_정보만_읽는다(
    client: TestClient, admin: Signed
) -> None:
    """관리자가 만든 계정도 임시 비밀번호로 시작한다 — 화면을 안 쓰는 계정(스크립트)은 그것을
    영영 안 바꾼 채 모든 기능을 썼다(SP ADR 0123 B7)."""
    made = client.post(
        "/api/accounts",
        json={"email": "first-login", "display_name": "첫 로그인"},
        headers=admin.headers,
    )
    assert made.status_code == 201, made.text
    email = made.json()["account"]["email"]
    access = _session(client, email, made.json()["temporary_password"])
    assert client.get("/api/auth/me", headers=access).status_code == 200
    denied = client.get("/api/workspaces", headers=access)
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == MUST_CHANGE


def test_임시_비밀번호인_동안에도_전에_발급한_액세스_토큰은_통한다(
    client: TestClient, db: Session, admin: Signed
) -> None:
    """막는 것은 로그인 세션과 새 발급이다 — 초기화가 그 사람의 연동을 말없이 끊지 않게
    토큰을 남기는 것과 같은 까닭으로, 이미 발급한 토큰은 그대로 통한다(끊으려면 계정 관리의
    토큰 목록에서 폐기한다). 그 토큰으로 새 토큰을 만들 수는 없다."""
    user = make_user(db, label="integration", is_system_admin=False)
    access = _session(client, user.email, PASSWORD)
    made = client.post(
        "/api/auth/tokens", json={"name": "연동", "scopes": ["write"]}, headers=access
    )
    assert made.status_code == 201, made.text
    pat = {"Authorization": f"Bearer {made.json()['token']}"}

    reset = client.post(f"/api/accounts/{user.id}/reset-password", headers=admin.headers)
    assert reset.status_code == 200, reset.text
    db.refresh(user)
    assert user.must_change_password is True
    assert client.get("/api/notices", headers=pat).status_code == 200
    again = client.post("/api/auth/tokens", json={"name": "토큰으로 만든 토큰"}, headers=pat)
    assert again.status_code == 403, again.text
    assert again.json()["error"]["code"] == MUST_CHANGE
    assert len(_tokens_of(db, user.id)) == 1


def test_임시_비밀번호인_사람에게는_발급_함수도_토큰을_안_내준다(db: Session) -> None:
    """로그인 세션은 발급 길에 닿기 전에 막히지만(`shared/auth.py`) 발급 자체도 거절한다 —
    이 함수를 부르는 새 길이 생겨도 임시 비밀번호인 동안의 토큰이 나가지 않게(SP ADR 0123
    B7)."""
    user = make_user(db, label="minting", is_system_admin=False)
    user.must_change_password = True
    db.commit()
    with pytest.raises(Forbidden) as refused:
        auth_services.create_pat(db, user, "몰래 만든 토큰", None, [])
    assert refused.value.code == MUST_CHANGE
    assert _tokens_of(db, user.id) == []
