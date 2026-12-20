"""정의 가져오기 · 스냅샷 복원은 미리 본 그 계획만 적용한다 — `expected_fingerprint`
(`ontology/planmark.py`, SP ADR 0103 §3 · SP `test_plan_guards.py` 의 1절과 묶음 지문)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.ontology.models import OntologySnapshot
from tests.platform.conftest import Signed, finish_job
from tests.platform.test_ontology import _make_object, _make_property, _make_type

BOGUS = "0" * 64


def _hex() -> str:
    return uuid.uuid4().hex[:10]


def _code(response: Any) -> str:
    return str(response.json().get("error", {}).get("code", ""))


def _import(client: TestClient, admin: Signed, schema: dict[str, Any], **params: Any) -> Any:
    return client.post(
        "/api/ontology/import", params=params, json=schema, headers=admin.headers
    )


def _seen_schema(kind: str, label: str, data_type: str = "date") -> dict[str, Any]:
    return {
        "types": [
            {
                "slug": kind,
                "label": label,
                "properties": [{"key": "seen", "label": "본 날", "data_type": data_type}],
            }
        ]
    }


def test_정의_가져오기는_미리_본_뒤_잃는_값이_늘면_적용하지_않는다(
    client: TestClient, admin: Signed, db: Session
) -> None:
    """글 → 날짜는 시각을 버린다. 1개를 잃는 계획을 읽고 고른 「적용」 이 2개를 잃는 계획에
    통하면 안 된다."""
    label = f"기록 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(client, admin, kind, key="seen", label="본 날", data_type="text")
    _make_object(client, admin, kind, label="하나", properties={"seen": "2026-11-01 10:30"})
    schema = _seen_schema(kind, label)
    plan = _import(client, admin, schema).json()
    assert plan["fingerprint"] and plan["applied"] is False, plan
    snapshots = db.scalar(
        select(OntologySnapshot.id).order_by(OntologySnapshot.taken_at.desc())
    )

    _make_object(client, admin, kind, label="둘", properties={"seen": "2026-11-02 09:00"})
    refused = _import(
        client, admin, schema, dry_run="false", expected_fingerprint=plan["fingerprint"]
    )
    assert refused.status_code == 409 and _code(refused).endswith("ONTOLOGY-0095"), (
        refused.text
    )
    db.expire_all()
    assert (
        db.scalar(select(OntologySnapshot.id).order_by(OntologySnapshot.taken_at.desc()))
        == snapshots
    ), "남긴 스냅샷도 함께 되돌린다"
    still = client.get(f"/api/ontology/types/{kind}/properties", headers=admin.headers).json()
    assert {one["key"]: one["data_type"] for one in still}["seen"] == "text"

    again = _import(client, admin, schema).json()
    done = _import(
        client, admin, schema, dry_run="false", expected_fingerprint=again["fingerprint"]
    )
    assert done.status_code == 200 and done.json()["applied"] is True, done.text


def test_지문은_객체_수의_흔들림을_보지_않는다(client: TestClient, admin: Signed) -> None:
    """경고에 지금 객체 수가 섞여도(값이 있는 객체 N개) 잃는 값이 아니면 같은 계획이다."""
    label = f"기록 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(client, admin, kind, key="seen", label="본 날", data_type="text")
    _make_object(client, admin, kind, label="하나", properties={"seen": "2026-11-01"})
    schema = _seen_schema(kind, label)
    plan = _import(client, admin, schema).json()
    _make_object(client, admin, kind, label="둘", properties={"seen": "2026-11-02"})
    done = _import(
        client, admin, schema, dry_run="false", expected_fingerprint=plan["fingerprint"]
    )
    assert done.status_code == 200 and done.json()["applied"] is True, done.text


def test_지문을_안_보내면_예전처럼_지금_계획대로_적용한다(
    client: TestClient, admin: Signed
) -> None:
    label = f"설비 {_hex()}"
    kind = _make_type(client, admin, label=label)
    done = _import(
        client,
        admin,
        {"types": [{"slug": kind, "label": label, "description": "새 설명"}]},
        dry_run="false",
    )
    assert done.status_code == 200 and done.json()["applied"] is True, done.text


def test_스냅샷_복원은_미리_본_지문을_받는다(client: TestClient, admin: Signed) -> None:
    label = f"설비 {_hex()}"
    kind = _make_type(client, admin, label=label)
    applied = _import(
        client,
        admin,
        {"types": [{"slug": kind, "label": label, "description": "처음"}]},
        dry_run="false",
    )
    assert applied.status_code == 200, applied.text
    snapshot = applied.json()["snapshot_id"]
    path = f"/api/ontology/snapshots/{snapshot}/restore"
    plan = client.post(path, params={"dry_run": "true"}, headers=admin.headers).json()
    assert plan["fingerprint"], plan
    refused = client.post(path, params={"expected_fingerprint": BOGUS}, headers=admin.headers)
    assert refused.status_code == 409 and _code(refused).endswith("ONTOLOGY-0095"), (
        refused.text
    )
    done = client.post(
        path, params={"expected_fingerprint": plan["fingerprint"]}, headers=admin.headers
    )
    assert done.status_code == 200 and done.json()["applied"] is True, done.text


def test_지문은_상한을_넘은_이상_표시를_보지_않는다() -> None:
    """셈이 상한을 넘기만 해도(「19,990개」 → 「20,000개 이상」) 미리 본 지문과 달라 적용이
    막히면 안 된다."""
    from app.modules.ontology import importer, planmark

    def plan(shown: str) -> importer.Plan:
        out = importer.Plan()
        out.changes.append(importer.Change("property", "log.seen", "update", ["required"]))
        out.warnings.append(
            f"속성 log.seen: 필수로 바꿉니다. 지금 값이 있는 객체는 {shown}입니다"
        )
        return out

    assert planmark.fingerprint(plan("19,990개")) == planmark.fingerprint(
        plan("20,000개 이상")
    )


def test_잃는_값의_경고_문구가_바뀌면_지문이_수를_놓친다() -> None:
    """`planmark._LOSSES` 는 경고 문구를 본다 — 문구를 바꾸면 여기가 떨어져야 한다."""
    from app.modules.ontology import planmark, retype

    assert planmark.losses("속성 a.b: 저장값 3개 변환 · 0개 그대로 · 7개 비움") == [7]
    assert planmark.losses("a.b: 필수 속성인데 값을 비우는 객체가 4개입니다") == [4]
    for said in retype._LOSSY.values():
        assert planmark.losses(f"a.b: {said} 5개.") == [5], said
    assert planmark.losses("a.b: 저장값 3개 변환 · 0개 비움") == []


def test_묶음의_지문은_정의가_잃는_값의_수를_본다() -> None:
    from app.modules.bundles import services as bundle_services
    from app.modules.ontology import importer

    def outcome(cleared: int, converted: int) -> bundle_services.Outcome:
        planned = importer.Plan()
        planned.changes.append(
            importer.Change("property", "log.seen", "update", ["data_type"])
        )
        planned.warnings.append(
            f"속성 log.seen: 종류를 글 → 날짜(으)로 바꿉니다 — 저장값 {converted}개 변환 · "
            f"0개 그대로 · {cleared}개 비움."
        )
        return bundle_services.Outcome(ontology=planned)

    same = bundle_services.fingerprint(outcome(1, 3))
    assert bundle_services.fingerprint(outcome(1, 300)) == same, "변환 수는 안 본다"
    assert bundle_services.fingerprint(outcome(12_000, 3)) != same, "비우는 수는 본다"
    assert bundle_services.fingerprint(outcome(0, 3)) == bundle_services.fingerprint(
        outcome(0, 30)
    )


def test_묶음_작업의_적용은_계획_뒤_잃는_값이_늘면_막힌다(
    client: TestClient, admin: Signed
) -> None:
    label = f"기록 {_hex()}"
    kind = _make_type(client, admin, label=label)
    _make_property(client, admin, kind, key="seen", label="본 날", data_type="text")
    _make_object(client, admin, kind, label="하나", properties={"seen": "2026-11-01 10:30"})
    made = client.post(
        "/api/bundles/import",
        json={"ontology": _seen_schema(kind, label)},
        headers=admin.headers,
    )
    assert made.status_code == 202, made.text
    planned = finish_job(client, admin, made.json())
    assert planned["status"] == "done" and planned["result"]["ok"] is True, planned
    _make_object(client, admin, kind, label="둘", properties={"seen": "2026-11-02 09:00"})
    applied = client.post(f"/api/tasks/{planned['id']}/apply", headers=admin.headers)
    assert applied.status_code == 202, applied.text
    done = finish_job(client, admin, applied.json())
    assert done["status"] == "failed" and "JOBS-0020" in str(done["error"]), done
