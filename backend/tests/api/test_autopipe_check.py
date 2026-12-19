"""자동 파이프라인 ② — `auto_check`: 과제 → 작업 → 생성과 같은 검사, **읽기만**(ADR 0016 의
3 · 4).

과제는 PLM 사본의 `plm_task` 객체(key = 과제코드)이고, 작업은 그 객체에 태그로 이어진다. 시험은
그 둘을 DB 에 바로 만든다 — 태그를 붙이는 길(`/api/tags`)은 태그 시험이 본다.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.audit.models import AuditEntry
from app.modules.doe.models import DoeStudy
from app.modules.jobs.models import Job
from app.modules.objects.models import ObjectInstance, ObjectLink
from app.modules.ontology.models import ObjectType
from app.modules.works.models import Work, WorkVersion
from tests.api.conftest import Signed, make_user

SECRET = "gateway-shared-secret"

#: 연결판은 숫자로, 튜닝보만 치수 이름으로 — DOE 시험(`test_doe.JIG`)과 같은 도면.
JIG: dict[str, Any] = {
    "params": {"두께": 6.0, "길이": 90.0},
    "nodes": [
        {
            "id": "연결판",
            "op": "box",
            "length": 60,
            "width": 60,
            "height": 12,
            "align": ["min", "center", "min"],
        },
        {
            "id": "튜닝보",
            "op": "box",
            "length": "=길이",
            "width": 40,
            "height": "=두께",
            "at": [60, 0, 0],
            "align": ["min", "center", "min"],
        },
        {"id": "지그", "op": "union", "targets": ["연결판", "튜닝보"]},
    ],
}

BODY: dict[str, Any] = {
    "factors": [{"name": "두께", "mode": "list", "values": [6, 10]}],
    "method": "factorial",
    "seed": 7,
}

#: 모달 해석 — 바닥 고정. 재료는 시험마다 붙이거나 뺀다.
CONDITIONS: dict[str, Any] = {
    "named_selections": [
        {"name": "바닥", "entity": "face", "select": {"what": "faces", "role": "bottom"}}
    ],
    "constraints": [{"name": "고정", "type": "fixed_support", "on": "바닥"}],
    "analysis": {"type": "modal", "modes": 6},
}

MATERIAL: dict[str, Any] = {
    "apply_to": ["전체"],
    "ref": {"source": "matnexus", "name": "알루미늄"},
    "payload": {
        "density": 2700.0,
        "density_unit": "kg/m3",
        "youngs_modulus": 70000.0,
        "youngs_modulus_unit": "MPa",
        "poisson_ratio": 0.33,
        "declared_properties": [],
    },
}


@pytest.fixture
def share(tmp_path: Path) -> Iterator[Path]:
    """공유 폴더 — 임시 폴더에 표지까지. 진짜 F: 드라이브에 쓰지 않는다."""
    settings = get_settings()
    before = settings.doe_export_root
    root = tmp_path / "공유"
    root.mkdir()
    (root / ".compcore-share").write_text("", encoding="utf-8")
    settings.doe_export_root = root
    yield root
    settings.doe_export_root = before


@pytest.fixture
def service_token(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """서비스 계정의 위임 토큰(`auto` · `portal`) — 엔진이 받는 그대로."""
    settings = get_settings()
    monkeypatch.setattr(settings, "heax_sso_secret", SECRET)
    monkeypatch.setattr(settings, "heax_sso_allowed_ips", "")
    monkeypatch.setattr(settings, "heax_sso_jit_create", True)
    user = make_user(db, label="autopipe", is_system_admin=False)
    monkeypatch.setattr(settings, "auto_service_email", user.email)
    response = client.post(
        "/api/auth/sso",
        headers={
            "X-Heax-Gateway-Secret": SECRET,
            "X-Hwax-Delegate-Email": user.email,
            "X-Heax-User-Name": quote("게이트웨이"),
            "X-Heax-Client": "autopipe",
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _ok(response: Any) -> Any:
    assert response.status_code in (200, 201), response.text
    return response.json()


def _profile(client: TestClient, admin: Signed, body: dict[str, Any] = BODY) -> str:
    slug = f"bracket-{uuid.uuid4().hex[:6]}"
    _ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": slug, "title": "브래킷 두께", "body": body},
        )
    )
    _ok(
        client.post(
            f"/api/auto/admin/profiles/{slug}/enabled",
            headers=admin.headers,
            json={"enabled": True},
        )
    )
    return slug


def _task(db: Session) -> tuple[str, uuid.UUID]:
    """PLM 사본의 과제 하나 — key 가 과제코드다."""
    kind = db.scalar(select(ObjectType).where(ObjectType.slug == "plm_task"))
    if kind is None:
        kind = ObjectType(slug="plm_task", label="과제", key_policy="required")
        db.add(kind)
        db.flush()
    key = f"FAKE-TASK-{uuid.uuid4().hex[:6].upper()}"
    task = ObjectInstance(type_id=kind.id, key=key, label=f"과제 {key}")
    db.add(task)
    db.commit()
    return key, task.id


def _work(
    client: TestClient,
    db: Session,
    who: Signed,
    task: uuid.UUID,
    *,
    name: str = "브래킷",
    conditions: dict[str, Any] | None = None,
) -> str:
    """과제 태그를 붙인 작업 — 현재 버전의 조건까지."""
    made = _ok(
        client.post(
            "/api/works",
            json={"name": name, "kind": "part", "recipe": JIG},
            headers=who.headers,
        )
    )
    work_id = uuid.UUID(made["id"])
    if conditions is not None:
        version = db.scalar(select(WorkVersion).where(WorkVersion.work_id == work_id))
        assert version is not None
        version.conditions = conditions
    db.add(
        ObjectLink(
            src_type="cc_work",
            src_id=work_id,
            dst_type="plm_task",
            dst_id=task,
            relation="cc_tagged",
        )
    )
    db.commit()
    return str(work_id)


def _check(
    client: TestClient, headers: dict[str, str], project: str | None, profile: str
) -> Any:
    return client.post(
        "/api/auto/check",
        headers=headers,
        json={"subject": {"project": project, "revision": "dv1"}, "profile": profile},
    )


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _counts(db: Session) -> tuple[int, ...]:
    db.expire_all()
    return tuple(
        int(db.scalar(select(func.count()).select_from(model)) or 0)
        for model in (DoeStudy, Job, AuditEntry, WorkVersion)
    )


# ── 준비됨 ─────────────────────────────────────────────────────────────────────


def test_준비되면_inputs_둘이고_아무것도_바꾸지_않는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    conditions = {**CONDITIONS, "materials": [MATERIAL]}
    work = _work(client, db, member, task, conditions=conditions)
    before = _counts(db)

    out = _ok(_check(client, service_token, key, slug))

    assert out["ready"] is True and out["missing"] == []
    by_kind = {one["kind"]: one for one in out["inputs"]}
    assert by_kind["compcore_work"]["ref"] == f"{work}@1"
    assert by_kind["compcore_work"]["sha256"] == _digest(
        {"recipe": JIG, "conditions": conditions}
    )
    profile = _ok(client.get(f"/api/auto/admin/profiles/{slug}", headers=admin.headers))
    assert by_kind["compcore_profile"] == {
        "kind": "compcore_profile",
        "ref": f"{slug}@1",
        "sha256": profile["current"]["content_sha256"],
    }
    # 읽기만 — 스터디 · 작업 큐 · 감사 · 버전 어느 것도 늘지 않고, 공유 폴더에도 안 쓴다.
    assert _counts(db) == before
    assert sorted(one.name for one in share.iterdir()) == [".compcore-share"]


def test_조건이_없는_작업은_재료를_묻지_않는다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    """형상만 훑는 DOE 에는 재료가 없어도 된다 — 워커의 「재료가 빈 파트」 와 같은 규칙."""
    slug = _profile(client, admin)
    key, task = _task(db)
    _work(client, db, member, task)
    assert _ok(_check(client, service_token, key, slug))["ready"] is True


# ── 신원 ───────────────────────────────────────────────────────────────────────


def test_서비스_계정이_아니면_permission(
    client: TestClient, db: Session, admin: Signed, member: Signed, share: Path
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    _work(client, db, member, task)
    for who in (member, admin):
        refused = _check(client, who.headers, key, slug)
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["details"]["reason"] == "permission"


# ── 과제 · 작업 ─────────────────────────────────────────────────────────────────


def test_과제_key_가_없거나_사본에_없으면_project_key(
    client: TestClient, admin: Signed, service_token: dict[str, str], share: Path
) -> None:
    slug = _profile(client, admin)
    for project in (None, "NO-SUCH-TASK"):
        out = _ok(_check(client, service_token, project, slug))
        assert out["ready"] is False and out["inputs"] == []
        assert [(one["kind"], one["name"]) for one in out["missing"]] == [
            ("project_key", "project")
        ]


def test_key_는_글자_그대로_견준다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    _work(client, db, member, task)
    out = _ok(_check(client, service_token, key.lower(), slug))
    assert [one["kind"] for one in out["missing"]] == ["project_key"]


def test_작업이_없으면_input_여럿이면_human_input_휴지통은_뺀다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    out = _ok(_check(client, service_token, key, slug))
    assert [(one["kind"], one["name"]) for one in out["missing"]] == [("input", "work")]

    first = _work(client, db, member, task, name="브래킷 A")
    _work(client, db, member, task, name="브래킷 B")
    out = _ok(_check(client, service_token, key, slug))
    [miss] = out["missing"]
    assert (miss["kind"], miss["name"]) == ("human_input", "work")
    assert "2개" in miss["why"] and "브래킷 A" in miss["why"] and "브래킷 B" in miss["why"]

    # 휴지통에 간 작업은 세지 않는다 — 남은 하나로 준비된다.
    row = db.get(Work, uuid.UUID(first))
    assert row is not None
    row.deleted_at = datetime.now(UTC)
    db.commit()
    assert _ok(_check(client, service_token, key, slug))["ready"] is True


# ── profile · 생성 검사 ──────────────────────────────────────────────────────────


def test_profile_이_없거나_꺼졌으면_input_profile(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    _work(client, db, member, task)
    _ok(
        client.post(
            f"/api/auto/admin/profiles/{slug}/enabled",
            headers=admin.headers,
            json={"enabled": False},
        )
    )
    for profile in (slug, "no-such-profile"):
        out = _ok(_check(client, service_token, key, profile))
        assert [(one["kind"], one["name"]) for one in out["missing"]] == [("input", "profile")]


def test_도면에_없는_인자는_input_factors(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(
        client,
        admin,
        {"factors": [{"name": "폭", "mode": "list", "values": [1, 2]}], "method": "factorial"},
    )
    key, task = _task(db)
    _work(client, db, member, task)
    out = _ok(_check(client, service_token, key, slug))
    [miss] = out["missing"]
    assert (miss["kind"], miss["name"]) == ("input", "factors")
    assert "브래킷" in miss["why"] and "폭" in miss["why"]


def test_표본_수가_상한을_넘으면_input_factors(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(
        client,
        admin,
        {
            "factors": [{"name": "두께", "mode": "range", "start": 4, "end": 12, "steps": 3}],
            "method": "lhs",
            "samples": 100000,
        },
    )
    key, task = _task(db)
    _work(client, db, member, task)
    [miss] = _ok(_check(client, service_token, key, slug))["missing"]
    assert (miss["kind"], miss["name"]) == ("input", "factors")
    assert "100000" in miss["why"]


def test_해석_조건이_틀리면_input_conditions(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    broken = {
        **CONDITIONS,
        "materials": [MATERIAL],
        "constraints": [{"name": "고정", "type": "fixed_support", "on": "없는이름표"}],
    }
    _work(client, db, member, task, conditions=broken)
    [miss] = _ok(_check(client, service_token, key, slug))["missing"]
    assert (miss["kind"], miss["name"]) == ("input", "conditions")
    assert "해석 조건" in miss["why"]


def test_해석_대상인데_재료가_없으면_human_input_material(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, task = _task(db)
    _work(client, db, member, task, conditions=CONDITIONS)
    [miss] = _ok(_check(client, service_token, key, slug))["missing"]
    assert (miss["kind"], miss["name"]) == ("human_input", "material")


# ── 공유 폴더 ───────────────────────────────────────────────────────────────────


def test_공유_폴더에_표지가_없으면_infra_다른_것도_함께_말한다(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    service_token: dict[str, str],
    share: Path,
) -> None:
    slug = _profile(client, admin)
    key, _task_id = _task(db)
    (share / ".compcore-share").unlink()
    out = _ok(_check(client, service_token, key, slug))
    assert [(one["kind"], one["name"]) for one in out["missing"]] == [
        ("input", "work"),
        ("infra", "share"),
    ]
    assert ".compcore-share" in out["missing"][1]["why"]
    # 표지를 찾느라 만들지 않는다.
    assert list(share.iterdir()) == []
