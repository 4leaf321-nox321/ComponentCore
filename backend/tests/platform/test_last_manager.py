"""부서의 **마지막 관리자** — 빠지면 그 부서는 시스템 관리자를 찾아가야만 고칠 수 있다
(SP 539334d).

관리자에서 빠지는 길은 둘이다: 부서 화면의 「빼기」 · 역할 바꾸기. 둘이 같은 것을 묻는다 —
**남는 관리자 가운데 로그인할 수 있는 사람이 있나.** 예전에는 정지 · 삭제한 계정까지 세어서,
그런 계정 하나가 자리를 채우면 일하던 마지막 한 명이 말없이 빠졌다.

관리자 둘이 **같은 순간에** 서로를 내려도 한 명은 남는다 — 관리자 줄을 잠그고 센다.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.modules.accounts.models import User
from app.modules.workspaces import services
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.shared.errors import AppError
from tests.platform.conftest import Signed, _make_user

UNCOUNTED = "정지하거나 삭제한 계정은 세지 않습니다"


@pytest.fixture
def room(db: Session) -> Workspace:
    """관리자가 아직 없는 부서 — 시험마다 필요한 사람만 넣는다."""
    row = Workspace(slug=f"room-{uuid.uuid4().hex[:8]}", name="해석팀")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _manager(db: Session, room: Workspace) -> User:
    return _make_user(db, room, label="mgr", is_system_admin=False, role="manager")


def _shut_out(client: TestClient, admin: Signed, user: User, how: str) -> None:
    """정지하거나 삭제한다 — 로그인만 막히고 **소속 줄은 그대로 남는다.**"""
    path = f"/api/accounts/{user.id}"
    got = (
        client.post(f"{path}/suspend", headers=admin.headers)
        if how == "suspend"
        else client.delete(path, headers=admin.headers)
    )
    assert got.status_code == 200, got.text


def _leave(client: TestClient, admin: Signed, room: Workspace, user: User, way: str) -> Any:
    """관리자에서 빠지는 두 길."""
    member = f"/api/workspaces/{room.slug}/members/{user.id}"
    if way == "remove":
        return client.delete(member, headers=admin.headers)
    return client.patch(member, json={"role": "member"}, headers=admin.headers)


def _managers(db: Session, room: Workspace) -> set[uuid.UUID]:
    db.expire_all()
    return set(
        db.scalars(
            select(WorkspaceMember.user_id).where(
                WorkspaceMember.workspace_id == room.id, WorkspaceMember.role == "manager"
            )
        )
    )


@pytest.mark.parametrize("way", ["remove", "demote"])
@pytest.mark.parametrize("how", ["suspend", "delete"])
def test_못_들어오는_계정은_남는_관리자로_세지_않는다(
    client: TestClient, admin: Signed, db: Session, room: Workspace, how: str, way: str
) -> None:
    working, gone = _manager(db, room), _manager(db, room)
    _shut_out(client, admin, gone, how)

    refused = _leave(client, admin, room, working, way)
    assert refused.status_code == 409, refused.text
    # 멤버 목록에는 관리자가 둘로 보인다 — 왜 마지막인지 말이 답해야 한다.
    message = refused.json()["error"]["message"]
    assert "마지막 관리자" in message and UNCOUNTED in message
    assert working.id in _managers(db, room)

    # 일할 사람을 지정하면 그때는 빠진다.
    _manager(db, room)
    assert _leave(client, admin, room, working, way).is_success
    assert working.id not in _managers(db, room)


@pytest.mark.parametrize("way", ["remove", "demote"])
@pytest.mark.parametrize("how", ["suspend", "delete"])
def test_못_들어오는_관리자를_치우는_일은_막지_않는다(
    client: TestClient, admin: Signed, db: Session, room: Workspace, how: str, way: str
) -> None:
    """남는 사람만 세면, 삭제한 계정을 목록에서 치우려는데 「마지막 관리자」 라며 막힌다."""
    working, gone = _manager(db, room), _manager(db, room)
    _shut_out(client, admin, gone, how)
    assert _leave(client, admin, room, gone, way).is_success
    assert _managers(db, room) == {working.id}


def test_둘_다_못_들어오면_그중_하나는_치울_수_있다(
    client: TestClient, admin: Signed, db: Session, room: Workspace
) -> None:
    """빠져도 달라지는 것이 없다 — 잠시 정지한 관리자가 남아 있다."""
    resting, gone = _manager(db, room), _manager(db, room)
    _shut_out(client, admin, resting, "suspend")
    _shut_out(client, admin, gone, "delete")
    assert _leave(client, admin, room, gone, "remove").is_success
    assert _managers(db, room) == {resting.id}


def test_관리자가_정지한_계정_하나뿐이면_다음_사람부터_지정하게_한다(
    client: TestClient, admin: Signed, db: Session, room: Workspace
) -> None:
    only = _manager(db, room)
    _shut_out(client, admin, only, "suspend")
    refused = _leave(client, admin, room, only, "remove")
    assert refused.status_code == 409, refused.text
    # 세지 않은 다른 관리자가 없다 — 그 말을 붙이면 없는 사람을 찾게 된다.
    message = refused.json()["error"]["message"]
    assert "마지막 관리자" in message and UNCOUNTED not in message
    assert message.endswith("지정한 뒤에 빼십시오.")

    _manager(db, room)
    assert _leave(client, admin, room, only, "remove").is_success


def test_일할_관리자가_둘이면_한_명은_빠질_수_있다(
    client: TestClient, admin: Signed, db: Session, room: Workspace
) -> None:
    first, second = _manager(db, room), _manager(db, room)
    assert _leave(client, admin, room, first, "remove").is_success
    refused = _leave(client, admin, room, second, "demote")
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["message"].endswith("지정한 뒤에 바꾸십시오.")
    assert _managers(db, room) == {second.id}


def _waiting_on_lock(db: Session, worker: threading.Thread, seconds: float = 15.0) -> bool:
    """둘째가 **잠금을 기다리거나 끝날 때까지** — 기다렸으면 참."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not worker.is_alive():
            return False
        waiting = db.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                "AND pid <> pg_backend_pid()"
            )
        )
        db.rollback()
        if waiting:
            return True
        time.sleep(0.05)
    raise AssertionError("둘째가 잠금에도 안 닿고 끝나지도 않았다")


def test_관리자_둘이_같은_순간에_서로를_내려도_한_명은_남는다(
    db: Session, room: Workspace
) -> None:
    """첫째를 **세고 내린 뒤 · 커밋하기 전**에 세워 두고 둘째를 보낸다. 잠그면 둘째는 첫째의
    커밋을 기다렸다가 다시 세어 409, 안 잠그면 둘째도 「한 명 더 있다」 를 보고 빠진다.
    시각에 기대지 않는다 — 기다리는 것을 DB 에서 본다."""
    first, second = _manager(db, room), _manager(db, room)
    db.rollback()
    outcome: dict[str, Any] = {}

    def demote_second() -> None:
        work = SessionLocal()
        try:
            work.execute(text("SET LOCAL lock_timeout = '20s'"))
            space = work.get(Workspace, room.id)
            assert space is not None
            services.set_role(work, workspace=space, user_id=second.id, role="member")
            outcome["result"] = "done"
        except AppError as error:
            outcome["result"] = error.code
        finally:
            work.rollback()
            work.close()

    holder = SessionLocal()
    try:
        services.guard_last_manager(
            holder, workspace_id=room.id, user_id=first.id, what="바꾸"
        )
        mine = holder.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == room.id, WorkspaceMember.user_id == first.id
            )
        )
        assert mine is not None
        mine.role = "member"
        holder.flush()

        worker = threading.Thread(target=demote_second)
        worker.start()
        waited = _waiting_on_lock(db, worker)
        holder.commit()
        worker.join(30)
    finally:
        holder.rollback()
        holder.close()

    assert waited, "둘째가 첫째를 기다리지 않았다 — 관리자 줄을 잠그지 않고 셌다"
    assert str(outcome.get("result", "")).endswith("WORKSPACES-0012"), outcome
    assert _managers(db, room) == {second.id}
