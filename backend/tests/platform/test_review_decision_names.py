"""검토함 결정 기록이 **보는 사람이 못 보는 객체의 이름**을 내지 않는다(SP ADR 0123 N3).

결정 기록(`GET /api/review/decisions` · MCP `review_history`)과 묶음 복원 미리 보기는 정한
사람의 눈으로 지은 물음 · 고른 값 이름 · 처리 결과의 말을 그대로 냈다. 결정은 그 항목의 부서에
적혀 그 부서 관리자가 보는데, 시스템 관리자가 정하면 다른 부서 객체의 이름이 그대로 박힌다.
가리는 때는 기록할 때가 아니라 볼 때다 — 그 뒤에 부서를 옮긴 객체도 따라간다.

    내 부서(workspace) — admin · manager 가 함께 있다
    다른 부서(other)    — 시스템 관리자(admin)만 그 안의 객체를 본다
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.modules.objects.models import ObjectAlias, ObjectInstance
from app.modules.review.models import ReviewDecision
from app.modules.workspaces.models import Workspace
from app.shared.text import compare_key
from tests.platform.conftest import Signed
from tests.platform.test_ontology import _make_object, _make_property, _make_type

HIDDEN = "(볼 수 없는 객체)"
UNSEEN = "볼 수 없는 객체"


def _other(db: Session) -> Workspace:
    row = Workspace(slug=f"o-{uuid.uuid4().hex[:8]}", name="다른 부서")
    db.add(row)
    db.commit()
    return row


def _mine(db: Session, admin: Signed) -> uuid.UUID:
    found = db.scalar(select(Workspace.id).where(Workspace.slug == admin.workspace))
    assert found is not None
    db.rollback()
    return found


def _decisions(client: TestClient, who: Signed, **params: Any) -> list[dict[str, Any]]:
    got = client.get(
        "/api/review/decisions", params={"limit": 200, **params}, headers=who.headers
    )
    assert got.status_code == 200, got.text
    return list(got.json()["items"])


def _one(client: TestClient, who: Signed, decision_id: uuid.UUID) -> dict[str, Any]:
    (found,) = [one for one in _decisions(client, who) if one["id"] == str(decision_id)]
    return found


def _record(db: Session, admin: Signed, workspace_id: uuid.UUID, **kw: Any) -> uuid.UUID:
    """시스템 관리자가 정한 결정 한 줄 — 그 부서 관리자가 결정 기록에서 본다."""
    row = ReviewDecision(
        **{
            "batch_id": uuid.uuid4(),
            "action": "choose",
            "status": "done",
            "workspace_id": workspace_id,
            "decided_at": datetime.now(UTC),
            **kw,
        }
    )
    db.add(row)
    db.commit()
    return row.id


def _move(db: Session, object_id: str, workspace: Workspace) -> None:
    db.execute(
        update(ObjectInstance)
        .where(ObjectInstance.id == uuid.UUID(object_id))
        .values(owner_workspace_id=workspace.id)
    )
    db.commit()


# --- 실제 흐름 -------------------------------------------------------------------


def test_지워진_것을_가리키는_칸의_결정은_못_보는_대상과_대신_넣은_것의_이름을_가린다(
    client: TestClient, admin: Signed, manager: Signed, db: Session
) -> None:
    """내 부서 부품이 다른 부서의 지워진 공급사를 가리킨다 — 시스템 관리자가 다른 부서의 새
    공급사로 바꾸면 결정은 내 부서에 적혀, 내 부서 관리자가 두 이름을 읽었다."""
    other = _other(db)
    vendor = _make_type(client, admin, label="공급사", key_policy="optional")
    part = _make_type(client, admin, label="부품", key_policy="optional")
    _make_property(
        client,
        admin,
        part,
        key="vendor",
        label="공급사",
        data_type="object_ref",
        ref_type_slug=vendor,
    )
    old = _make_object(
        client, admin, vendor, label="비밀 옛 공급사", workspace_slug=other.slug
    )
    _make_object(client, admin, part, label="볼트", properties={"vendor": old["id"]})
    db.execute(
        update(ObjectInstance)
        .where(ObjectInstance.id == uuid.UUID(old["id"]))
        .values(deleted_at=datetime.now(UTC))
    )
    db.commit()
    fresh = _make_object(
        client, admin, vendor, label="비밀 새 공급사", workspace_slug=other.slug
    )
    item_id = f"{part}:vendor:{old['id']}:{_mine(db, admin)}"
    decision = {
        "kind": "broken_ref",
        "item_id": item_id,
        "action": "choose",
        "value": fresh["id"],
    }
    plan = client.post(
        "/api/review/plan", json={"decisions": [decision]}, headers=admin.headers
    )
    assert plan.status_code == 200, plan.text
    done = client.post(
        "/api/review/apply",
        json={
            "decisions": plan.json()["decisions"],
            "fingerprint": plan.json()["fingerprint"],
            "mode": "selected",
            "threshold": None,
        },
        headers=admin.headers,
    )
    assert done.status_code == 200, done.text
    assert done.json()["counts"]["done"] == 1, done.text

    def mine(who: Signed) -> dict[str, Any]:
        (found,) = [
            one
            for one in _decisions(client, who, kind="broken_ref")
            if one["item_id"] == item_id
        ]
        return found

    told = mine(admin)
    assert "비밀 옛 공급사" in told["question"]
    assert told["choice_label"] == "비밀 새 공급사"
    seen = mine(manager)
    assert seen["question"] == (
        f"「공급사」 칸 1건이 지워진 「{HIDDEN}」 을(를) 가리킵니다 — 무엇으로 바꿀까요?"
    )
    assert seen["choice_label"] == HIDDEN
    # 묶음 복원의 미리 보기도 같은 물음 · 고른 값 이름이다.
    undo = client.post(
        f"/api/review/batches/{done.json()['batch_id']}/undo",
        json={"apply": False},
        headers=manager.headers,
    )
    assert undo.status_code == 200, undo.text
    (line,) = undo.json()["lines"]
    assert line["question"] == seen["question"]
    assert line["choice_label"] == HIDDEN


# --- 저장된 결정 기록 ------------------------------------------------------------


def test_병합_후보의_결정은_못_보는_쪽만_가리고_수는_남긴다(
    client: TestClient, admin: Signed, manager: Signed, db: Session
) -> None:
    other = _other(db)
    part = _make_type(client, admin, label="부품", key_policy="optional")
    winner = _make_object(client, admin, part, label="볼트")
    kept = _make_object(client, admin, part, label="볼트", workspace_slug=other.slug)
    refused = (
        f"1개만 병합 — 나머지는 막힘: 비밀 볼트을(를) 가리키는 것이 5,000건을 넘어 "
        f"합치기을(를) 작업으로 돌립니다 — POST /api/objects/{part}/{kept['id']}/merge/job."
    )
    decision = _record(
        db,
        admin,
        _mine(db, admin),
        kind="duplicate",
        item_id=f"dup:{uuid.uuid4().hex}",
        question="「볼트」 3개를 하나로 병합할까요?",
        recommended=winner["id"],
        choice=kept["id"],
        choice_label="비밀 볼트",
        message=refused,
    )

    told = _one(client, admin, decision)
    assert (told["choice_label"], told["message"]) == ("비밀 볼트", refused)
    seen = _one(client, manager, decision)
    assert seen["question"] == "「볼트」 3개를 하나로 병합할까요?"
    assert seen["choice_label"] == HIDDEN
    assert seen["message"].startswith(f"1개만 병합 — 나머지는 막힘: {HIDDEN}을(를) 가리키는")
    assert "비밀 볼트" not in str(seen)

    # 그 뒤에 추천한 것이 다른 부서로 옮겨 가도 — 볼 때 가린다. 수는 이름이 아니라 남긴다.
    _move(db, winner["id"], other)
    assert _one(client, manager, decision)["question"] == (
        f"「{HIDDEN}」 3개를 하나로 병합할까요?"
    )


def test_검수_대기_별칭의_결정은_못_보는_객체면_별칭과_이름을_뺀다(
    client: TestClient, admin: Signed, manager: Signed, db: Session
) -> None:
    other = _other(db)
    part = _make_type(client, admin, label="툴", key_policy="optional")
    secret = _make_object(client, admin, part, label="비밀 툴", workspace_slug=other.slug)
    hidden_owner = _record(
        db,
        admin,
        _mine(db, admin),
        kind="alias_review",
        item_id=str(uuid.uuid4()),
        question="「비밀툴」 이(가) 비밀 툴의 별칭이 맞나요?",
        choice="approve",
        choice_label="확인",
        undo={"op": "approve", "object_id": secret["id"], "value": "비밀툴"},
    )
    gone = _record(
        db,
        admin,
        _mine(db, admin),
        kind="alias_review",
        item_id=str(uuid.uuid4()),
        question="「사라진툴」 이(가) 사라진 툴의 별칭이 맞나요?",
        choice="approve",
        choice_label="확인",
        status="blocked",
        message="「사라진툴」: 부서 관리자만 할 수 있습니다.",
    )

    seen = _one(client, manager, hidden_owner)
    assert seen["question"] == (
        "검수 대기 별칭의 판단: 볼 수 없는 객체의 별칭이라 별칭과 이름을 표시하지 않습니다."
    )
    assert seen["choice_label"] == "확인"
    lost = _one(client, manager, gone)
    assert lost["question"] == (
        "검수 대기 별칭의 판단: 그 별칭을 지금 찾을 수 없어 별칭과 객체의 이름을 표시하지 "
        "않습니다."
    )
    assert lost["message"] == "부서 관리자만 할 수 있습니다."
    assert "비밀 툴" in _one(client, admin, hidden_owner)["question"]


def test_별칭_후보의_결정은_고른_객체와_말에_든_다른_객체의_이름을_가린다(
    client: TestClient, admin: Signed, manager: Signed, db: Session
) -> None:
    """별칭을 붙인 뒤의 경고와 거절의 말은 정한 사람의 눈으로 다른 객체의 이름을 박는다 —
    보는 사람이 지금 보는 객체의 이름만 남긴다."""
    other = _other(db)
    tool = _make_type(client, admin, label="툴", key_policy="optional")
    ours = _make_object(client, admin, tool, label="우리 툴")
    clash = _make_object(client, admin, tool, label="Ansys", workspace_slug=other.slug)
    holder = _make_object(client, admin, tool, label="비밀사", workspace_slug=other.slug)
    seen_holder = _make_object(client, admin, tool, label="보이는사")
    type_id = db.scalar(
        select(ObjectInstance.type_id).where(ObjectInstance.id == uuid.UUID(ours["id"]))
    )
    for owner, value in ((holder, "앤시스"), (seen_holder, "앤시스2")):
        db.add(
            ObjectAlias(
                object_id=uuid.UUID(owner["id"]),
                type_id=type_id,
                kind="alias",
                value=value,
                norm=compare_key(value),
            )
        )
    db.commit()
    mine = _mine(db, admin)
    warned = _record(
        db,
        admin,
        mine,
        kind="alias_candidate",
        item_id=str(uuid.uuid4()),
        question="「Ansys」 을(를) 무엇의 별칭으로 추가할까요?",
        choice=ours["id"],
        choice_label="우리 툴",
        message="같은 타입의 「Ansys」 의 이름(식별자)과 같습니다 — 그 표기로 찾으면 둘이 "
        "나옵니다(데이터 품질의 「별칭이 다른 객체의 이름과 같음」).",
        undo={"op": "attach", "object_id": ours["id"], "value": "Ansys"},
    )
    refused = _record(
        db,
        admin,
        mine,
        kind="alias_candidate",
        item_id=str(uuid.uuid4()),
        question="「앤시스」 을(를) 무엇의 별칭으로 추가할까요?",
        choice=ours["id"],
        choice_label="우리 툴",
        status="blocked",
        message="「앤시스」 은(는) 이미 비밀사의 별칭입니다 — 같은 별칭이 둘이면 어느 쪽인지 "
        "아무도 모릅니다. 그쪽 별칭을 먼저 정리하세요.",
    )
    kept = _record(
        db,
        admin,
        mine,
        kind="alias_candidate",
        item_id=str(uuid.uuid4()),
        question="「앤시스2」 을(를) 무엇의 별칭으로 추가할까요?",
        choice=ours["id"],
        choice_label="우리 툴",
        status="blocked",
        message="「앤시스2」 은(는) 이미 보이는사의 별칭입니다 — 같은 별칭이 둘이면 어느 "
        "쪽인지 아무도 모릅니다. 그쪽 별칭을 먼저 정리하세요.",
    )
    picked_hidden = _record(
        db,
        admin,
        mine,
        kind="alias_candidate",
        item_id=str(uuid.uuid4()),
        question="「앤시스3」 을(를) 무엇의 별칭으로 추가할까요?",
        choice=clash["id"],
        choice_label="Ansys",
    )

    assert _one(client, manager, warned)["message"].startswith(
        f"같은 타입의 「{UNSEEN}」 의 이름(식별자)과 같습니다"
    )
    assert _one(client, manager, refused)["message"].startswith(
        f"「앤시스」 은(는) 이미 {UNSEEN}의 별칭입니다"
    )
    assert _one(client, manager, kept)["message"].startswith(
        "「앤시스2」 은(는) 이미 보이는사의 별칭입니다"
    )
    hidden_pick = _one(client, manager, picked_hidden)
    # 물음은 찾은 사람이 친 말이라 남기고, 고른 객체의 이름만 가린다.
    assert hidden_pick["question"] == "「앤시스3」 을(를) 무엇의 별칭으로 추가할까요?"
    assert hidden_pick["choice_label"] == HIDDEN
    assert _one(client, admin, refused)["message"].startswith(
        "「앤시스」 은(는) 이미 비밀사의"
    )


def test_가리는_법을_말하지_않은_종류는_시스템_관리자가_아니면_이름_없이_낸다(
    client: TestClient, admin: Signed, manager: Signed, db: Session
) -> None:
    decision = _record(
        db,
        admin,
        _mine(db, admin),
        kind="waiting_relation",
        item_id="x",
        question="「비밀 객체」 와 이을 선을 기다립니다",
        choice="ignore",
        choice_label="무시",
        message="비밀 객체",
    )
    seen = _one(client, manager, decision)
    assert seen["question"].endswith(
        "의 판단: 볼 수 없는 객체의 이름이 들어 있을 수 있어 표시하지 않습니다."
    )
    assert (seen["choice_label"], seen["message"]) == ("", "")
    told = _one(client, admin, decision)
    assert told["question"] == "「비밀 객체」 와 이을 선을 기다립니다"
