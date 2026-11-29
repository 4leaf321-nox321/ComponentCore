"""POST 지만 읽기인 자리 — **그 주소 · 그 모양만** 읽기 토큰으로 된다(`main.py` 의
`register_read_only_post*`, SP ADR 0098 §2 · 0102 §7).

  읽기로 연 주소의 **아래**는 읽기가 아니다 — 앞머리로 열던 때는 slug 가 `plan` 인 지표의
    재계산 · 경보(`/api/metrics/plan/recompute`)까지 읽기 토큰으로 됐다
  레시피 검증 · 미리보기(`/api/cad/recipe/*`)는 한 마디 아래만
  태그로 비슷한 기록 찾기(`/api/objects/{타입}/similar`)는 읽기 — 전에는 쓰기 범위를 요구했다
  정의를 바꾸는 데이터 소스의 두 자리는 `objects:write` 로는 안 된다(정의 범위)
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.shared import scopes
from app.shared.errors import code
from tests.platform.conftest import Signed
from tests.platform.test_ontology import _make_type


def _token(client: TestClient, who: Signed, granted: list[str]) -> dict[str, str]:
    made = client.post(
        "/api/auth/tokens",
        json={"name": f"t-{uuid.uuid4().hex[:8]}", "scopes": granted},
        headers=who.headers,
    )
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def _code(response: object) -> str:
    try:
        return str(response.json()["error"]["code"])  # type: ignore[attr-defined]
    except (ValueError, KeyError, TypeError):
        return ""


def test_읽기로_연_POST_는_그_주소_하나만() -> None:
    assert scopes.is_reading("POST", "/api/metrics/plan") is True
    assert scopes.is_reading("POST", "/api/metrics/plan/recompute") is False
    assert scopes.is_reading("POST", "/api/metrics/plan/alerts") is False
    assert scopes.is_reading("POST", "/api/review/plan") is True
    assert scopes.is_reading("POST", "/api/review/plan/x") is False
    assert scopes.is_reading("POST", "/api/cad/recipe/check") is True
    assert scopes.is_reading("POST", "/api/cad/recipe/preview") is True
    assert scopes.is_reading("POST", "/api/cad/recipe/check/more") is False
    assert scopes.is_reading("POST", "/api/objects/part/similar") is True
    assert scopes.is_reading("POST", "/api/objects/part/x/similar") is False
    assert scopes.is_reading("PATCH", "/api/objects/part/similar") is False


def test_읽기_토큰은_지표_plan_의_재계산을_못_부른다(
    client: TestClient, admin: Signed
) -> None:
    reader = _token(client, admin, ["read"])
    got = client.post("/api/metrics/plan/recompute", headers=reader)
    assert got.status_code == 403 and _code(got) == code("AUTH", 106), got.text


def test_읽기_토큰으로_태그로_비슷한_기록을_묻고_옆의_쓰기는_막힌다(
    client: TestClient, admin: Signed
) -> None:
    reader = _token(client, admin, ["read"])
    part = _make_type(client, admin, label="부품")
    similar = client.post(f"/api/objects/{part}/similar", json={"tags": {}}, headers=reader)
    assert similar.status_code == 200, similar.text
    made = client.post(f"/api/objects/{part}", json={"label": "볼트"}, headers=reader)
    assert made.status_code == 403 and _code(made) == code("AUTH", 106), made.text


def test_객체만_넣는_토큰은_데이터_소스로_정의를_못_바꾼다(
    client: TestClient, admin: Signed
) -> None:
    objects_only = _token(client, admin, ["read", "objects:write"])
    for path in ("/api/datasources/ra-report-type", "/api/datasources/core-subscriptions"):
        got = client.post(path, json={}, headers=objects_only)
        assert got.status_code == 403 and _code(got) == code("AUTH", 106), (path, got.text)
    assert scopes.needed_scope("/api/datasources/ra-report-type") == "ontology:write"
    assert scopes.needed_scope("/api/datasources/x/sync") == "objects:write"
