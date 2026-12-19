"""자동 파이프라인 ④ — 저절로 내보내기와 `auto_status`(ADR 0016 의 6 · 7 · 10).

시험은 작업을 그 자리에서 돌린다(`JOBS_INLINE`) — 제출이 돌아오면 생성은 끝나 있고, 내보내기는
워커의 살림살이가 부르는 `export_waiting` 을 직접 불러 본다.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.modules.autopipe import services as autopipe
from app.modules.autopipe.models import AutoRun
from app.modules.doe import services as doe_services
from app.modules.doe.models import DoePoint, DoeStudy
from app.modules.jobs.models import Job
from tests.api.conftest import Signed
from tests.api.test_autopipe_check import (  # noqa: F401 — 픽스처를 이 모듈에서 쓴다
    _profile,
    _task,
    _work,
    service_token,
    share,
)

#: 계약 §0.3 — 시각은 ISO 8601 UTC.
UTC_STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"


@pytest.fixture(autouse=True)
def no_leftover_runs(db: Session) -> None:
    """앞 시험이 남긴 「내보내기 대기」 는 끝난 것으로 둔다 — 한 파일 안의 시험은 표를 함께
    쓴다. 그러지 않으면 바퀴(`export_waiting`)가 남의 실행까지 센다."""
    db.execute(
        update(AutoRun)
        .where(AutoRun.export_state == "waiting")
        .values(export_state="cancelled")
    )
    db.commit()


def _key() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def _submitted(
    client: TestClient, db: Session, admin: Signed, member: Signed, headers: dict[str, str]
) -> tuple[str, str]:
    """제출까지 — (run_ref, 과제 key)."""
    slug = _profile(client, admin)
    project, task = _task(db)
    _work(client, db, member, task)
    made = client.post(
        "/api/auto/submit",
        headers=headers,
        json={
            "subject": {"project": project, "revision": "dv1"},
            "profile": slug,
            "idem_key": _key(),
        },
    )
    assert made.status_code == 200, made.text
    return made.json()["run_ref"], project


def _status(client: TestClient, headers: dict[str, str], run_ref: str) -> Any:
    got = client.get(f"/api/auto/runs/{run_ref}/status", headers=headers)
    assert got.status_code == 200, got.text
    return got.json()


def _run(db: Session, run_ref: str) -> AutoRun:
    db.expire_all()
    run = db.scalar(select(AutoRun).where(AutoRun.study_id == uuid.UUID(run_ref)))
    assert run is not None
    return run


def test_생성이_끝나면_저절로_내보내고_study_json_에_출처를_싣는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, project = _submitted(client, db, admin, member, service_token)
    # 다 만들었지만 아직 공유 폴더에 없다 — 엔진에게는 `running` 이다.
    before = _status(client, service_token, run_ref)
    assert before["state"] == "running" and before["progress"] == 1.0

    assert autopipe.export_waiting(db) == {"exported": 1}
    run = _run(db, run_ref)
    assert run.export_state == "exported" and run.exported_at is not None
    assert run.export_tries == 1 and run.export_error == ""

    after = _status(client, service_token, run_ref)
    assert after["state"] == "done" and after["detail"] is None
    assert re.fullmatch(UTC_STAMP, after["updated_at"])

    study = db.get(DoeStudy, uuid.UUID(run_ref))
    assert study is not None and study.export_dir
    folder = Path(study.export_dir)
    assert folder.parent == share
    written = json.loads((folder / "study.json").read_text(encoding="utf-8"))
    assert written["work_id"] == str(study.work_id)
    assert re.fullmatch(UTC_STAMP, written["created_at"])
    assert written["auto"]["subject"]["project"] == project
    assert written["auto"]["profile_version"] == 1

    # 다음 바퀴는 할 일이 없다.
    assert autopipe.export_waiting(db) == {}


def test_사람이_만든_스터디의_study_json_에는_auto_가_없다(
    client: TestClient,
    member: Signed,
    share: Path,  # noqa: F811
) -> None:
    made = client.post(
        "/api/doe",
        json={
            "name": "사람 것",
            "recipe": {
                "params": {"두께": 6.0},
                "nodes": [
                    {"id": "b", "op": "box", "length": 20, "width": 20, "height": "=두께"}
                ],
            },
            "factors": [],
        },
        headers=member.headers,
    )
    assert made.status_code == 201, made.text
    sent = client.post(f"/api/doe/{made.json()['id']}/export", headers=member.headers)
    assert sent.status_code == 200, sent.text
    folder = Path(sent.json()["export_dir"]) if "export_dir" in sent.json() else None
    found = folder or next(one for one in share.iterdir() if one.is_dir())
    written = json.loads((found / "study.json").read_text(encoding="utf-8"))
    assert "auto" not in written and written["work_id"] is None and written["created_at"]


def test_표지가_빠지면_다시_시도하고_30분이_지나면_failed(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, _project = _submitted(client, db, admin, member, service_token)
    (share / ".compcore-share").unlink()

    assert autopipe.export_waiting(db) == {"waiting": 1}
    run = _run(db, run_ref)
    assert run.export_state == "waiting" and ".compcore-share" in run.export_error
    assert run.export_started_at is not None
    seen = _status(client, service_token, run_ref)
    assert seen["state"] == "running" and "다시 시도" in seen["detail"]
    # 마운트가 빠진 것으로 본다 — 폴더를 만들어 쓰지 않는다.
    assert list(share.iterdir()) == []

    later = run.export_started_at + timedelta(minutes=31)
    assert autopipe.export_waiting(db, now=later) == {"failed": 1}
    run = _run(db, run_ref)
    assert run.export_state == "failed" and run.export_tries == 2
    seen = _status(client, service_token, run_ref)
    assert seen["state"] == "failed" and "30분" in seen["detail"]


def test_다른_곳이_내보내는_중이면_기다리고_사람의_보내기는_409_정리는_건너뛴다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, _project = _submitted(client, db, admin, member, service_token)
    study_id = uuid.UUID(run_ref)
    other = SessionLocal()
    try:
        assert doe_services.export_lock(other, study_id) is True
        assert autopipe.export_waiting(db) == {"waiting": 1}
        assert "내보내는 중" in _run(db, run_ref).export_error
    finally:
        other.rollback()  # 트랜잭션 잠금 — 되돌리면 풀린다
        other.close()
    assert autopipe.export_waiting(db) == {"exported": 1}

    # 내보낸 뒤 다 읽었다고 알린 것 — 정리 대상이지만, 잠겨 있으면 건드리지 않는다.
    db.execute(
        update(DoeStudy).where(DoeStudy.id == study_id).values(released_at=datetime.now(UTC))
    )
    db.commit()
    other = SessionLocal()
    try:
        assert doe_services.export_lock(other, study_id) is True
        swept = doe_services.cleanup_exports(db)
        assert run_ref not in {one["id"] for one in swept["removed"]}
        db.expire_all()
        study = db.get(DoeStudy, study_id)
        assert study is not None and study.export_dir and Path(study.export_dir).exists()
    finally:
        other.rollback()
        other.close()


def test_사람의_보내기도_잠겨_있으면_409(
    client: TestClient,
    db: Session,
    member: Signed,
    share: Path,  # noqa: F811
) -> None:
    made = client.post(
        "/api/doe",
        json={
            "name": "잠긴 것",
            "recipe": {
                "params": {"두께": 6.0},
                "nodes": [
                    {"id": "b", "op": "box", "length": 20, "width": 20, "height": "=두께"}
                ],
            },
            "factors": [],
        },
        headers=member.headers,
    )
    assert made.status_code == 201, made.text
    other = SessionLocal()
    try:
        assert doe_services.export_lock(other, uuid.UUID(made.json()["id"])) is True
        busy = client.post(f"/api/doe/{made.json()['id']}/export", headers=member.headers)
        assert busy.status_code == 409, busy.text
        assert busy.json()["error"]["code"] == "CCR-DOE-0031"
    finally:
        other.rollback()
        other.close()


def test_생성_실패_취소_모든_점_실패는_내보내지_않고_끝을_적는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    cases = []
    for _ in range(3):
        run_ref, _project = _submitted(client, db, admin, member, service_token)
        cases.append(run_ref)
    failed, cancelled, empty = (uuid.UUID(one) for one in cases)

    def job_of(study_id: uuid.UUID) -> uuid.UUID:
        study = db.get(DoeStudy, study_id)
        assert study is not None and study.job_id is not None
        return study.job_id

    db.execute(
        update(Job).where(Job.id == job_of(failed)).values(status="failed", error="깨졌다")
    )
    db.execute(
        update(Job)
        .where(Job.id == job_of(cancelled))
        .values(status="cancelled", error="사람이 멈췄다")
    )
    db.execute(update(DoePoint).where(DoePoint.study_id == empty).values(status="failed"))
    db.commit()

    assert autopipe.export_waiting(db) == {"failed": 2, "cancelled": 1}
    states = {one: _status(client, service_token, one) for one in cases}
    assert states[cases[0]]["state"] == "failed" and "깨졌다" in states[cases[0]]["detail"]
    assert states[cases[1]]["state"] == "cancelled"
    assert "사람이 멈췄다" in states[cases[1]]["detail"]
    assert states[cases[2]]["state"] == "failed"
    assert "모든 설계점" in states[cases[2]]["detail"]
    assert list(share.iterdir()) == [share / ".compcore-share"]


def test_모르는_run_ref_나_사람이_만든_스터디는_not_found(
    client: TestClient,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    made = client.post(
        "/api/doe",
        json={
            "name": "사람 것",
            "recipe": {
                "params": {"두께": 6.0},
                "nodes": [
                    {"id": "b", "op": "box", "length": 20, "width": 20, "height": "=두께"}
                ],
            },
            "factors": [],
        },
        headers=member.headers,
    )
    assert made.status_code == 201, made.text
    for run_ref in (str(uuid.uuid4()), "nope", made.json()["id"]):
        got = client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token)
        assert got.status_code == 404, got.text
        assert got.json()["error"]["details"]["reason"] == "not_found"


def test_상태도_서비스_계정만(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, _project = _submitted(client, db, admin, member, service_token)
    got = client.get(f"/api/auto/runs/{run_ref}/status", headers=member.headers)
    assert got.status_code == 403
    assert got.json()["error"]["details"]["reason"] == "permission"
