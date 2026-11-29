"""첨부 저장소의 **고아 파일 정리** — 아무 첨부도 안 가리키는 파일을 지운다(ADR 0012).

첨부를 지우면 행만 지우고 파일은 남긴다(같은 내용을 다른 첨부가 가리킬 수 있다). 그 사이 뗀
첨부 · 거절된 업로드의 파일이 쌓이기만 했다. 정리는 **살아 있는 첨부가 하나도 안 가리키고
하루가 지난** 내용 주소 파일과, 끊긴 업로드의 임시 파일만 지운다 — 그 밖의 것(데이터 소스의
파일 폴더를 이 아래 두는 설치가 있다)은 손대지 않는다.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.files import gc
from app.shared import blobstore
from tests.platform.conftest import Signed, finish_job
from tests.platform.test_attachment_images import _attach, _png, _world

DAY_AGO = time.time() - 2 * 24 * 3600


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """**제 저장소에서만** — 개발 저장소의 파일을 지우지 않게."""
    monkeypatch.setattr(get_settings(), "filestore_dir", tmp_path / "filestore")
    # 저장소의 뿌리는 `filestore/blobs/` 다(CompCore — `shared/blobstore.root`).
    root = blobstore.root()
    root.mkdir(parents=True)
    return root


def _content_file(root: Path, body: bytes, *, old: bool = True) -> Path:
    digest = hashlib.sha256(body).hexdigest()
    path = root / digest[:2] / digest[2:4] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    if old:
        os.utime(path, (DAY_AGO, DAY_AGO))
    return path


def _age_all(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (DAY_AGO, DAY_AGO))


def test_고아만_지우고_쓰이는_것_새것_다른_것은_남긴다(
    client: TestClient, admin: Signed, store: Path
) -> None:
    w = _world(client, admin)
    kept = _attach(client, admin, w["id"], content=_png(320, 200))
    assert kept.status_code == 201, kept.text
    gone = _attach(client, admin, w["id"], content=_png(330, 200))
    assert gone.status_code == 201, gone.text
    removed = client.delete(f"/api/attachments/{gone.json()['id']}", headers=admin.headers)
    assert removed.status_code == 204, removed.text
    _age_all(store)
    stray = _content_file(store, b"rejected upload")  # 거절된 업로드 — 행이 없다
    fresh = _content_file(store, b"just uploaded", old=False)  # 행이 아직 안 생겼을 수 있다
    other = store / "incoming" / "suppliers.csv"  # 데이터 소스의 파일 폴더
    other.parent.mkdir()
    other.write_text("VendorNo,Name\n")
    os.utime(other, (DAY_AGO, DAY_AGO))
    temp = store / "_incoming" / "tmpabc123"
    temp.parent.mkdir(exist_ok=True)
    temp.write_bytes(b"half")
    os.utime(temp, (DAY_AGO, DAY_AGO))

    planned = client.post(
        "/api/tasks", data={"kind": "filestore_gc", "params": "{}"}, headers=admin.headers
    )
    assert planned.status_code == 202, planned.text
    plan = finish_job(client, admin, planned.json())
    assert plan["status"] == "done", plan
    result = plan["result"]
    # 뗀 첨부의 원본 · 미리보기와 거절된 업로드 — 셋. 아직 아무것도 안 지웠다.
    assert result["orphans"] == 3 and result["temp"] == 1 and result["recent"] == 1, result
    assert result["ok"] is True and stray.exists()

    applied = client.post(f"/api/tasks/{plan['id']}/apply", headers=admin.headers)
    assert applied.status_code == 202, applied.text
    done = finish_job(client, admin, applied.json())
    assert done["status"] == "done", done
    assert done["result"]["removed"] == 3 and done["result"]["temp"] == 1, done["result"]

    assert not stray.exists() and not temp.exists()
    assert fresh.exists() and other.exists()
    # 쓰이는 첨부는 그대로 내려받힌다.
    got = client.get(f"/api/attachments/{kept.json()['id']}/content", headers=admin.headers)
    assert got.status_code == 200


def test_훑은_뒤_같은_내용이_다시_올라오면_지우지_않는다(
    client: TestClient, admin: Signed, store: Path, db: Session
) -> None:
    """같은 내용은 한 파일이다 — 고아로 골라 둔 파일을 새 첨부가 가리키게 되면 남긴다."""
    w = _world(client, admin)
    body = _png(300, 300)
    first = _attach(client, admin, w["id"], content=body)
    client.delete(f"/api/attachments/{first.json()['id']}", headers=admin.headers)
    _age_all(store)
    found = gc.scan(db)
    assert len(found.orphans) == 2  # 원본 · 미리보기

    again = _attach(client, admin, w["id"], content=body)
    assert again.status_code == 201, again.text
    done = gc.clean(db, found)
    assert done.files == 0 and done.kept == 2
    got = client.get(f"/api/attachments/{again.json()['id']}/content", headers=admin.headers)
    assert got.status_code == 200


def test_시스템_관리자만_정리한다(client: TestClient, member: Signed, store: Path) -> None:
    planned = client.post(
        "/api/tasks", data={"kind": "filestore_gc", "params": "{}"}, headers=member.headers
    )
    # 넣는 순간에 거절한다 — 몇 분 뒤 「실패」 로 알게 하지 않는다.
    assert planned.status_code == 403, planned.text
    assert "시스템 관리자" in planned.json()["error"]["message"]


# --- 다른 DB 의 저장소일 때 — 자동 정리는 멈추고 알린다(SP ADR 0098 §4 · 0101 §3 · 0102 §1)


def _stored(root: Path, n: int, *, days: float) -> str:
    """내용 주소 모양의 파일 하나 — `days` 일 전에 쓴 것처럼. 상대 경로를 돌려준다."""
    digest = f"{n:064x}"
    relative = f"{digest[:2]}/{digest[2:4]}/{digest}"
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    when = time.time() - days * 86_400
    os.utime(path, (when, when))
    return relative


def _halt_notices(db: Session, email: str) -> list[Any]:
    from sqlalchemy import select

    from app.modules.accounts.models import User
    from app.modules.notifications import services as notifications
    from app.modules.notifications.models import Notification

    db.expire_all()
    user_id = db.scalar(select(User.id).where(User.email == email))
    return list(
        db.scalars(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.kind == notifications.FILES_CLEANUP_HALTED,
            )
        )
    )


def test_저장소_대부분이_고아면_자동_정리는_지우지_않고_관리자에게_알린다(
    store: Path, db: Session, admin: Signed
) -> None:
    """다른 DB 에 붙은 워커가 같은 저장소를 보면 그 DB 가 모르는 파일이 모두 고아로 보여 다
    지워졌다(SP 개발 환경의 첨부 원본 16개). 하루 지난 고아 16개에 오늘 올린 파일 하나를
    더해도 「전부 고아」 를 비켜 가지 않는다 — 오늘 올린 고아도 「모르는 것」 이다. 멈추면
    알리고, 같은 날은 또 알리지 않는다."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete

    from app import worker
    from app.modules.notifications import services as notifications
    from app.modules.notifications.models import Notification

    for n in range(16):
        _stored(store, n, days=2)
    _stored(store, 99, days=0)  # 오늘 올렸다 — 어차피 지우지 않는다
    (store / gc.INCOMING).mkdir()
    temp = store / gc.INCOMING / "tmpleft"
    temp.write_bytes(b"x")
    os.utime(temp, (0, 0))
    db.execute(
        delete(Notification).where(Notification.kind == notifications.FILES_CLEANUP_HALTED)
    )
    db.commit()

    found = gc.scan(db)
    assert (len(found.orphans), found.recent, found.scanned) == (16, 1, 17), found
    assert "저장소의 파일 17개 가운데 17개" in gc.looks_foreign(found)
    worker._clean_orphans()
    assert len(list(store.glob("*/*/*"))) == 17, "자동 정리는 지우지 않았다"
    assert temp.exists(), "저장소가 남의 것일 수 있어 임시 파일도 그대로"
    sent = _halt_notices(db, admin.email)
    assert len(sent) == 1, sent
    assert sent[0].title == "첨부 저장소의 자동 정리를 멈췄습니다"
    assert "임시 파일(_incoming) 1개의 정리도 함께 미룹니다" in (sent[0].body or "")
    assert "데이터 작업 「고아 첨부 파일 정리」" in (sent[0].body or "")
    assert sent[0].link == "/admin/server"

    worker._clean_orphans()
    assert len(_halt_notices(db, admin.email)) == 1, "같은 날 또 알리지 않는다"
    later = datetime.now(UTC) + gc.HALT_NOTICE_EVERY + timedelta(hours=1)
    assert gc.halt(db, found, "까닭", now=later) is True, "하루가 지나면 다시 알린다"


def test_보통의_고아는_지우고_작은_저장소가_거의_다_고아면_멈춘다(
    store: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import worker

    held = {_stored(store, 1000, days=5)}
    monkeypatch.setattr(gc, "_referenced", lambda _db: held)
    for n in range(16):
        _stored(store, n, days=2)
    found = gc.scan(db)
    assert (len(found.orphans), found.scanned) == (16, 17), found
    assert gc.looks_foreign(found), "17개 가운데 16개가 고아 — 멈춘다"
    worker._clean_orphans()
    assert len(list(store.glob("*/*/*"))) == 17

    # 보통의 저장소 — 가리키는 파일 사이의 고아는 지운다.
    held |= {_stored(store, 2000 + n, days=5) for n in range(40)}
    found = gc.scan(db)
    assert (len(found.orphans), found.scanned) == (16, 57), found
    assert gc.looks_foreign(found) == ""
    worker._clean_orphans()
    left = {path.relative_to(store).as_posix() for path in store.glob("*/*/*")}
    assert left == held, "고아만 지우고 가리키는 것은 남긴다"

    # 고아 둘까지는 비율을 보지 않는다 — 첨부 몇 개짜리 저장소에서 한두 개를 뗀 것.
    assert gc.looks_foreign(gc.Found(orphans=[("a", 1), ("b", 1)], scanned=3)) == ""
    assert gc.looks_foreign(gc.Found(orphans=[("a", 1), ("b", 1), ("c", 1)], scanned=5))
    assert gc.looks_foreign(gc.Found(orphans=[("a", 1)], scanned=1)), "전부면 하나라도"
    # 사진 일괄 「교체」 다음 날 — 옛 100장이 고아, 오늘 올린 새 100장은 가리킨다: 정상.
    old = [(str(n), 1) for n in range(100)]
    assert gc.looks_foreign(gc.Found(orphans=old, scanned=200)) == ""


def test_정리_계획은_남의_저장소_같으면_요약에_경고를_싣는다(
    store: Path, client: TestClient, admin: Signed
) -> None:
    for n in range(5):
        _stored(store, n, days=2)
    made = client.post(
        "/api/tasks", data={"kind": "filestore_gc", "params": "{}"}, headers=admin.headers
    )
    assert made.status_code == 202, made.text
    job = finish_job(client, admin, made.json())
    assert job["status"] == "done", job
    result = job["result"]
    assert result["applied"] is False and result["orphans"] == 5
    assert result["warnings"] and "다른 DB 의 저장소" in result["warnings"][0]
    assert " — 경고: 저장소의 파일 5개 가운데 5개" in result["summary"]
