"""자동 파이프라인 ① — 서비스 계정의 좁은 범위와 profile 판 쌓기(ADR 0016 의 1 · 2).

게이트웨이 위임 창구는 진짜로 돈다 — 서비스 계정 이메일로 받은 토큰이 `/api/auto/` 밖으로 못
나가는지를 그 토큰으로 직접 본다.
"""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.auth.models import PersonalAccessToken
from tests.api.conftest import Signed, make_user

SECRET = "gateway-shared-secret"

BODY: dict[str, Any] = {
    "factors": [{"name": "두께", "mode": "range", "start": 1, "end": 3, "steps": 3}],
    "method": "factorial",
    "seed": 7,
}


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "heax_sso_secret", SECRET)
    monkeypatch.setattr(settings, "heax_sso_allowed_ips", "")
    monkeypatch.setattr(settings, "heax_sso_jit_create", True)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, db: Session) -> str:
    """서비스 계정 — 운영자가 먼저 만든 계정 줄과 `.env` 의 이메일."""
    user = make_user(db, label="autopipe", is_system_admin=False)
    monkeypatch.setattr(get_settings(), "auto_service_email", user.email.upper())
    return user.email


def _delegate(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/auth/sso",
        headers={
            "X-Heax-Gateway-Secret": SECRET,
            "X-Hwax-Delegate-Email": email,
            "X-Heax-User-Name": quote("게이트웨이"),
            "X-Heax-Client": "autopipe",
        },
    )
    assert response.status_code == 200, response.text
    return str(response.json()["data"]["access_token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _slug() -> str:
    return f"bracket-{uuid.uuid4().hex[:6]}"


# ── 서비스 계정 ─────────────────────────────────────────────────────────────────


def test_서비스_계정의_위임_토큰은_auto_범위만이고_api_auto_밖으로_못_나간다(
    client: TestClient, db: Session, gateway: None, service: str
) -> None:
    token = _delegate(client, service)
    row = db.scalar(
        select(PersonalAccessToken).where(PersonalAccessToken.name.like("%autopipe%"))
    )
    assert row is not None and sorted(row.scopes) == ["auto", "portal"]

    catalog = client.get("/api/auto/profiles", headers=_bearer(token))
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()["service_identity"] is True

    # 읽기도 쓰기도 그 자리 밖은 막힌다 — `portal` 은 길을 열지 않는다(표시일 뿐이다).
    assert client.get("/api/works", headers=_bearer(token)).status_code == 403
    assert client.get("/api/doe", headers=_bearer(token)).status_code == 403
    assert client.post("/api/doe", headers=_bearer(token), json={}).status_code == 403
    assert client.get("/api/auth/me", headers=_bearer(token)).status_code == 403


def test_다른_사람의_위임_토큰은_그대로_read_write_portal(
    client: TestClient, db: Session, gateway: None, service: str
) -> None:
    person = make_user(db, label="person", is_system_admin=False)
    _delegate(client, person.email)
    row = db.scalar(
        select(PersonalAccessToken).where(PersonalAccessToken.user_id == person.id)
    )
    assert row is not None and sorted(row.scopes) == ["portal", "read", "write"]


def test_service_identity_는_설정과_계정이_다_있어야_참(
    client: TestClient, db: Session, admin: Signed, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_service_email", "")
    assert (
        client.get("/api/auto/profiles", headers=admin.headers).json()["service_identity"]
        is False
    )
    status = client.get("/api/auto/admin/service", headers=admin.headers).json()
    assert (status["email"], status["account"], status["service_identity"]) == (
        "",
        "unset",
        False,
    )

    monkeypatch.setattr(settings, "auto_service_email", "nobody-autopipe@example.local")
    status = client.get("/api/auto/admin/service", headers=admin.headers).json()
    assert status["account"] == "missing" and status["service_identity"] is False

    user = make_user(db, label="autopipe", is_system_admin=False)
    monkeypatch.setattr(settings, "auto_service_email", user.email)
    assert (
        client.get("/api/auto/admin/service", headers=admin.headers).json()["service_identity"]
        is True
    )
    user.status = "suspended"
    db.commit()
    status = client.get("/api/auto/admin/service", headers=admin.headers).json()
    assert status["account"] == "inactive" and status["service_identity"] is False


# ── profile ───────────────────────────────────────────────────────────────────


def test_profile_은_꺼진_채로_생기고_켠_것만_auto_profiles_에_나온다(
    client: TestClient, admin: Signed
) -> None:
    slug = _slug()
    made = client.post(
        "/api/auto/admin/profiles",
        headers=admin.headers,
        json={"slug": slug, "title": "브래킷 두께 훑기", "body": BODY},
    )
    assert made.status_code == 201, made.text
    out = made.json()
    assert out["enabled"] is False and out["version"] == 1
    assert out["current"]["body"]["factors"][0]["name"] == "두께"
    assert len(out["current"]["content_sha256"]) == 64

    listed = client.get("/api/auto/profiles", headers=admin.headers).json()
    assert slug not in [one["id"] for one in listed["profiles"]]
    assert listed["app_version"]

    on = client.post(
        f"/api/auto/admin/profiles/{slug}/enabled",
        headers=admin.headers,
        json={"enabled": True},
    )
    assert on.status_code == 200 and on.json()["enabled"] is True
    entry = next(
        one
        for one in client.get("/api/auto/profiles", headers=admin.headers).json()["profiles"]
        if one["id"] == slug
    )
    assert entry == {
        "id": slug,
        "title": "브래킷 두께 훑기",
        "version": 1,
        "inputs": [],
        "sync": False,
        "outputs": ["compcore_study", "metrics"],
        # 대략치 — 제약을 거르기 전의 설계점 수(두께 3단계).
        "cost": {"points": 3},
    }


def test_내용을_고치면_새_판_같은_내용이나_제목만이면_판이_그대로(
    client: TestClient, admin: Signed
) -> None:
    slug = _slug()
    client.post(
        "/api/auto/admin/profiles",
        headers=admin.headers,
        json={"slug": slug, "title": "처음", "body": BODY},
    )
    first = client.get(f"/api/auto/admin/profiles/{slug}", headers=admin.headers).json()

    same = client.patch(
        f"/api/auto/admin/profiles/{slug}", headers=admin.headers, json={"body": BODY}
    )
    assert same.json()["version"] == 1

    titled = client.patch(
        f"/api/auto/admin/profiles/{slug}", headers=admin.headers, json={"title": "둘째"}
    )
    assert titled.json()["version"] == 1 and titled.json()["title"] == "둘째"

    changed = client.patch(
        f"/api/auto/admin/profiles/{slug}",
        headers=admin.headers,
        json={"body": {**BODY, "seed": 8}},
    )
    assert changed.json()["version"] == 2
    assert changed.json()["current"]["content_sha256"] != first["current"]["content_sha256"]

    history = client.get(f"/api/auto/admin/profiles/{slug}/versions", headers=admin.headers)
    assert [one["version"] for one in history.json()] == [2, 1]
    assert history.json()[1]["body"]["seed"] == 7


def test_어느_작업에도_못_거는_profile_은_저장하지_않는다(
    client: TestClient, admin: Signed
) -> None:
    def make(body: dict[str, Any]) -> Any:
        return client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": _slug(), "title": "틀린 것", "body": body},
        )

    twice = make({"factors": [{"name": "a", "value": 1}, {"name": "a", "value": 2}]})
    assert twice.status_code == 400 and twice.json()["error"]["code"].endswith("AUTO-0002")
    assert "두 번" in twice.json()["error"]["message"]
    open_range = make({"factors": [{"name": "a", "mode": "range", "start": 1}]})
    assert open_range.status_code == 400 and "인자" in open_range.json()["error"]["message"]
    too_many = make({**BODY, "constraints": [f"두께 > {n}" for n in range(21)]})
    assert too_many.status_code == 422  # 제약은 스무 줄까지(요청 모양에서 막는다)
    assert make({**BODY, "method": "table"}).status_code == 422
    # 제약의 이름은 작업의 도면 변수를 알아야 본다 — 저장 때는 모양만, 이름은 확인 때.
    later = make({**BODY, "constraints": ["없는이름 > 1"]})
    assert later.status_code == 201


def test_같은_slug_는_409(client: TestClient, admin: Signed) -> None:
    slug = _slug()
    payload = {"slug": slug, "title": "하나", "body": BODY}
    assert (
        client.post(
            "/api/auto/admin/profiles", headers=admin.headers, json=payload
        ).status_code
        == 201
    )
    again = client.post("/api/auto/admin/profiles", headers=admin.headers, json=payload)
    assert again.status_code == 409 and again.json()["error"]["code"].endswith("AUTO-0005")


def test_profile_관리는_시스템_관리자만_포털_위임으로는_관리자도_못_한다(
    client: TestClient, db: Session, member: Signed, gateway: None
) -> None:
    payload = {"slug": _slug(), "title": "몰래", "body": BODY}
    assert (
        client.post(
            "/api/auto/admin/profiles", headers=member.headers, json=payload
        ).status_code
        == 403
    )
    assert client.get("/api/auto/admin/profiles", headers=member.headers).status_code == 403

    boss = make_user(db, label="boss", is_system_admin=True)
    portal_token = _delegate(client, boss.email)
    blocked = client.post(
        "/api/auto/admin/profiles", headers=_bearer(portal_token), json=payload
    )
    assert blocked.status_code == 403
