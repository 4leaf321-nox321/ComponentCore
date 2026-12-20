"""자동 파이프라인 관리 화면 — 자동 실행 목록, 공유 폴더 상태, 「이 과제로 확인」(ADR 0016,
D5).

목록의 상태는 엔진이 받는 `auto_status` 와 **같은 셈**이어야 한다 — 사람과 엔진이 같은 실행을
다르게 보면 「엔진은 끝났다는데 화면은 도는 중」 같은 말이 생긴다.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.autopipe import services as autopipe
from app.modules.autopipe.models import AutoRun
from app.modules.doe.models import DoeStudy
from app.shared.pagination import MAX_LIMIT
from tests.api.conftest import Signed
from tests.api.test_autopipe_check import (  # noqa: F401 — 픽스처를 이 모듈에서 쓴다
    BODY,
    _ok,
    _task,
    _work,
    service_token,
    share,
)
from tests.api.test_autopipe_result import _submit


@pytest.fixture(autouse=True)
def no_leftover_runs(db: Session) -> None:
    """앞 시험이 남긴 「내보내기 대기」 는 끝난 것으로 둔다(`test_autopipe_result` 와 같은
    까닭)."""
    db.execute(
        update(AutoRun)
        .where(AutoRun.export_state == "waiting")
        .values(export_state="cancelled")
    )
    db.commit()


def _page(client: TestClient, admin: Signed, **query: int | str) -> dict[str, Any]:
    page: dict[str, Any] = _ok(
        client.get("/api/auto/admin/runs", headers=admin.headers, params=query)
    )
    return page


def _runs(client: TestClient, admin: Signed, **query: int | str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = _page(client, admin, **query)["items"]
    return rows


def test_자동_실행_목록은_엔진이_받는_상태와_같고_과제_작업_점_수를_더한다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, project, slug, work = _submit(client, db, admin, member, service_token)
    row = next(one for one in _runs(client, admin) if one["run_ref"] == run_ref)
    engine = _ok(client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token))
    assert row["state"] == engine["state"] == "running"
    assert row["export_state"] == "waiting" and row["exported_at"] is None
    assert (row["project"], row["revision"]) == (project, "dv1")
    assert row["profile"] == f"{slug}@1"
    assert (row["work_id"], row["work_name"]) == (work, "브래킷")
    assert row["name"] == f"브래킷 · {slug}"
    assert (row["points_total"], row["points_done"], row["points_failed"]) == (2, 2, 0)

    assert autopipe.export_waiting(db) == {"exported": 1}
    row = next(one for one in _runs(client, admin) if one["run_ref"] == run_ref)
    engine = _ok(client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token))
    assert row["state"] == engine["state"] == "done"
    assert row["export_state"] == "exported" and row["exported_at"]
    assert row["detail"] is engine["detail"] is None


def test_목록은_최근_것부터_한_쪽씩(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    older, *_ = _submit(client, db, admin, member, service_token)
    newer, *_ = _submit(client, db, admin, member, service_token)
    rows = _runs(client, admin, limit=2)
    assert [one["run_ref"] for one in rows] == [newer, older]
    first = _page(client, admin, limit=1)
    assert [one["run_ref"] for one in first["items"]] == [newer]
    second = _page(client, admin, limit=1, offset=1)
    assert [one["run_ref"] for one in second["items"]] == [older]
    assert (second["limit"], second["offset"]) == (1, 1)
    assert first["total"] == second["total"] >= 2
    # 다른 목록과 같이 상한은 서버가 강제한다.
    assert _page(client, admin, limit=MAX_LIMIT + 1)["limit"] == MAX_LIMIT


def test_상태로_거른_목록은_줄마다_보이는_상태와_같다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    """거르기는 SQL 이, 줄의 상태는 `run_state` 가 센다 — 둘이 어긋나면 안 된다."""
    made = [_submit(client, db, admin, member, service_token)[0] for _ in range(5)]
    for run_ref, values in zip(made, ("exported", "failed", "cancelled"), strict=False):
        db.execute(
            update(AutoRun)
            .where(AutoRun.study_id == uuid.UUID(run_ref))
            .values(export_state=values)
        )
    # 넷째는 다 만들고 내보내기를 기다리는 중(running), 다섯째는 아직 줄에도 없다(queued).
    db.execute(update(DoeStudy).where(DoeStudy.id == uuid.UUID(made[4])).values(job_id=None))
    db.commit()

    everything = _runs(client, admin, limit=MAX_LIMIT)
    shown = {one["run_ref"]: one["state"] for one in everything}
    assert [shown[one] for one in made] == ["done", "failed", "cancelled", "running", "queued"]
    for state in ("queued", "running", "done", "failed", "cancelled"):
        page = _page(client, admin, state=state, limit=MAX_LIMIT)
        assert {one["run_ref"] for one in page["items"]} == {
            ref for ref, was in shown.items() if was == state
        }
        assert page["total"] == len(page["items"]) >= 1
    wrong = client.get(
        "/api/auto/admin/runs", headers=admin.headers, params={"state": "exported"}
    )
    assert wrong.status_code == 422, wrong.text


def test_목록은_과제_key_와_이름_profile_로_찾는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, project, slug, _work_id = _submit(client, db, admin, member, service_token)
    _submit(client, db, admin, member, service_token)
    for query in (project, project.lower(), slug, f"브래킷 {project}"):
        page = _page(client, admin, q=query)
        assert [one["run_ref"] for one in page["items"]] == [run_ref], query
        assert page["total"] == 1
    assert _page(client, admin, q=project, state="failed")["total"] == 0
    assert _page(client, admin, q="없는-과제")["items"] == []


def test_내보내기를_포기한_실행은_까닭을_엔진과_같이_보인다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, *_ = _submit(client, db, admin, member, service_token)
    db.execute(
        update(AutoRun)
        .where(AutoRun.study_id == uuid.UUID(run_ref))
        .values(
            export_state="failed",
            export_error="30분 동안 내보내지 못했습니다. 마지막 오류: 막힘",
        )
    )
    db.commit()
    row = next(one for one in _runs(client, admin) if one["run_ref"] == run_ref)
    engine = _ok(client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token))
    assert row["state"] == engine["state"] == "failed"
    assert (
        row["detail"] == engine["detail"] == "30분 동안 내보내지 못했습니다. 마지막 오류: 막힘"
    )


def test_서비스_계정_상태에_공유_폴더가_왜_안_되는지가_실린다(
    client: TestClient,
    admin: Signed,
    share: Path,  # noqa: F811
) -> None:
    status = _ok(client.get("/api/auto/admin/service", headers=admin.headers))
    assert status["share_problem"] is None

    (share / ".compcore-share").unlink()
    status = _ok(client.get("/api/auto/admin/service", headers=admin.headers))
    assert status["share_problem"] and ".compcore-share" in status["share_problem"]


def test_profile_은_지금_판으로_걸면_만들_설계점_수를_보인다(
    client: TestClient, admin: Signed
) -> None:
    slug = f"bracket-{uuid.uuid4().hex[:6]}"
    made = _ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": slug, "title": "브래킷 두께", "body": BODY},
        )
    )
    assert made["points"] == 2
    listed = _ok(client.get("/api/auto/admin/profiles", headers=admin.headers))
    assert next(one for one in listed if one["slug"] == slug)["points"] == 2


def test_이_과제로_확인은_꺼진_profile_도_엔진과_같은_검사로_본다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    share: Path,  # noqa: F811
) -> None:
    slug = f"bracket-{uuid.uuid4().hex[:6]}"
    _ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": slug, "title": "브래킷 두께", "body": BODY},
        )
    )
    project, task = _task(db)
    work = _work(client, db, member, task)

    got = _ok(
        client.post(
            "/api/auto/admin/check",
            headers=admin.headers,
            json={"project": project, "profile": slug},
        )
    )
    assert got["ready"] is True and got["missing"] == []
    assert [one["ref"] for one in got["inputs"]] == [f"{work}@1", f"{slug}@1"]

    nowhere = _ok(
        client.post(
            "/api/auto/admin/check",
            headers=admin.headers,
            json={"project": "FAKE-TASK-NONE", "profile": slug},
        )
    )
    assert nowhere["ready"] is False
    assert [(one["kind"], one["name"]) for one in nowhere["missing"]] == [
        ("project_key", "project")
    ]


def test_엔진의_확인은_여전히_켠_profile_만_본다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    slug = f"bracket-{uuid.uuid4().hex[:6]}"
    _ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": slug, "title": "브래킷 두께", "body": BODY},
        )
    )
    project, task = _task(db)
    _work(client, db, member, task)
    got = _ok(
        client.post(
            "/api/auto/check",
            headers=service_token,
            json={"subject": {"project": project}, "profile": slug},
        )
    )
    assert got["ready"] is False
    assert [(one["kind"], one["name"]) for one in got["missing"]] == [("input", "profile")]


def test_관리_화면의_목록과_확인은_시스템_관리자만(
    client: TestClient,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
) -> None:
    for headers in (member.headers, service_token):
        assert client.get("/api/auto/admin/runs", headers=headers).status_code == 403
        denied = client.post(
            "/api/auto/admin/check",
            headers=headers,
            json={"project": "FAKE-TASK-X", "profile": "x"},
        )
        assert denied.status_code == 403, denied.text
    assert get_settings().auto_service_email  # 서비스 계정 토큰이 정말 서비스 계정의 것이다


def test_미리_보기는_저장_때와_같은_검사로_모양_해시_점_수를_보이고_저장하지_않는다(
    client: TestClient, admin: Signed
) -> None:
    before = _ok(client.get("/api/auto/admin/profiles", headers=admin.headers))
    got = _ok(
        client.post("/api/auto/admin/profiles/preview", headers=admin.headers, json=BODY)
    )
    assert got["points"] == 2 and got["warnings"] == []
    assert got["body"]["factors"][0]["name"] == "두께"
    assert got["max_points"] >= 1 and got["max_samples"] >= 1
    assert _ok(client.get("/api/auto/admin/profiles", headers=admin.headers)) == before

    slug = f"bracket-{uuid.uuid4().hex[:6]}"
    made = _ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": slug, "title": "브래킷 두께", "body": BODY},
        )
    )
    # 저장한 판의 해시와 같다 — 화면은 이것으로 「저장해도 판이 그대로」 를 말한다.
    assert got["content_sha256"] == made["current"]["content_sha256"]

    broken = client.post(
        "/api/auto/admin/profiles/preview",
        headers=admin.headers,
        json={"factors": [{"name": "두께", "value": 1}, {"name": "두께", "value": 2}]},
    )
    assert broken.status_code == 400, broken.text
    assert broken.json()["error"]["code"].endswith("AUTO-0002")
    assert "두 번" in broken.json()["error"]["message"]


def test_미리_보기는_서버_상한을_넘으면_저장은_되지만_막힐_것을_알린다(
    client: TestClient, admin: Signed
) -> None:
    grid = {
        "factors": [
            {"name": "두께", "mode": "range", "start": 1, "end": 30, "steps": 30},
            {"name": "길이", "mode": "range", "start": 50, "end": 100, "steps": 11},
        ],
        "method": "factorial",
    }
    got = _ok(
        client.post("/api/auto/admin/profiles/preview", headers=admin.headers, json=grid)
    )
    assert got["points"] == 330 > got["max_points"]
    assert len(got["warnings"]) == 1 and "확인 단계에서 차단됩니다" in got["warnings"][0]

    many = _ok(
        client.post(
            "/api/auto/admin/profiles/preview",
            headers=admin.headers,
            json={**BODY, "method": "lhs", "samples": 100000},
        )
    )
    assert len(many["warnings"]) == 1 and "표본 수 100000개" in many["warnings"][0]


def test_미리_보기도_시스템_관리자만(client: TestClient, member: Signed) -> None:
    denied = client.post("/api/auto/admin/profiles/preview", headers=member.headers, json=BODY)
    assert denied.status_code == 403, denied.text


def test_실패한_실행을_사람용으로_다시_내보내도_엔진에는_실패로_남는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    """엔진은 끝 상태를 받으면 그 run_ref 를 다시 묻지 않고, 다시 돌릴 때는 새 키로 온다(포털
    엔진, SimEngBay 오케스트레이터 확인 2026-12-20). 그래서 상태는 그대로 두고 폴더만
    놓는다."""
    run_ref, *_ = _submit(client, db, admin, member, service_token)
    db.execute(
        update(AutoRun)
        .where(AutoRun.study_id == uuid.UUID(run_ref))
        .values(
            export_state="failed",
            export_error="30분 동안 내보내지 못했습니다. 마지막 오류: 막힘",
        )
    )
    db.commit()
    row = next(one for one in _runs(client, admin) if one["run_ref"] == run_ref)
    assert row["shared_at"] is None

    _ok(client.post(f"/api/doe/{run_ref}/export", headers=admin.headers))
    row = next(one for one in _runs(client, admin) if one["run_ref"] == run_ref)
    engine = _ok(client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token))
    assert row["state"] == engine["state"] == "failed"
    assert row["export_state"] == "failed" and row["exported_at"] is None
    assert row["shared_at"]
    late = client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token)
    assert late.status_code == 409 and late.json()["error"]["details"]["state"] == "failed"


def test_자동_실행의_DOE_는_다시_만들거나_점을_더하지_않는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    run_ref, *_ = _submit(client, db, admin, member, service_token)
    assert autopipe.export_waiting(db) == {"exported": 1}
    assert _ok(client.get(f"/api/doe/{run_ref}", headers=admin.headers))["auto"] is True
    for asked in (
        client.post(f"/api/doe/{run_ref}/rerun", headers=admin.headers),
        client.post(
            f"/api/doe/{run_ref}/extend",
            headers=admin.headers,
            json={"method": "lhs", "samples": 2},
        ),
    ):
        assert asked.status_code == 409, asked.text
        assert asked.json()["error"]["code"].endswith("DOE-0032")
    out = _ok(client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token))
    assert [one["value"] for one in out["metrics"]] == [2, 2, 0]

    # 복제본은 자동 실행 표시를 옮기지 않는다 — 사람이 이어 하는 길이다.
    clone = _ok(client.post(f"/api/doe/{run_ref}/clone", headers=admin.headers, json={}))
    assert clone["id"] != run_ref and clone["auto"] is False
    again = client.post(f"/api/doe/{clone['id']}/rerun", headers=admin.headers)
    assert again.status_code == 200, again.text
