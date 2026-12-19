"""자동 파이프라인 ③ — `auto_submit`: 키로 먼저 찾고 견주지 않는다, 스터디와 자동 실행 기록은
한 트랜잭션(ADR 0016 의 5).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.accounts.models import User
from app.modules.autopipe.models import AutoRun
from app.modules.doe import services as doe_services
from app.modules.doe.models import DoeStudy
from app.modules.jobs.models import Job
from app.modules.works.models import WorkVersion
from tests.api.conftest import Signed
from tests.api.test_autopipe_check import (  # noqa: F401 — 픽스처를 이 모듈에서 쓴다
    CONDITIONS,
    JIG,
    MATERIAL,
    _profile,
    _task,
    _work,
    service_token,
    share,
)

KEY = "0123456789abcdef" * 4


def _submit(
    client: TestClient,
    headers: dict[str, str],
    project: str | None,
    profile: str,
    key: str = KEY,
) -> Any:
    return client.post(
        "/api/auto/submit",
        headers=headers,
        json={
            "subject": {"project": project, "revision": "dv1"},
            "profile": profile,
            "idem_key": key,
        },
    )


def _service(db: Session) -> User:
    user = db.scalar(select(User).where(User.email == get_settings().auto_service_email))
    assert user is not None
    return user


def _key() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def test_제출은_서비스_계정_명의의_스터디와_자동_실행_기록을_한_번에_만든다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    slug = _profile(client, admin)
    project, task = _task(db)
    conditions = {**CONDITIONS, "materials": [MATERIAL]}
    work = _work(client, db, member, task, conditions=conditions)
    key = _key()

    made = _submit(client, service_token, project, slug, key)
    assert made.status_code == 200, made.text
    out = made.json()
    # 시험은 작업을 그 자리에서 돌린다 — 다 만들고 내보내기를 기다리면 `running` 이다.
    assert out["created"] is True and out["state"] in ("queued", "running")

    db.expire_all()
    study = db.get(DoeStudy, uuid.UUID(out["run_ref"]))
    assert study is not None
    service = _service(db)
    assert study.owner_id == service.id and study.requested_by_id is None
    assert str(study.work_id) == work and study.idempotency_key == key
    assert study.name == f"브래킷 · {slug}"
    assert study.recipe == JIG and study.conditions == conditions
    assert study.point_count == 2 and study.seed == 7
    assert study.source_meta == {
        "auto": {
            "subject": {"project": project, "revision": "dv1", "refs": {}},
            "profile": slug,
            "profile_version": 1,
        }
    }
    job = db.get(Job, study.job_id)
    assert job is not None and job.requested_by_id == service.id

    run = db.scalar(select(AutoRun).where(AutoRun.study_id == study.id))
    assert run is not None
    assert (run.idem_key, run.profile_slug, run.profile_version) == (key, slug, 1)
    assert str(run.work_id) == work and run.work_version == 1
    assert run.export_state == "waiting" and run.service_id == service.id
    assert [one["kind"] for one in run.inputs] == ["compcore_work", "compcore_profile"]
    assert run.inputs[0]["ref"] == f"{work}@1"


def test_같은_키면_작업이_바뀌어도_같은_run_ref_를_created_false_로(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    slug = _profile(client, admin)
    project, task = _task(db)
    work = _work(client, db, member, task)
    key = _key()
    first = _submit(client, service_token, project, slug, key).json()

    # 재시도 사이에 작업의 조건이 바뀌었다 — 견주지 않고 같은 실행을 준다.
    version = db.scalar(select(WorkVersion).where(WorkVersion.work_id == uuid.UUID(work)))
    assert version is not None
    version.conditions = {**CONDITIONS, "materials": [MATERIAL]}
    db.commit()
    again = _submit(client, service_token, project, slug, key)
    assert again.status_code == 200, again.text
    out = again.json()
    assert out["run_ref"] == first["run_ref"] and out["created"] is False
    assert out["state"] in ("queued", "running")
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(AutoRun).where(AutoRun.idem_key == key))
        == 1
    )


def test_키_모양이_틀리면_bad_request(
    client: TestClient,
    db: Session,
    admin: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    slug = _profile(client, admin)
    for key in ("ABC", "0123456789ABCDEF" * 4, "g" * 64):
        refused = _submit(client, service_token, "FAKE-TASK-001", slug, key)
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"]["details"] == {"reason": "bad_request"}


def test_입력이_모자라면_만들지_않고_not_ready_와_missing(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    slug = _profile(client, admin)
    project, task = _task(db)
    _work(client, db, member, task, conditions=CONDITIONS)  # 재료가 없다
    before = db.scalar(select(func.count()).select_from(DoeStudy))

    refused = _submit(client, service_token, project, slug, _key())
    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert error["details"]["reason"] == "not_ready"
    assert [(one["kind"], one["name"]) for one in error["details"]["missing"]] == [
        ("human_input", "material")
    ]
    assert "재료" in error["message"]
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(DoeStudy)) == before


def test_서비스_계정이_아니면_permission(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    share: Path,  # noqa: F811
) -> None:
    slug = _profile(client, admin)
    project, task = _task(db)
    _work(client, db, member, task)
    refused = _submit(client, member.headers, project, slug, _key())
    assert refused.status_code == 403
    assert refused.json()["error"]["details"]["reason"] == "permission"


def test_같은_키로_동시에_둘이면_유일_색인이_막고_먼저_것을_준다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """둘 다 앞의 조회가 비었다 — 뒤의 것은 스터디를 넣다가 색인에 걸리고, 먼저 생긴 것을
    받는다. 자동 실행 기록도 하나만 남는다(같은 트랜잭션이라 함께 되돌아간다)."""
    slug = _profile(client, admin)
    project, task = _task(db)
    _work(client, db, member, task)
    key = _key()
    first = _submit(client, service_token, project, slug, key).json()

    real = doe_services.study_by_key
    calls = {"n": 0}

    def late(*args: Any, **kwargs: Any) -> DoeStudy | None:
        calls["n"] += 1
        return None if calls["n"] <= 2 else real(*args, **kwargs)

    monkeypatch.setattr(doe_services, "study_by_key", late)
    again = _submit(client, service_token, project, slug, key)
    assert again.status_code == 200, again.text
    assert again.json()["run_ref"] == first["run_ref"] and again.json()["created"] is False
    assert calls["n"] == 3
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(AutoRun).where(AutoRun.idem_key == key))
        == 1
    )


def test_doe_create_도_동시에_온_같은_키를_먼저_것으로_잇고_다르면_DOE_18(
    client: TestClient, member: Signed, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(get_settings(), "doe_export_root", tmp_path / "공유")
    body = {
        "name": "동시에 둘",
        "recipe": JIG,
        "factors": [{"name": "두께", "mode": "list", "values": [6]}],
        "idempotency_key": f"race-{uuid.uuid4().hex[:8]}",
    }
    first = client.post("/api/doe", json=body, headers=member.headers)
    assert first.status_code == 201, first.text

    real = doe_services.study_by_key
    calls = {"n": 0}

    def late(*args: Any, **kwargs: Any) -> DoeStudy | None:
        calls["n"] += 1
        return None if calls["n"] == 1 else real(*args, **kwargs)

    monkeypatch.setattr(doe_services, "study_by_key", late)
    again = client.post("/api/doe", json=body, headers=member.headers)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"]

    calls["n"] = 0
    other = {**body, "factors": [{"name": "두께", "mode": "list", "values": [8]}]}
    bad = client.post("/api/doe", json=other, headers=member.headers)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "CCR-DOE-0018"
