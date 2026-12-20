"""지운 속성의 키로 다시 만들면 남은 저장값이 되살아난다 — 세고, 새 정의의 종류에 안 맞으면
막는다(`ontology/revived.py`, SP ADR 0103 §5 · SP `test_plan_guards.py` 의 3절)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.ontology.models import OntologySnapshot
from tests.platform.conftest import Signed
from tests.platform.test_ontology import _make_object, _make_property, _make_type


def _hex() -> str:
    return uuid.uuid4().hex[:10]


def _code(response: Any) -> str:
    return str(response.json().get("error", {}).get("code", ""))


def _import(client: TestClient, admin: Signed, schema: dict[str, Any], **params: Any) -> Any:
    return client.post(
        "/api/ontology/import", params=params, json=schema, headers=admin.headers
    )


def _orphaned(client: TestClient, admin: Signed, value: Any = "열두 개") -> tuple[str, str]:
    """글 칸 memo 에 값을 넣고 속성을 지운다 — 값은 남는다."""
    label = f"부품 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(client, admin, kind, key="memo", label="메모", data_type="text")
    _make_object(client, admin, kind, label="볼트", properties={"memo": value})
    gone = client.delete(f"/api/ontology/types/{kind}/properties/memo", headers=admin.headers)
    assert gone.status_code == 204, gone.text
    return kind, label


def test_지운_키로_속성을_다시_만들면_남은_값을_세고_안_맞으면_막는다(
    client: TestClient, admin: Signed
) -> None:
    kind, _label = _orphaned(client, admin)
    path = f"/api/ontology/types/{kind}/properties"
    refused = client.post(
        path,
        json={"key": "memo", "label": "개수", "data_type": "number"},
        headers=admin.headers,
    )
    assert refused.status_code == 409 and _code(refused).endswith("ONTOLOGY-0094"), (
        refused.text
    )
    message = refused.json()["error"]["message"]
    assert "‘열두 개’(숫자가 아닙니다)" in message and "‘종류 변경’" in message, message
    props = client.get(path, headers=admin.headers).json()
    assert all(one["key"] != "memo" for one in props), "만들지 않았다"

    made = client.post(
        path, json={"key": "memo", "label": "메모", "data_type": "text"}, headers=admin.headers
    )
    assert made.status_code == 201, made.text
    assert made.json()["revived"] == 1
    assert any("저장값 1건이 다시 보입니다" in one for one in made.json()["warnings"])

    fresh = client.post(
        path,
        json={"key": "other", "label": "다른", "data_type": "text"},
        headers=admin.headers,
    )
    assert fresh.status_code == 201 and fresh.json()["revived"] == 0, fresh.text
    assert fresh.json()["warnings"] == []


def test_값_하나_칸에_남은_목록도_종류가_안_맞는다(client: TestClient, admin: Signed) -> None:
    """모양은 종류만이 아니다 — 여러 값으로 지운 칸을 값 하나로 다시 만들면 목록이 보인다."""
    label = f"부품 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(client, admin, kind, key="tags", label="태그", data_type="text", multi=True)
    _make_object(client, admin, kind, label="볼트", properties={"tags": ["a", "b"]})
    gone = client.delete(f"/api/ontology/types/{kind}/properties/tags", headers=admin.headers)
    assert gone.status_code == 204, gone.text

    refused = client.post(
        f"/api/ontology/types/{kind}/properties",
        json={"key": "tags", "label": "태그", "data_type": "text"},
        headers=admin.headers,
    )
    assert refused.status_code == 409, refused.text
    assert "값 하나만 담는 속성에 목록이 있습니다" in refused.text


def test_가져오기도_지운_키의_남은_값을_세고_안_맞으면_막는다(
    client: TestClient, admin: Signed
) -> None:
    kind, label = _orphaned(client, admin)

    def schema(data_type: str) -> dict[str, Any]:
        return {
            "types": [
                {
                    "slug": kind,
                    "label": label,
                    "properties": [{"key": "memo", "label": "메모", "data_type": data_type}],
                }
            ]
        }

    number = _import(client, admin, schema("number")).json()
    assert any("새 정의의 종류(숫자)에 맞지 않습니다" in one for one in number["errors"]), (
        number
    )
    text = _import(client, admin, schema("text")).json()
    assert text["errors"] == [], text
    assert any("저장값 1건이 다시 보입니다" in one for one in text["warnings"]), text


def test_지운_적_없는_키는_남은_값을_찾느라_객체를_읽지_않는다(
    client: TestClient, admin: Signed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """속성에 통째 색인이 없어 처음 쓰는 키를 찾으면 타입을 통째로 훑는다 — 그 키를 지운
    기록이 없으면 읽지 않는다."""
    from app.modules.ontology import revived

    label = f"부품 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_object(client, admin, kind, label="볼트")

    def scanned(*_args: Any, **_kw: Any) -> Any:
        raise AssertionError("남은 값을 찾느라 객체를 읽었다")

    monkeypatch.setattr(revived, "_values", scanned)
    made = client.post(
        f"/api/ontology/types/{kind}/properties",
        json={"key": "fresh", "label": "새 칸", "data_type": "text"},
        headers=admin.headers,
    )
    assert made.status_code == 201 and made.json()["warnings"] == [], made.text
    plan = _import(
        client,
        admin,
        {
            "types": [
                {
                    "slug": kind,
                    "label": label,
                    "properties": [{"key": "other", "label": "다른", "data_type": "number"}],
                }
            ]
        },
    )
    assert plan.status_code == 200 and plan.json()["errors"] == [], plan.text


def test_고를_값을_뺀_뒤_지운_속성도_같은_정의의_복원으로_되살아난다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    """제약만 안 맞는 값(뺀 고를 값 · 범위 밖)은 경고다 — 정의 가져오기가 고를 값을 뺄 때와
    같다. 종류가 안 맞을 때만 막는다."""
    label = f"부품 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(
        client,
        admin,
        kind,
        key="grade",
        label="등급",
        data_type="enum",
        enum_options=["A", "B"],
    )
    _make_object(client, admin, kind, label="볼트", properties={"grade": "B"})
    narrowed = _import(
        client,
        admin,
        {
            "types": [
                {
                    "slug": kind,
                    "label": label,
                    "properties": [
                        {
                            "key": "grade",
                            "label": "등급",
                            "data_type": "enum",
                            "enum_options": ["A"],
                        }
                    ],
                }
            ]
        },
        dry_run="false",
    )
    assert narrowed.status_code == 200 and narrowed.json()["applied"] is True, narrowed.text
    gone = client.delete(f"/api/ontology/types/{kind}/properties/grade", headers=admin.headers)
    assert gone.status_code == 204, gone.text
    snapshot = db.scalar(
        select(OntologySnapshot.id)
        .where(OntologySnapshot.reason == f"삭제 직전: 속성 {kind}.grade")
        .order_by(OntologySnapshot.taken_at.desc())
    )
    assert snapshot is not None
    path = f"/api/ontology/snapshots/{snapshot}/restore"
    plan = client.post(path, params={"dry_run": "true"}, headers=admin.headers).json()
    assert plan["errors"] == [], plan
    said = [one for one in plan["warnings"] if "저장값 1건이 다시 보입니다" in one]
    assert said and "제약" in said[0], plan["warnings"]
    done = client.post(path, headers=admin.headers)
    assert done.status_code == 200 and done.json()["applied"] is True, done.text
    props = client.get(f"/api/ontology/types/{kind}/properties", headers=admin.headers).json()
    assert any(one["key"] == "grade" for one in props)
