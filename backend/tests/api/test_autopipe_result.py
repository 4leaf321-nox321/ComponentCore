"""자동 파이프라인 ⑤ — `auto_result`: 끝난 실행의 봉투, 끝나지 않았으면 `not_done`(ADR 0016
의 8)."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.autopipe import services as autopipe
from app.modules.autopipe.models import AutoRun
from app.modules.doe.models import DoePoint
from tests.api.conftest import Signed
from tests.api.test_autopipe_check import (  # noqa: F401 — 픽스처를 이 모듈에서 쓴다
    _profile,
    _task,
    _work,
    service_token,
    share,
)

#: 점 여덟 — 실패한 점의 까닭을 다섯까지만 적는지 본다.
EIGHT: dict[str, Any] = {
    "factors": [{"name": "두께", "mode": "list", "values": [4, 5, 6, 7, 8, 9, 10, 11]}],
    "method": "factorial",
    "seed": 3,
}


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


def _submit(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> tuple[str, str, str, str]:
    """(run_ref, 과제 key, profile, 작업 id)."""
    slug = _profile(client, admin, body) if body else _profile(client, admin)
    project, task = _task(db)
    work = _work(client, db, member, task)
    made = client.post(
        "/api/auto/submit",
        headers=headers,
        json={
            "subject": {"project": project, "revision": "dv1", "refs": {"plm": "T-1"}},
            "profile": slug,
            "idem_key": uuid.uuid4().hex + uuid.uuid4().hex,
        },
    )
    assert made.status_code == 200, made.text
    return made.json()["run_ref"], project, slug, work


def test_끝나지_않았으면_not_done_과_지금_state(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, *_ = _submit(client, db, admin, member, service_token)
    got = client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token)
    assert got.status_code == 409, got.text
    assert got.json()["error"]["details"] == {"reason": "not_done", "state": "running"}


def test_봉투는_받은_subject_에_작업_id_를_더하고_합부는_판정하지_않는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, project, slug, work = _submit(client, db, admin, member, service_token)
    assert autopipe.export_waiting(db) == {"exported": 1}

    got = client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token)
    assert got.status_code == 200, got.text
    out = got.json()
    assert out["run_ref"] == run_ref and out["profile"] == slug
    assert out["subject"] == {
        "project": project,
        "revision": "dv1",
        "refs": {"plm": "T-1", "compcore": work},
    }
    assert out["verdict"] == "unknown" and out["app_version"]
    assert [(one["name"], one["unit"], one["value"]) for one in out["metrics"]] == [
        ("points_total", "개", 2),
        ("points_done", "개", 2),
        ("points_failed", "개", 0),
    ]
    assert out["artifacts"] == [{"kind": "compcore_study", "location": run_ref}]
    assert [one["ref"] for one in out["inputs"]] == [f"{work}@1", f"{slug}@1"]
    assert out["notes"][0] == autopipe.NO_VERDICT
    assert out["notes"][1].startswith("공유 폴더: ") and run_ref[:8] in out["notes"][1]
    assert len(out["notes"]) == 2
    # 계약 §0.3 — 시각은 ISO 8601 UTC.
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out["finished_at"])
    assert "folder" not in {one["kind"] for one in out["artifacts"]}


def test_실패한_점의_까닭은_다섯까지_나머지는_개수로(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, *_ = _submit(client, db, admin, member, service_token, EIGHT)
    study_id = uuid.UUID(run_ref)
    db.execute(
        update(DoePoint)
        .where(DoePoint.study_id == study_id, DoePoint.number > 1)
        .values(status="failed", error="메시를 만들지 못했습니다")
    )
    db.commit()
    assert autopipe.export_waiting(db) == {"exported": 1}

    out = client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token).json()
    values = {one["name"]: one["value"] for one in out["metrics"]}
    assert values == {"points_total": 8, "points_done": 1, "points_failed": 7}
    whys = [one for one in out["notes"] if " 실패: " in one]
    assert whys == [f"p{n:04d} 실패: 메시를 만들지 못했습니다" for n in range(2, 7)]
    assert out["notes"][-1] == "그 밖에 실패한 점 2개"


def test_결과도_서비스_계정만_모르는_run_ref_는_not_found(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, *_ = _submit(client, db, admin, member, service_token)
    got = client.get(f"/api/auto/runs/{run_ref}/result", headers=member.headers)
    assert got.status_code == 403
    got = client.get(f"/api/auto/runs/{uuid.uuid4()}/result", headers=service_token)
    assert got.status_code == 404
    assert got.json()["error"]["details"]["reason"] == "not_found"
