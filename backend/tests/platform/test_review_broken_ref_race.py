"""검토함의 「지워진 것을 가리키는 칸」 바꾸기 · 복원이 그 사이 저장된 칸을 되돌리지 않는다
(SP ADR 0123 G7).

적용은 줄의 속성에 그 칸만 바꿔 **통째로** 쓴다. 잠그지 않고 읽던 때는 읽기와 쓰기 사이에
저장된 다른 칸(단가)을 먼저 읽은 값으로 되돌렸다 — 묶음 기록에는 공급사 칸만 남아 아무도
몰랐다. 시험은 다른 세션이 그 줄을 고치고 아직 커밋하지 않은 때 요청을 보내고, 요청이 잠금을
기다리는 것을 본 뒤 커밋한다(`test_object_concurrency` 의 길 — 시각에 기대지 않는다).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.modules.objects.models import ObjectInstance
from app.modules.workspaces.models import Workspace
from tests.platform.conftest import Signed
from tests.platform.test_object_concurrency import _while_other_writes
from tests.platform.test_ontology import _make_object, _make_property, _make_type


def _plan(client: TestClient, who: Signed, **body: Any) -> dict[str, Any]:
    got = client.post("/api/review/plan", json=body, headers=who.headers)
    assert got.status_code == 200, got.text
    return dict(got.json())


def _apply(client: TestClient, who: Signed, plan: dict[str, Any]) -> httpx.Response:
    got: httpx.Response = client.post(
        "/api/review/apply",
        json={
            "decisions": plan["decisions"],
            "fingerprint": plan["fingerprint"],
            "mode": "selected",
            "threshold": None,
        },
        headers=who.headers,
    )
    return got


def _delete_quietly(db: Session, object_id: str) -> None:
    """가리키는 것이 있는 객체를 지운다 — 화면 · API 는 막으므로(지우기 전 확인) 옛
    데이터처럼 표에서 바로. 「지워진 것을 가리키는 칸」 은 그렇게 생긴다(적재 · 동기화가 옛 id
    를 들고 온다)."""
    db.execute(
        update(ObjectInstance)
        .where(ObjectInstance.id == uuid.UUID(object_id))
        .values(deleted_at=datetime.now(UTC))
    )
    db.commit()


def _cost_world(client: TestClient, admin: Signed, db: Session) -> dict[str, Any]:
    """공급사 · 제조사 칸이 지워진 「OldCo」 를 가리키는 부품 둘(단가 1200)과 대신할
    「NewCo」."""
    vendor = _make_type(client, admin, "vendor", label="공급사", key_policy="optional")
    part = _make_type(client, admin, "part", label="부품", key_policy="optional")
    for key, label in (("vendor", "공급사"), ("maker", "제조사")):
        _make_property(
            client,
            admin,
            part,
            key=key,
            label=label,
            data_type="object_ref",
            ref_type_slug=vendor,
        )
    _make_property(client, admin, part, key="cost", label="단가", data_type="number")
    old = _make_object(client, admin, vendor, label="OldCo")["id"]
    parts = [
        _make_object(
            client,
            admin,
            part,
            label=f"볼트 {n}",
            properties={"vendor": old, "maker": old, "cost": 1200},
        )["id"]
        for n in range(2)
    ]
    _delete_quietly(db, old)
    fresh = _make_object(client, admin, vendor, label="NewCo")["id"]
    workspace = db.scalar(select(Workspace.id).where(Workspace.slug == admin.workspace))
    db.rollback()
    return {
        "vendor": vendor,
        "old": old,
        "fresh": fresh,
        "parts": parts,
        "item": lambda key: f"{part}:{key}:{old}:{workspace}",
    }


def _choose(world: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
    return [
        {
            "kind": "broken_ref",
            "item_id": world["item"](key),
            "action": "choose",
            "value": world["fresh"],
        }
        for key in keys
    ]


def _props(db: Session, object_id: str) -> dict[str, Any]:
    db.expire_all()
    row = db.get(ObjectInstance, uuid.UUID(object_id))
    assert row is not None
    found = dict(row.properties)
    db.rollback()
    return found


def test_지워진_것을_가리키는_칸을_바꾸는_사이_저장한_다른_칸을_되돌리지_않는다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    world = _cost_world(client, admin, db)
    first, second = world["parts"]
    old, fresh = world["old"], world["fresh"]
    plan = _plan(client, admin, decisions=_choose(world, "vendor"))
    assert plan["outcomes"][0]["status"] == "apply", plan

    answer = _while_other_writes(
        db, first, {"cost": 1300}, lambda: _apply(client, admin, plan)
    )
    assert answer.status_code == 200, answer.text
    assert [(one["status"], one["rows"]) for one in answer.json()["outcomes"]] == [("done", 2)]
    # 잠그지 않던 때는 단가가 1200 으로 돌아갔다(먼저 읽은 속성에 공급사만 바꿔 덮었다).
    assert _props(db, first) == {"vendor": fresh, "maker": old, "cost": 1300}
    assert _props(db, second) == {"vendor": fresh, "maker": old, "cost": 1200}


def test_대신할_것이_그_묶음의_줄이어도_잠근_뒤의_값에_바꾼다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    """대신할 것(`_ref_target`)은 줄을 잠그기 전에 읽혀 세션에 남는다. 그것이 이 묶음의 줄이면
    (자기 타입을 가리키는 「대체품」 칸) 잠근 뒤의 값으로 다시 채워야 한다 — 안 채우면 잠그는
    사이 저장된 단가를 잠그기 전의 값으로 되돌린다."""
    part = _make_type(client, admin, "part", label="부품", key_policy="optional")
    _make_property(
        client,
        admin,
        part,
        key="alt",
        label="대체품",
        data_type="object_ref",
        ref_type_slug=part,
    )
    _make_property(client, admin, part, key="cost", label="단가", data_type="number")
    old = _make_object(client, admin, part, label="단종 볼트")["id"]
    first, second = (
        _make_object(
            client, admin, part, label=f"볼트 {n}", properties={"alt": old, "cost": 1200}
        )["id"]
        for n in range(2)
    )
    _delete_quietly(db, old)
    workspace = db.scalar(select(Workspace.id).where(Workspace.slug == admin.workspace))
    db.rollback()
    plan = _plan(
        client,
        admin,
        decisions=[
            {
                "kind": "broken_ref",
                "item_id": f"{part}:alt:{old}:{workspace}",
                "action": "choose",
                "value": second,
            }
        ],
    )
    assert plan["outcomes"][0]["status"] == "apply", plan

    answer = _while_other_writes(
        db, second, {"cost": 1300}, lambda: _apply(client, admin, plan)
    )
    assert answer.status_code == 200, answer.text
    assert [(one["status"], one["rows"]) for one in answer.json()["outcomes"]] == [("done", 2)]
    assert _props(db, second) == {"alt": second, "cost": 1300}
    assert _props(db, first) == {"alt": second, "cost": 1200}


def test_검토함_복원도_그_사이_다시_바뀐_줄을_그때_값으로_덮지_않는다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    """복원은 그 칸만 쓰지만(`rewrite`), 「그 뒤에 다시 바뀐 줄은 덮어쓰지 않는다」 를 잠그지
    않고 읽은 값으로 봤다 — 그 사이 그 칸을 다시 저장하면 지워진 것을 가리키던 그때 값으로
    덮었다."""
    world = _cost_world(client, admin, db)
    first, second = world["parts"]
    old = world["old"]
    plan = _plan(client, admin, decisions=_choose(world, "vendor"))
    done = _apply(client, admin, plan).json()
    assert done["outcomes"][0]["status"] == "done", done
    third = _make_object(client, admin, world["vendor"], label="ThirdCo")["id"]

    answer = _while_other_writes(
        db,
        first,
        {"vendor": third},
        lambda: client.post(
            f"/api/review/batches/{done['batch_id']}/undo",
            json={"apply": True},
            headers=admin.headers,
        ),
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["counts"] == {"done": 1}, body
    assert body["lines"][0]["message"] == "1건을 그때 값으로 · 빼는 줄: 그 뒤에 다시 바뀜 1건"
    # 잠그지 않던 때는 다시 저장한 ThirdCo 를 지워진 OldCo 로 덮었다.
    assert _props(db, first)["vendor"] == third
    assert _props(db, second)["vendor"] == old
