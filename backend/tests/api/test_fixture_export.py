"""SimEngBay 에 건넬 **조건 픽스처** — 우리 내보내기 코드가 실제로 쓰는 폴더.

받는 쪽은 시험을 **양쪽이 실제로 낸 파일**로 돌린다(SimEngBay `docs/해석-연동-계획.md`). 손으로
짠 JSON 은 우리 코드가 바뀌어도 그대로라, 어긋난 줄을 아무도 모른다. 그래서 픽스처는 이 시험이
만든다 — 평소에는 내용이 맞는지 보기만 하고, `COMPCORE_FIXTURE_OUT` 을 주면 그 자리에 폴더를
복사한다::

    COMPCORE_FIXTURE_OUT=../fixtures/simengbay \
        .venv/bin/pytest tests/api/test_fixture_export.py

물성은 MatNexus 의 **실제 줄**(`tests/fixtures/matnexus/*.json`, 2026-09-28 스냅샷)을 화면이
싣는 모양 그대로 싣는다 — 시험 환경은 MatNexus 에 닿지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import version as app_version
from app.config import get_settings
from tests.api.conftest import Signed
from tests.api.test_autopipe_check import service_token  # noqa: F401 — 픽스처

MATNEXUS = Path(__file__).parents[1] / "fixtures" / "matnexus"


@pytest.fixture(autouse=True)
def property_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """MatNexus 물성 사전(2026-09-29 스냅샷). 시험은 MatNexus 에 닿지 않는데, 사전이 없으면
    물성 줄에 표준 열쇠(`mechanical.youngs_modulus`)가 안 붙어 픽스처가 「탄성계수가 없다」 고
    말했다."""
    from app.shared.clients import matnexus

    table = json.loads((MATNEXUS / "property_keys.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(matnexus, "property_keys", lambda: table)


@pytest.fixture(autouse=True)
def export_root(tmp_path: Path) -> Iterator[Path]:
    """공유 폴더는 임시 폴더로 — 진짜 F: 드라이브에 쓰지 않는다."""
    settings = get_settings()
    before = settings.doe_export_root
    settings.doe_export_root = tmp_path / "공유"
    yield settings.doe_export_root
    settings.doe_export_root = before


def _material(code: str, bodies: list[str]) -> dict[str, Any]:
    """화면(`ConditionsPanel` 의 물성 담기)이 싣는 모양 그대로 — payload 통째로."""
    row = json.loads((MATNEXUS / f"{code}.json").read_text(encoding="utf-8"))
    return {
        "apply_to": bodies,
        "ref": {
            "source": "matnexus",
            "material_id": row["id"],
            "code": row["code"],
            "name": row["name"],
            "fetched_at": "2026-09-28T00:00:00Z",
        },
        "payload": row["payload"],
    }


def _face(name: str, select: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "entity": "face", "select": {"what": "faces", **select}}


#: ① **바디 둘 · 재료 둘** — 강판(SECC) 위에 알루미늄 블록(Al5052)을 본딩. 판 두께를 훑는다.
#: 받는 쪽이 「어느 Mechanical 바디가 어느 파트인가」 를 부피 · 무게중심으로 짝지을 자리.
TWO_BODIES: dict[str, Any] = {
    "name": "조건_두바디_두재료",
    "recipe": {
        "params": {"두께": 5.0},
        "nodes": [
            {
                "id": "받침판",
                "op": "box",
                "length": 100,
                "width": 60,
                "height": "=두께",
                "align": ["center", "center", "min"],
            },
            {
                "id": "블록",
                "op": "box",
                "length": 40,
                "width": 40,
                "height": 20,
                "at": [0, 0, "=두께"],
                "align": ["center", "center", "min"],
            },
            {"id": "조립", "op": "group", "targets": ["받침판", "블록"]},
        ],
    },
    "factors": [{"name": "두께", "mode": "list", "values": [5, 8]}],
    "conditions": {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            # **바디와 방향으로** 고른다 — 좌표가 없어 두께를 훑어도 헛집지 않는다. 2026-10-02
            # 까지는 「+Z 평면 중 (40, 25, 5) 의 면」 이었는데 near 가 순서만 정해 판 윗면과
            # 블록 윗면을 둘 다 집었다(SimEngBay 가 받고 알려 줬다).
            _face("바닥", {"body": "받침판", "normal": [0, 0, -1]}),
            _face("블록 윗면", {"body": "블록", "normal": [0, 0, 1]}),
            _face("판 윗면", {"body": "받침판", "normal": [0, 0, 1]}),
            _face("블록 아랫면", {"body": "블록", "normal": [0, 0, -1]}),
        ],
        "materials": [
            _material("M-000138", ["받침판"]),
            _material("M-000158", ["블록"]),
        ],
        "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}],
        "loads": [
            {
                "name": "누름",
                "type": "pressure",
                "on": "블록 윗면",
                "magnitude": 1.5,
                "direction": "normal",
            }
        ],
        "contacts": [
            {
                "name": "블록-판",
                "type": "bonded",
                "source": "블록 아랫면",
                "target": "판 윗면",
            }
        ],
        "mesh_hints": [{"on": "전체", "element_size": 4, "order": "quadratic"}],
        "analysis": {"type": "static"},
    },
}

#: ② **SI 로 내보내기 · 원통면** — 구멍에 원통 지지(접선은 풀어 돈다) · 베어링 하중, 모달.
#: 값은 mm · N · t 로 적었고 점 파일에는 SI 로 옮겨져 나간다.
HOLE_SI: dict[str, Any] = {
    "name": "조건_원통_SI",
    "recipe": {
        "params": {"지름": 12.0},
        "nodes": [
            {
                "id": "판",
                "op": "box",
                "length": 80,
                "width": 50,
                "height": 10,
                "align": ["min", "center", "min"],
            },
            {"id": "구멍", "op": "hole", "target": "판", "at": [[20, 0]], "diameter": "=지름"},
        ],
    },
    "factors": [{"name": "지름", "mode": "list", "values": [10, 12]}],
    "conditions": {
        "units": {"system": "si"},
        "named_selections": [
            _face("구멍면", {"kind": "cylinder", "near": [20, 0, 5]}),
            _face("끝면", {"kind": "plane", "normal": [1, 0, 0], "near": [80, 0, 5]}),
        ],
        "materials": [_material("M-000158", ["전체"])],
        "constraints": [
            {
                "name": "핀",
                "type": "cylindrical",
                "on": "구멍면",
                "tangential": "free",
            }
        ],
        "loads": [
            {
                "name": "끝 누름",
                "type": "force",
                "on": "끝면",
                "magnitude": 200,
                "direction": [0, 0, -1],
            },
            {
                "name": "핀 하중",
                "type": "bearing",
                "on": "구멍면",
                "magnitude": 500,
                "direction": [1, 0, 0],
            },
        ],
        # 계가 바뀌면 숫자가 바뀌는 값 — 2 mm 가 점 파일에는 0.002 m 로 나간다.
        "mesh_hints": [{"on": "구멍면", "element_size": 2}],
        "analysis": {"type": "modal", "modes": 8, "frequency_range": [0, 5000]},
    },
}


#: ③ **재료 훑기** — 형상은 그대로, 블록의 재료만 Al5052 ↔ SECC 로 바꿔 끼운다. 두 점이 한
#: 형상(`shapes/<지문>.step`)을 나눠 쓰고, 점 파일의 `conditions.materials` 만 다르다.
MATERIAL_SWEEP: dict[str, Any] = {
    "name": "조건_재료훑기",
    "recipe": TWO_BODIES["recipe"],
    "factors": [
        {
            "name": "블록 재료",
            "mode": "material",
            "bodies": ["블록"],
            "values": ["AL5052H32DEMO_-_-", "SECC-EXAD87-DP_선언물성_0.8"],
        }
    ],
    "conditions": TWO_BODIES["conditions"],
}


#: ④ **조건을 훑는다** — 접촉 종류(본딩 ↔ 마찰)와 블록 탄성계수 배율(0.9 · 1.1)의 조합. 하중은
#: 인자가 아닌 도면 변수(`=압력`)를, 모드 수는 정수 칸의 식(`=모드수`)을 부른다.
CONDITION_SWEEP: dict[str, Any] = {
    "name": "조건_조건훑기",
    "recipe": {
        **TWO_BODIES["recipe"],
        "params": {**TWO_BODIES["recipe"]["params"], "압력": 1.5, "모드수": 10},
    },
    "factors": [
        {
            "name": "접촉 종류",
            "mode": "choice",
            "target": {"group": "contacts", "item": "블록-판", "field": "type"},
            "values": ["bonded", "frictional"],
        },
        {
            "name": "블록 탄성계수 배율",
            "mode": "scale",
            "bodies": ["블록"],
            "property": "탄성계수",
            "values": [0.9, 1.1],
        },
    ],
    "conditions": {
        **TWO_BODIES["conditions"],
        "loads": [{**TWO_BODIES["conditions"]["loads"][0], "magnitude": "=압력"}],
        # 마찰로 바꿔 볼 것이므로 마찰계수를 미리 적어 둔다(본딩에서는 쓰이지 않는다).
        "contacts": [{**TWO_BODIES["conditions"]["contacts"][0], "friction": 0.2}],
        "analysis": {"type": "modal", "modes": "=모드수"},
    },
}


#: 저장소에 올려 SimEngBay 와 맞춘 픽스처.
COMMITTED = Path(__file__).parents[3] / "fixtures" / "simengbay"


def _same_places(folder: Path, name: str | None = None) -> None:
    """**저장소의 픽스처와 같은 면을 집나** — 점 파일의 영역 지문 · 바디 · 못 푼 이름. 이
    시험은 내용만 보고 저장소의 것과 견주지 않아, 선택 규칙의 거리를 바꾼 것이 「위판 윗면」
    을 고리 면으로 바꾼 채 v0.31.0 으로 나갔다(2026-11-25 발견). 폴더 전체를 견주지는 않는다 —
    스터디 id · 생성일 · STEP 머리글은 돌릴 때마다 다르다. 일부러 바꾸면 픽스처를 다시 뽑아
    함께 올린다."""
    kept = COMMITTED / (name or folder.name.rsplit("-", 1)[0])
    if not kept.is_dir() or os.environ.get("COMPCORE_FIXTURE_OUT"):
        return
    for now in sorted((folder / "points").glob("p*.json")):
        was = kept / "points" / now.name
        if not was.exists():
            continue
        a, b = json.loads(was.read_text("utf-8")), json.loads(now.read_text("utf-8"))
        for key in ("regions", "bodies", "unresolved"):
            assert a.get(key) == b.get(key), (
                f"{kept.name}/{now.name} 의 {key} 가 픽스처와 다르다"
            )


def _export(client: TestClient, member: Signed, root: Path, study: dict[str, Any]) -> Path:
    made = client.post("/api/doe", json=study, headers=member.headers)
    assert made.status_code == 201, made.text
    done = client.post(f"/api/doe/{made.json()['id']}/export", headers=member.headers)
    assert done.status_code in (200, 201, 202), done.text
    prefix = study["name"].replace(" ", "_")
    folder = next(one for one in root.iterdir() if one.name.startswith(prefix))
    _same_places(folder)
    return folder


def _points(folder: Path) -> list[dict[str, Any]]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((folder / "points").glob("p*.json"))
    ]


#: ⑤ **측면 가진 · 조화 응답** — 강판 위의 알루미늄 기둥 끝을 X 로 흔든다. 기둥 높이를 훑으면
#: 첫 굽힘 모드(외팔보 어림 80 → 약 1290 Hz, 100 → 약 830 Hz)가 200 ~ 2000 Hz 창 안에서
#: 움직인다 — 블록 윗면 Z 압력(29 ~ 31 kHz, 준정적)으로는 못 보던 공진 증폭이 보인다
#: (SimEngBay 의 부탁, 2026-10-02). 기둥 끝 꼭짓점을 「측정점」 점 그룹으로 싣는다.
LATERAL: dict[str, Any] = {
    "name": "조건_측면가진",
    "recipe": {
        "params": {"기둥_높이": 100.0},
        "nodes": [
            {"id": "받침판", "op": "box", "length": 80, "width": 80, "height": 10,
             "align": ["center", "center", "min"]},
            {"id": "기둥", "op": "box", "length": 10, "width": 10, "height": "=기둥_높이",
             "at": [0, 0, 10], "align": ["center", "center", "min"]},
            {"id": "조립", "op": "group", "targets": ["받침판", "기둥"]},
            # 닿는 자리를 새긴다 — 본딩 접촉의 두 면이 넓이 · 자리까지 같아진다.
            {"id": "새김", "op": "imprint", "target": "조립"},
        ],
    },
    "factors": [{"name": "기둥_높이", "mode": "list", "values": [80, 100]}],
    "conditions": {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("바닥", {"body": "받침판", "normal": [0, 0, -1]}),
            _face("기둥 끝", {"body": "기둥", "normal": [0, 0, 1]}),
            _face("접합 판쪽", {"tag": "받침판/기둥"}),
            _face("접합 기둥쪽", {"tag": "기둥/받침판"}),
            {"name": "측정점", "entity": "vertex",
             "select": {"what": "vertices", "of_face": {"body": "기둥", "normal": [0, 0, 1]},
                        "near": [5, 5, "=10 + 기둥_높이"], "limit": 1}},
        ],
        "materials": [
            _material("M-000138", ["받침판"]),
            _material("M-000158", ["기둥"]),
        ],
        "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}],
        "loads": [
            {"name": "측면 가진", "type": "force", "on": "기둥 끝", "magnitude": 10,
             "direction": [1, 0, 0]}
        ],
        "contacts": [
            {"name": "기둥-판", "type": "bonded", "source": "접합 기둥쪽",
             "target": "접합 판쪽"}
        ],
        "mesh_hints": [{"on": "전체", "element_size": 2, "order": "quadratic"}],
        "analysis": {
            "type": "harmonic",
            "frequency_range": [200, 2000],
            "method": "mode_superposition",
            "modes": 6,
            "solution_intervals": 90,
            "damping_ratio": 0.02,
        },
    },
}  # fmt: skip


def test_측면_가진_픽스처_공진이_창_안에서_움직인다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, LATERAL)
    points = _points(folder)
    assert [point["point"]["params"]["기둥_높이"] for point in points] == [80, 100]
    for point in points:
        height = point["point"]["params"]["기둥_높이"]
        assert point["unresolved"] == []
        regions = point["regions"]
        # 측정점 — 기둥 끝 꼭짓점 하나, 점 지문은 자리(`point`)뿐이다.
        assert regions["측정점"] == [{"point": [5.0, 5.0, 10.0 + height], "body": "기둥"}]
        # 새긴 접합면 — 양쪽이 같은 넓이 · 자리, 법선만 반대.
        (plate,) = regions["접합 판쪽"]
        (post,) = regions["접합 기둥쪽"]
        assert plate["area"] == post["area"] == pytest.approx(100)
        assert plate["centroid"] == post["centroid"] == [0.0, 0.0, 10.0]
        assert (plate["normal"], post["normal"]) == ([0.0, 0.0, 1.0], [0.0, 0.0, -1.0])
        conditions = point["conditions"]
        assert conditions["loads"][0]["direction"] == [1, 0, 0]
        assert conditions["analysis"]["type"] == "harmonic"
        assert conditions["analysis"]["frequency_range"] == [200, 2000]
        bodies = {one["name"]: one for one in point["bodies"]}
        assert bodies["기둥"]["volume"] == pytest.approx(100 * height)
        # 점검 기준이 점 파일에도 — 받는 쪽이 `contact_gap` 을 형상 맞춤 허용오차로 쓴다
        # (점 파일 하나로 닫히게, SimEngBay 의 부탁).
        assert point["checks"]["contact_gap"] == 0.001
        assert point["checks"] == json.loads((folder / "study.json").read_text())["checks"]

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


#: ⑤-1 **설계 하나** — 「측면 가진」 과 같은 형상 · 조건에서 인자만 비웠다(`factors: []`,
#: 화면의 「해석용으로 내보내기」). 지금 도면 그대로(기둥 높이 100) 설계점 하나 — 폴더 계약은
#: DOE 와 같다. 받는 쪽이 `[]` 를 「인자가 없다는 선언」 으로 읽고 manifest 의 다른 열을 변수로
#: 짐작하지 않는지 보는 자리(SimEngBay 의 부탁, 2026-10-04).
SINGLE: dict[str, Any] = {**LATERAL, "name": "설계하나_측면가진", "factors": []}


def test_설계_하나_픽스처_인자가_없어도_같은_폴더다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, SINGLE)
    spec = json.loads((folder / "study.json").read_text(encoding="utf-8"))
    assert spec["factors"] == []
    assert (spec["method"], spec["samples"]) == ("factorial", 1)
    (point,) = _points(folder)
    assert point["point"]["number"] == 1 and point["point"]["params"] == {}
    assert point["point"]["step_file"] == "points/p0001.step"
    # 어느 CompCore 가 썼나 — 폴더 한 장과 점 파일이 같은 값을 든다.
    assert spec["compcore_version"] == point["compcore_version"] == app_version.current()
    assert (folder / "points" / "p0001.step").exists()
    assert point["unresolved"] == []
    # 도면의 값 그대로 — 기둥 높이 100.
    assert point["regions"]["측정점"] == [{"point": [5.0, 5.0, 110.0], "body": "기둥"}]
    bodies = {one["name"]: one for one in point["bodies"]}
    assert bodies["기둥"]["volume"] == pytest.approx(10000)
    assert point["conditions"]["analysis"]["type"] == "harmonic"
    # 표에는 변수 열이 없다 — 되짚는 열쇠 · 파일 · 사유뿐.
    header, row = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()
    assert header.split(",") == [
        "point", "status", "step_file", "point_file",
        "unresolved", "interference", "warnings", "error",
    ]  # fmt: skip
    assert row.startswith("1,ok,points/p0001.step,points/p0001.json")

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


def _keep(folder: Path) -> None:
    """`COMPCORE_FIXTURE_OUT` 이 있으면 그 자리에 폴더를 복사한다(스터디 id 는 뗀다)."""
    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


#: ⑤-2 **사인 스윕 · 기저 가진** — 「측면 가진」 의 기둥을 이번에는 **바닥째** X 로 흔든다.
#: 고정 지지 + 가속도 하중 1 g(9806.65 mm/s²) = 지지부 기준 상대 응답, 진폭은 주파수마다
#: 배율(100 Hz 0.5 → 800 Hz 1 → 2000 Hz 1, 사이는 선형). 위상은 비워 두어 0 으로 나간다. 진동
#: 시험 규격의 사인 스윕을 옮기는 꼴(2026-11-17, 가진 프로파일).
SINE_SWEEP: dict[str, Any] = {
    **LATERAL,
    "name": "조건_사인스윕",
    "conditions": {
        **LATERAL["conditions"],
        "loads": [
            {"name": "X 사인 스윕", "type": "acceleration", "magnitude": 9806.65,
             "direction": [1, 0, 0], "frequency_table": [[100, 0.5], [800, 1], [2000, 1]]}
        ],
    },
}  # fmt: skip


def test_사인_스윕_픽스처_배율_표와_위상이_실린다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, SINE_SWEEP)
    for point in _points(folder):
        conditions = point["conditions"]
        (load,) = conditions["loads"]
        assert load["type"] == "acceleration" and load["unit"] == "mm/s^2"
        assert load["magnitude"] == 9806.65
        assert load["frequency_table"] == [[100, 0.5], [800, 1], [2000, 1]]
        assert load["phase"] == 0.0, "조화 응답이면 비운 위상을 0 으로 채운다"
        assert conditions["analysis"]["type"] == "harmonic"
        assert conditions["analysis"]["frequency_range"] == [200, 2000]
        assert [one["type"] for one in conditions["constraints"]] == ["fixed_support"]
    _keep(folder)


#: ⑤-3 **랜덤 진동 · 가속도 PSD** — 같은 기둥의 바닥(고정 지지 전부)을 X 로 IEC 60068-2-64 꼴
#: 프로파일로 흔든다: 20 Hz 0.01 → 80 Hz 0.04(오르막) · 350 Hz 까지 평평 · 2000 Hz
#: 0.007(내리막, 기울기 정확히 -1). Grms 6.06 g. 모드 6, 감쇠비 0.02(2026-11-17, 가진
#: 프로파일).
RANDOM_PSD: dict[str, Any] = {
    **LATERAL,
    "name": "조건_랜덤진동",
    "conditions": {
        **LATERAL["conditions"],
        "loads": [
            {"name": "X 랜덤", "type": "psd_acceleration", "direction": [1, 0, 0],
             "psd_table": [[20, 0.01], [80, 0.04], [350, 0.04], [2000, 0.007]]}
        ],
        "analysis": {"type": "random", "modes": 6, "damping_ratio": 0.02},
    },
}  # fmt: skip


def test_랜덤_진동_픽스처_PSD_는_g2_Hz_로_실효값과_함께(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, RANDOM_PSD)
    for point in _points(folder):
        conditions = point["conditions"]
        (load,) = conditions["loads"]
        assert load["type"] == "psd_acceleration"
        assert load["unit"] == "g^2/Hz" and load["on"] == ""
        assert load["psd_table"] == [[20, 0.01], [80, 0.04], [350, 0.04], [2000, 0.007]]
        assert load["grms"] == pytest.approx(6.0582, abs=1e-3)
        analysis = conditions["analysis"]
        assert analysis == {
            "type": "random",
            "modes": 6,
            "frequency_range": None,
            "prestressed": False,
            "damping_ratio": 0.02,
            "solver": "program_controlled",
        }
    _keep(folder)


#: ⑥ **전단을 받는 이음 — 마찰이 할 일이 있는 자리.** 강판(SECC) 위에 알루미늄 판(Al5052)을
#: 40 mm 겹쳐 놓고(겹침 이음), 겹친 자리를 위에서 누른 채(클램프 압력 P, 40 x 20 자리) 위판
#: 끝을 X 로 당긴다(변위 제어 — 미끄러져도 강체 운동이 아니다). 지금까지의 픽스처는 이음이
#: 압축만 받아 마찰이 할 일이 없었고, 두 솔버가 「마찰은 차이 없음」 에 동의할 뿐이었다
#: (SimEngBay, 2026-10-03). 여기서는 전단이 이음을 지나므로 본딩 · 마찰(붙음) · 마찰(미끄러짐)
#: 이 서로 다른 답을 내고, 미끄러지는 한계가 손셈 μ · N(N = P · 800 mm²)이다.
SHEAR_JOINT: dict[str, Any] = {
    "name": "조건_전단이음",
    "method": "table",
    "recipe": {
        "params": {"당김": 0.04, "클램프": 12.5, "마찰계수": 0.15},
        "nodes": [
            {"id": "아래판", "op": "box", "length": 100, "width": 25, "height": 5,
             "align": ["min", "center", "min"]},
            {"id": "위판_원형", "op": "box", "length": 100, "width": 25, "height": 5,
             "at": [60, 0, 5], "align": ["min", "center", "min"]},
            # 클램프가 누르는 자리 — 겹친 자리 위 40 x 20. 판 폭(25)보다 좁게 둬 면의
            # 테두리와 겹치지 않는다.
            {"id": "위판", "op": "divide_face", "target": "위판_원형",
             "on": {"normal": [0, 0, 1]}, "shape": "rect", "size": [40, 20], "at": [80, 0, 10],
             "tag": "클램프"},
            {"id": "조립", "op": "group", "targets": ["아래판", "위판"]},
            # 닿는 자리를 새긴다 — 이음의 두 면이 넓이 · 자리까지 같다.
            {"id": "새김", "op": "imprint", "target": "조립"},
        ],
    },
    "factors": [
        {"name": "접촉 종류", "mode": "choice",
         "target": {"group": "contacts", "item": "이음", "field": "type"},
         "values": ["bonded", "frictional"]},
    ],
    # 표로 준다 — 본딩에는 마찰계수가 뜻이 없어 격자로 짜면 같은 점이 둘 생긴다.
    "table": [
        {"접촉 종류": "bonded", "마찰계수": 0.15, "클램프": 12.5},
        {"접촉 종류": "frictional", "마찰계수": 0.15, "클램프": 12.5},  # μN 1.5 kN — 미끄러짐
        {"접촉 종류": "frictional", "마찰계수": 0.6, "클램프": 12.5},  # μN 6 kN — 붙어 있다
        {"접촉 종류": "frictional", "마찰계수": 0.3, "클램프": 25},  # μN 6 kN — 셋째와 같아야
    ],
    "measures": [
        {"name": "접합_넓이", "kind": "region_area", "region": "접합 위판쪽"},
        {"name": "클램프_넓이", "kind": "region_area", "region": "클램프면"},
    ],
    "conditions": {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("고정단", {"body": "아래판", "normal": [-1, 0, 0]}),
            _face("바닥", {"body": "아래판", "normal": [0, 0, -1]}),
            _face("당기는 끝", {"body": "위판", "normal": [1, 0, 0]}),
            _face("클램프면", {"tag": "클램프"}),
            _face("접합 아래판쪽", {"tag": "아래판/위판"}),
            _face("접합 위판쪽", {"tag": "위판/아래판"}),
            # 미끄럼을 읽는 점 둘 — **같은 자리, 다른 바디**(이음 입구의 모서리). 두 점의 X
            # 변위 차가 곧 이음의 미끄럼이다.
            {"name": "이음 입구 위판", "entity": "vertex",
             "select": {"what": "vertices", "of_face": {"body": "위판", "normal": [0, 0, -1]},
                        "near": [60, 12.5, 5], "limit": 1}},
            {"name": "이음 입구 아래판", "entity": "vertex",
             "select": {"what": "vertices", "of_face": {"body": "아래판", "normal": [0, 0, 1]},
                        "near": [60, 12.5, 5], "limit": 1}},
        ],
        "materials": [
            _material("M-000138", ["아래판"]),
            _material("M-000158", ["위판"]),
        ],
        "constraints": [
            {"name": "고정단 고정", "type": "fixed_support", "on": "고정단"},
            # 아래판은 평평한 바닥에 놓여 있다 — 클램프 압력을 바닥이 받는다(없으면 외팔보).
            {"name": "바닥 받침", "type": "frictionless", "on": "바닥"},
            {"name": "당김", "type": "displacement", "on": "당기는 끝", "cs": "global",
             "x": "=당김", "y": 0, "z": 0},
        ],
        "loads": [
            {"name": "클램프", "type": "pressure", "on": "클램프면", "magnitude": "=클램프",
             "direction": "normal"}
        ],
        "contacts": [
            {"name": "이음", "type": "bonded", "source": "접합 위판쪽",
             "target": "접합 아래판쪽", "friction": "=마찰계수"}
        ],
        "mesh_hints": [
            {"on": "전체", "element_size": 2.5, "order": "quadratic"},
            {"on": "접합 위판쪽", "element_size": 1.25},
        ],
        "analysis": {"type": "static"},
    },
}  # fmt: skip


#: ⑦ **강체 지그 · 쉘 브래킷 · 해석 제외** — 파트별 설정(`body_settings`, 2026-10-04)을 받는
#: 쪽이 읽는지 보는 자리. 강체 지그블록 위에 판금 ㄱ자 브래킷(쉘)을 본딩하고, 브래킷의 세운
#: 다리 바깥면을 누른다. 지그블록 옆의 명판은 형상에만 있고 해석에서 뺀다. 두께를 훑으면 끝
#: 처짐이 1/t³ 로 줄어야 한다(2 → 3 mm 에 3.375 배) — 손셈이 쉬운 외팔 판이다.
RIGID_SHELL: dict[str, Any] = {
    "name": "조건_강체지그_쉘브래킷",
    "recipe": {
        "params": {"두께": 2.0, "압력": 0.05},
        "nodes": [
            {"id": "지그블록", "op": "box", "length": 80, "width": 40, "height": 20,
             "align": ["min", "center", "min"]},
            # 옆에서 본 꺾은선 — 지그블록 윗면(z 20)에 눕힌 다리 x 10 ~ 50, x 50 에서 위로
            # 70 까지. 두께는 꺾은선 안쪽(`right`): 눕힌 다리는 z 20 ~ 20+t, 세운 다리는
            # x 50-t ~ 50.
            {"id": "브래킷", "op": "sheet_metal", "thickness": "=두께", "width": 30,
             "path": [[10, 20], [50, 20], [50, 70]], "bend_radius": 4, "side": "right"},
            {"id": "명판", "op": "box", "length": 30, "width": 1, "height": 10,
             "at": [60, -20, 5], "align": ["min", "max", "min"]},
            {"id": "조립", "op": "group", "targets": ["지그블록", "브래킷", "명판"]},
        ],
    },
    "factors": [{"name": "두께", "mode": "list", "values": [2, 3]}],
    "conditions": {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("블록 바닥", {"body": "지그블록", "normal": [0, 0, -1]}),
            _face("블록 윗면", {"body": "지그블록", "normal": [0, 0, 1]}),
            _face("브래킷 바닥", {"body": "브래킷", "normal": [0, 0, -1]}),
            _face("하중면", {"body": "브래킷", "normal": [1, 0, 0]}),
            # 두께 쪽 면(눕힌 다리 앞끝 x 10) — 중간면에서는 모서리가 된다(`mid` 의 edge).
            _face("브래킷 앞끝",
                  {"body": "브래킷", "normal": [-1, 0, 0], "near": [10, 0, 21]}),
        ],
        "materials": [
            _material("M-000138", ["지그블록", "브래킷"]),
            # 해석에서 뺀 파트에도 물성은 붙어 있을 수 있다 — 받는 쪽은 그냥 버린다.
            _material("M-000158", ["명판"]),
        ],
        "constraints": [
            # 강체 면에는 고정 지지 · 원격 변위만 건다(받는 쪽 규칙) — 원격 변위로 여섯 성분.
            {"name": "블록 고정", "type": "remote_displacement", "on": "블록 바닥",
             "x": 0, "y": 0, "z": 0, "rx": 0, "ry": 0, "rz": 0, "behavior": "rigid"},
        ],
        "loads": [
            {"name": "누름", "type": "pressure", "on": "하중면", "magnitude": "=압력",
             "direction": "normal"}
        ],
        "contacts": [
            {"name": "브래킷 접합", "type": "bonded", "source": "브래킷 바닥",
             "target": "블록 윗면"}
        ],
        "body_settings": [
            {"name": "지그블록", "behavior": "rigid", "mesh": {"element_size": 10}},
            {"name": "브래킷", "representation": "shell",
             "mesh": {"element_size": "=두께", "order": "quadratic"}},
            {"name": "명판", "suppressed": True},
        ],
        "mesh_hints": [{"on": "전체", "element_size": 5, "defeature_size": 0.2}],
        "analysis": {"type": "static"},
    },
}  # fmt: skip


def test_강체_지그_쉘_브래킷_픽스처_파트별_설정이_실린다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, RIGID_SHELL)
    # 쉘 파트가 있으니 중간면은 고르지 않았어도 나간다 — 표에 `mid_file` 열이 선다.
    header = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert "mid_file" in header.split(",")
    points = _points(folder)
    assert [p["point"]["params"]["두께"] for p in points] == [2.0, 3.0]
    for point in points:
        thick = point["point"]["params"]["두께"]
        assert point["unresolved"] == []
        # 명판은 형상(STEP · bodies)에는 있다 — 해석에서만 뺀다.
        assert [one["name"] for one in point["bodies"]] == ["지그블록", "브래킷", "명판"]
        settings = {one["name"]: one for one in point["conditions"]["body_settings"]}
        assert settings["지그블록"]["behavior"] == "rigid"
        assert settings["지그블록"]["mesh"]["element_size"] == 10
        assert settings["브래킷"]["representation"] == "shell"
        assert settings["브래킷"]["mesh"]["element_size"] == pytest.approx(thick)
        assert settings["브래킷"]["mesh"]["order"] == "quadratic"
        assert settings["명판"]["suppressed"] is True
        # 쉘의 재료 — **쉘 파트만**(지그블록 · 명판은 안 만든다), 셸과 짝지을 무게중심 ·
        # 경계상자.
        mid = point["midsurface"]
        assert [one["name"] for one in mid["bodies"]] == ["브래킷"]
        bracket = mid["bodies"][0]
        assert bracket["thickness"] == pytest.approx(thick)
        assert len(bracket["centroid"]) == 3 and len(bracket["bbox"]) == 2
        assert "failed" not in mid
        assert (folder / mid["step_file"]).exists()
        assert point["length_units"]["midsurface"] == "mm"
        # STEP 의 이름 — 한글은 깨지므로 `step_product`(ASCII)를 싣는다. 중간면 셸도 그 이름.
        products = re.findall(
            r"PRODUCT\('([^']*)'",
            (folder / point["point"]["step_file"]).read_text(errors="replace"),
        )
        assert [one["step_product"] for one in point["bodies"]] == [
            "body_1",
            "body_2",
            "body_3",
        ]
        assert set(products) >= {"body_1", "body_2", "body_3"}
        assert bracket["step_product"] == "body_2"
        mid_products = re.findall(
            r"PRODUCT\('([^']*)'", (folder / mid["step_file"]).read_text(errors="replace")
        )
        assert "body_2" in mid_products
        regions = point["regions"]
        load = _only(regions, "하중면")
        assert load["body"] == "브래킷" and load["normal"] == [1.0, 0.0, 0.0]
        # 바깥면의 곧은 자리 — 꺾은선(x 50)이 바깥 면이라 안쪽 R4 + t 로 돌아 z 24+t 부터 70
        # 까지, 폭 30.
        assert load["area"] == pytest.approx(30 * (70 - 24 - thick))
        assert _only(regions, "브래킷 바닥")["body"] == "브래킷"
        assert _only(regions, "블록 바닥")["area"] == pytest.approx(3200)
        # 쉘 파트의 영역은 **중간면 기준으로도** — 겉면은 중간면의 면(원래 겉면의 바깥 법선),
        # 두께 쪽 면은 중간면의 모서리. 쉘이 아닌 파트에는 붙지 않는다.
        (face,) = load["mid"]
        assert face["face"]["area"] == pytest.approx(load["area"])
        assert face["face"]["normal"] == [1.0, 0.0, 0.0]
        assert face["face"]["centroid"][0] == pytest.approx(50 - thick / 2)
        (edge,) = _only(regions, "브래킷 앞끝")["mid"]
        assert edge["edge"]["length"] == pytest.approx(30)
        assert edge["edge"]["midpoint"] == pytest.approx([10.0, 0.0, 20 + thick / 2])
        assert "mid" not in _only(regions, "블록 바닥")

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


def _only(regions: dict[str, Any], name: str) -> dict[str, Any]:
    """그 그룹에 든 **하나** — 둘이면 짝이 어긋난 것이다."""
    (one,) = regions[name]
    return one  # type: ignore[no-any-return]


def test_전단_이음_픽스처_마찰이_할_일이_있다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, SHEAR_JOINT)
    points = _points(folder)
    rows = [
        (p["point"]["params"]["접촉 종류"], p["point"]["params"]["마찰계수"],
         p["point"]["params"]["클램프"])
        for p in points
    ]  # fmt: skip
    assert rows == [
        ("bonded", 0.15, 12.5),
        ("frictional", 0.15, 12.5),
        ("frictional", 0.6, 12.5),
        ("frictional", 0.3, 25),
    ]
    # 형상은 하나 — 네 점이 `shapes/` 의 STEP 한 벌을 나눠 쓴다(조건만 다르다).
    assert len({p["point"]["step_file"] for p in points}) == 1
    assert points[0]["point"]["step_file"].startswith("shapes/")
    for point in points:
        assert point["unresolved"] == []
        regions = point["regions"]
        assert _only(regions, "고정단")["area"] == pytest.approx(125)
        assert _only(regions, "고정단")["centroid"] == [0.0, 0.0, 2.5]
        assert _only(regions, "당기는 끝")["area"] == pytest.approx(125)
        assert _only(regions, "당기는 끝")["centroid"] == [160.0, 0.0, 7.5]
        assert _only(regions, "바닥")["area"] == pytest.approx(2500)
        assert _only(regions, "바닥")["normal"] == [0.0, 0.0, -1.0]
        clamp = _only(regions, "클램프면")
        assert clamp["area"] == pytest.approx(800) and clamp["centroid"] == [80.0, 0.0, 10.0]
        assert clamp["body"] == "위판"
        lower, upper = _only(regions, "접합 아래판쪽"), _only(regions, "접합 위판쪽")
        assert lower["area"] == upper["area"] == pytest.approx(1000)
        assert lower["centroid"] == upper["centroid"] == [80.0, 0.0, 5.0]
        assert (lower["normal"], upper["normal"]) == ([0.0, 0.0, 1.0], [0.0, 0.0, -1.0])
        assert (lower["body"], upper["body"]) == ("아래판", "위판")
        # 미끄럼을 읽는 점 — 같은 자리, 바디로 가른다.
        assert regions["이음 입구 위판"] == [{"point": [60.0, 12.5, 5.0], "body": "위판"}]
        assert regions["이음 입구 아래판"] == [{"point": [60.0, 12.5, 5.0], "body": "아래판"}]
        params = point["point"]["params"]
        conditions = point["conditions"]
        joint = conditions["contacts"][0]
        assert joint["type"] == params["접촉 종류"]
        assert joint["friction"] == pytest.approx(params["마찰계수"])
        assert conditions["loads"][0]["magnitude"] == pytest.approx(params["클램프"])
        pull = next(c for c in conditions["constraints"] if c["type"] == "displacement")
        assert pull["x"] == pytest.approx(0.04) and pull["y"] == 0 and pull["z"] == 0
        assert conditions["analysis"]["type"] == "static"
        assert point["measures"]["접합_넓이"] == pytest.approx(1000)
        assert point["measures"]["클램프_넓이"] == pytest.approx(800)
    # 받는 쪽은 `study.json` 의 factors 를 「바꾼 변수」 의 정본으로 읽는다(SimEngBay v0.2.0).
    spec = json.loads((folder / "study.json").read_text(encoding="utf-8"))
    declared = {one["name"]: one for one in spec["factors"]}
    assert set(declared) == {"접촉 종류", "마찰계수", "클램프"}
    assert declared["마찰계수"]["values"] == [0.15, 0.3, 0.6]
    header = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert {"접촉 종류", "마찰계수", "클램프", "접합_넓이"} <= set(header.split(","))

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


#: ⑧ **볼트 예압** — 알루미늄 판 두 장을 M8 강 볼트 하나로 체결한다(SimEngBay v0.20.0 이
#: CalculiX 로 예압을 걸게 되어 회귀 시험에 둘 폴더를 부탁했다, 2026-10-26). 볼트는 위판의 여유
#: 구멍(9)을 지나 아래판의 구멍(8)에 물린다 — 나사산은 그리지 않고 물린 자리를 본딩으로.
#: 판끼리 · 머리와 위판이 닿는 자리, 물린 자리를 새겨(`imprint`) 몸통이 「자유 몸통」(위판 안,
#: z 10 ~ 18)과 「물린 몸통」(아래판 안)으로 갈린다 — 예압은 자유 몸통의 원통면에 건다.
#:
#: 예압은 두 방식이고 단위(`unit`)가 가른다 — 힘 1000 N, 조임량 0.0025 mm. 그 뒤 위판을 600 N
#: 으로 끌어올린다: 「체결 → 길이 고정 → 다른 하중」 차례면 볼트 힘이 예압보다 조금 는다.
BOLT_PRETENSION: dict[str, Any] = {
    "name": "조건_볼트예압_정적",
    "method": "table",
    "recipe": {
        "params": {"예압": 1000.0},
        "nodes": [
            {"id": "아래판_원형", "op": "box", "length": 60, "width": 40, "height": 10,
             "align": ["center", "center", "min"]},
            {"id": "아래판", "op": "hole", "target": "아래판_원형", "at": [[0, 0]],
             "diameter": 8},
            {"id": "위판_원형", "op": "box", "length": 60, "width": 40, "height": 8,
             "at": [0, 0, 10], "align": ["center", "center", "min"]},
            {"id": "위판", "op": "hole", "target": "위판_원형", "at": [[0, 0]], "diameter": 9},
            # 머리가 위판 윗면(z 18)에 앉고 몸통 18 이 아래판 바닥까지 내려간다.
            {"id": "볼트", "op": "bolt", "at": [0, 0, 18], "nominal": 8, "length": 18,
             "head": "hex"},
            {"id": "조립", "op": "group", "targets": ["아래판", "위판", "볼트"]},
            {"id": "새김", "op": "imprint", "target": "조립"},
        ],
    },
    "factors": [
        {"name": "예압 방식", "mode": "choice",
         "target": {"group": "loads", "item": "볼트 예압", "field": "unit"},
         "values": ["N", "mm"]},
    ],
    # 표로 준다 — 방식마다 값의 뜻(힘 · 길이)이 달라 격자로 짜면 1000 mm 조임 같은 점이 생긴다.
    "table": [
        {"예압 방식": "N", "예압": 1000},
        {"예압 방식": "mm", "예압": 0.0025},
    ],
    "conditions": {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("바닥", {"body": "아래판", "normal": [0, 0, -1]}),
            # 위판 윗면 중 머리가 앉은 자리를 뺀 나머지(새김으로 갈렸다).
            _face("위판 윗면", {"body": "위판", "normal": [0, 0, 1], "near": [25, 0, 18]}),
            _face("자유 몸통", {"body": "볼트", "kind": "cylinder", "near": [4, 0, 14]}),
            _face("머리 밑", {"tag": "볼트/위판"}),
            _face("머리 자리", {"tag": "위판/볼트"}),
            _face("위판 밑", {"tag": "위판/아래판"}),
            _face("아래판 위", {"tag": "아래판/위판"}),
            _face("물린 몸통", {"tag": "볼트/아래판"}),
            _face("물린 구멍", {"tag": "아래판/볼트"}),
        ],
        "materials": [
            _material("M-000138", ["볼트"]),
            _material("M-000158", ["아래판", "위판"]),
        ],
        "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}],
        "loads": [
            {"name": "볼트 예압", "type": "bolt_pretension", "on": "자유 몸통",
             "preload": "=예압", "unit": "N"},
            {"name": "끌어올림", "type": "force", "on": "위판 윗면", "magnitude": 600,
             "direction": [0, 0, 1]},
        ],
        "contacts": [
            {"name": "머리-위판", "type": "bonded", "source": "머리 밑",
             "target": "머리 자리"},
            {"name": "판-판", "type": "frictional", "source": "위판 밑", "target": "아래판 위",
             "friction": 0.2},
            {"name": "나사 물림", "type": "bonded", "source": "물린 몸통",
             "target": "물린 구멍"},
        ],
        "mesh_hints": [
            {"on": "전체", "element_size": 2, "order": "quadratic"},
            {"on": "자유 몸통", "element_size": 1},
        ],
        # 1 단계 체결(예압) → 2 단계 길이 고정 + 끌어올림.
        "analysis": {"type": "static", "steps": 2},
    },
}  # fmt: skip

#: ⑧-1 같은 체결의 **선응력 모달** — 정적(예압 → 끌어올림)의 응력을 안고 고유진동을 구한다.
BOLT_PRESTRESSED: dict[str, Any] = {
    **BOLT_PRETENSION,
    "name": "조건_볼트예압_선응력모달",
    "conditions": {
        **BOLT_PRETENSION["conditions"],
        "initial": [{"type": "prestress"}],
        "analysis": {"type": "modal", "modes": 6, "prestressed": True},
    },
}


#: ⑧-2 같은 체결을 **바디로 건 예압** — 단면은 예압 하중의 좌표계다(Z = 볼트 축, 원점 =
#: 단면 자리, SimEngBay 와 정한 꼴 2026-10-28). 원점을 자유 몸통의 가운데(z 14)에 둬
#: 「조건_볼트예압_정적」 과 같은 자리를 자른다 — 두 폴더의 볼트 힘이 같아야 한다.
BOLT_BODY: dict[str, Any] = {
    **BOLT_PRETENSION,
    "name": "조건_볼트예압_바디",
    "conditions": {
        **BOLT_PRETENSION["conditions"],
        "named_selections": [
            *BOLT_PRETENSION["conditions"]["named_selections"],
            {"name": "볼트", "entity": "body", "select": {"body": "볼트"}},
        ],
        "coordinate_systems": [{"name": "볼트 단면", "origin": [0, 0, 14]}],
        "loads": [
            {"name": "볼트 예압", "type": "bolt_pretension", "on": "볼트",
             "cs": "볼트 단면", "preload": "=예압", "unit": "N"},
            BOLT_PRETENSION["conditions"]["loads"][1],
        ],
    },
}  # fmt: skip


def test_바디_예압_픽스처_단면은_좌표계_바디는_bodies_줄(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, BOLT_BODY)
    points = _points(folder)
    assert [one["point"]["params"]["예압 방식"] for one in points] == ["N", "mm"]
    for point in points:
        assert point["unresolved"] == []
        bodies = {one["name"]: one for one in point["bodies"]}
        # 바디 그룹은 `bodies[]` 의 그 줄 그대로다.
        assert point["regions"]["볼트"] == [bodies["볼트"]]
        assert bodies["볼트"]["step_product"] == "body_3"
        frames = {one["name"]: one for one in point["coordinate_systems"]}
        assert frames["볼트 단면"]["origin"] == [0.0, 0.0, 14.0]
        assert frames["볼트 단면"]["z"] == [0.0, 0.0, 1.0]
        loads = {one["name"]: one for one in point["conditions"]["loads"]}
        assert (loads["볼트 예압"]["on"], loads["볼트 예압"]["cs"]) == ("볼트", "볼트 단면")
    rows = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()
    assert all(row.endswith(",ok,,") for row in rows[1:]), rows

    # 단면이 볼트 밖(z 40 — 볼트는 z 0 ~ 23.3)이면 manifest 의 warnings 가 말한다.
    above = {
        **BOLT_BODY,
        "name": "단면이 볼트 밖",
        "conditions": {
            **BOLT_BODY["conditions"],
            "coordinate_systems": [{"name": "볼트 단면", "origin": [0, 0, 40]}],
        },
    }
    missed = _export(client, member, export_root, above)
    warned = (missed / "manifest.csv").read_text(encoding="utf-8-sig")
    said = "볼트 예압 ‘볼트 예압’의 단면(좌표계 ‘볼트 단면’)이 바디 ‘볼트’을(를) 지나지"
    assert said in warned
    _copy_fixture(folder)


#: ⑧-3 같은 체결의 **판-판을 bonded** 로 — 마찰 접촉이 없어 CalculiX 가 금방 풀고, 두 솔버
#: 대조(차례 · 볼트 힘)에 바로 쓴다(SimEngBay 의 부탁, 2026-10-28). 그 밖은
#: 「조건_볼트예압_정적」 과 같다 — 원통면 예압, 점 둘(1000 N · 0.0025 mm), 2 단계 정적.
BOLT_BONDED: dict[str, Any] = {
    **BOLT_PRETENSION,
    "name": "조건_볼트예압_판본딩",
    "conditions": {
        **BOLT_PRETENSION["conditions"],
        "contacts": [
            {"name": "판-판", "type": "bonded", "source": "위판 밑", "target": "아래판 위"}
            if one["name"] == "판-판" else one
            for one in BOLT_PRETENSION["conditions"]["contacts"]
        ],
    },
}  # fmt: skip


def test_판본딩_볼트_예압_픽스처_접촉은_모두_bonded(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    folder = _export(client, member, export_root, BOLT_BONDED)
    points = _points(folder)
    assert [one["point"]["params"]["예압 방식"] for one in points] == ["N", "mm"]
    for point in points:
        assert point["unresolved"] == []
        conditions = point["conditions"]
        contacts = {one["name"]: one for one in conditions["contacts"]}
        assert {one["type"] for one in contacts.values()} == {"bonded"}
        plates = contacts["판-판"]
        assert plates.get("friction") is None
        assert (plates["source"], plates["target"]) == ("위판 밑", "아래판 위")
        (shank,) = point["regions"]["자유 몸통"]
        assert shank["centroid"] == [0.0, 0.0, 14.0]
        assert point["regions"]["위판 밑"][0]["area"] == pytest.approx(2336.38, abs=0.01)
        loads = {one["name"]: one for one in conditions["loads"]}
        assert loads["볼트 예압"]["on"] == "자유 몸통"
        assert conditions["analysis"]["steps"] == 2
    rows = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()
    assert all(row.endswith(",ok,,") for row in rows[1:]), rows
    _copy_fixture(folder)


def test_볼트_예압_픽스처_힘과_조임량_정적과_선응력_모달(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    static = _export(client, member, export_root, BOLT_PRETENSION)
    modal = _export(client, member, export_root, BOLT_PRESTRESSED)
    for folder in (static, modal):
        points = _points(folder)
        assert [one["point"]["params"]["예압 방식"] for one in points] == ["N", "mm"]
        for point in points:
            assert point["unresolved"] == []
            regions = point["regions"]
            # 예압을 거는 자리 — 위판 안의 자유 몸통(2π · 4 · 8). 물린 몸통은 따로
            # (2π · 4 · 10).
            (shank,) = regions["자유 몸통"]
            assert (shank["body"], shank["area"]) == ("볼트", pytest.approx(201.06, abs=0.01))
            assert shank["centroid"] == [0.0, 0.0, 14.0]
            assert regions["물린 몸통"][0]["area"] == pytest.approx(251.33, abs=0.01)
            # 머리가 앉은 자리 — 육각 맞변 13 의 넓이 146.36 - 여유 구멍 63.62.
            assert regions["머리 밑"][0]["area"] == pytest.approx(82.74, abs=0.01)
            assert regions["위판 밑"][0]["area"] == regions["아래판 위"][0]["area"]
            loads = {one["name"]: one for one in point["conditions"]["loads"]}
            bolt = loads["볼트 예압"]
            kind = point["point"]["params"]["예압 방식"]
            assert (bolt["unit"], bolt["preload"]) == (
                (kind, 1000) if kind == "N" else (kind, pytest.approx(0.0025))
            )
        # 형상은 하나 — 두 점이 STEP 하나를 나눠 쓴다.
        assert len({one["point"]["step_file"] for one in points}) == 1
    assert _points(static)[0]["conditions"]["analysis"]["steps"] == 2
    readme = (static / "README.txt").read_text(encoding="utf-8")
    assert "  - 예압 방식: N, mm (조건 loads · 볼트 예압 · unit)" in readme
    analysis = _points(modal)[0]["conditions"]["analysis"]
    assert (analysis["type"], analysis["prestressed"]) == ("modal", True)
    assert _points(modal)[0]["conditions"]["initial"][0]["type"] == "prestress"
    for folder in (static, modal):
        _copy_fixture(folder)


#: ⑧-4 같은 체결을 **해석 케이스 둘**로(v2 — ADR 0013, 구조 정리 ①의 끝).
#: 「조건_볼트예압_정적」 의 2 단계 정적(1 단계 체결 → 2 단계 길이 고정 + 끌어올림)을 케이스로
#: 나눴다 — 「예압」 은 볼트 예압만, 「외력」 은 「예압」 뒤(`depends_on`)에 끌어올림만. 볼트는
#: 「예압」 에서 체결된 길이 그대로다(받는 쪽이 고정한다 — v1 의 2 단계와 같은 뜻). 형상 · 선택
#: 그룹 · 재료 · 접촉 · 메시는 공유. 점 하나(예압 1000 N) — 고르기 인자는 아직 케이스가 여럿인
#: 조건에 못 건다.
_BOLT: dict[str, Any] = BOLT_PRETENSION["conditions"]
BOLT_TWO_CASES: dict[str, Any] = {
    "name": "조건_볼트예압_두케이스",
    "recipe": BOLT_PRETENSION["recipe"],
    "factors": [],
    "conditions": {
        **{k: v for k, v in _BOLT.items() if k not in ("constraints", "loads", "analysis")},
        "schema_version": 2,
        "cases": [
            {
                "name": "예압",
                "target": {"solver": "calculix"},
                "analysis": {"type": "static"},
                "constraints": _BOLT["constraints"],
                "loads": [_BOLT["loads"][0]],
            },
            {
                "name": "외력",
                "depends_on": "예압",
                "target": {"solver": "calculix"},
                "analysis": {"type": "static"},
                "constraints": _BOLT["constraints"],
                "loads": [_BOLT["loads"][1]],
            },
        ],
    },
}


def test_볼트_예압_두_케이스_픽스처는_스위치를_켜면_v2_로_나간다(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """받는 쪽이 v2 를 받기 전이라 기본은 v1 볼트 정적으로 접는다(아래 시험). 스위치
    (`doe_conditions_v2`)를 켜면 공유 칸은 한 벌, 케이스마다 v1 과 같은 길로 푼 칸 — 영역 ·
    바디는 v1 「조건_볼트예압_정적」 의 같은 점(예압 1000 N)과 같아야 한다."""
    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    folder = _export(client, member, export_root, BOLT_TWO_CASES)
    (point,) = _points(folder)
    conditions = point["conditions"]
    assert conditions["schema_version"] == 2
    assert not {"analysis", "constraints", "loads", "initial"} & set(conditions)
    preload, outer = conditions["cases"]
    assert (preload["name"], preload["depends_on"], preload["target"]) == (
        "예압",
        "",
        {"solver": "calculix"},
    )
    assert (outer["name"], outer["depends_on"]) == ("외력", "예압")
    (bolt,) = preload["loads"]
    assert (bolt["type"], bolt["preload"], bolt["unit"]) == ("bolt_pretension", 1000, "N")
    (pull,) = outer["loads"]
    assert (pull["type"], pull["magnitude"], pull["unit"]) == ("force", 600, "N")
    assert pull["direction"] == [0, 0, 1]
    for case in (preload, outer):
        assert [one["name"] for one in case["constraints"]] == ["바닥 고정"]
        assert case["analysis"]["type"] == "static" and case["initial"] == []
    assert {one["name"] for one in conditions["contacts"]} == {
        "머리-위판",
        "판-판",
        "나사 물림",
    }
    assert point["unresolved"] == []
    assert point["compcore_version"] == app_version.current()
    # v1 과 같은 형상 · 영역 — 받는 쪽이 v1 의 2 단계 결과와 견줄 수 있다.
    v1 = json.loads(
        (COMMITTED / "조건_볼트예압_정적" / "points" / "p0001.json").read_text("utf-8")
    )
    assert v1["point"]["params"]["예압 방식"] == "N"
    assert point["regions"] == v1["regions"]
    assert point["bodies"] == v1["bodies"]
    # 같은 조건을 v1 로 내보내던 칸(공유)은 그대로.
    for key in ("units", "named_selections", "contacts", "mesh_hints", "materials"):
        assert conditions[key] == v1["conditions"][key], key
    _keep(folder)


#: ⑧-5 같은 체결의 **예압 → 외력 → 모달** 사슬(v2) — 받는 쪽이 v2 를 받기 전이라 v1
#: 선응력 모달 하나로 접어 내보낸다(SimEngBay 와 정함, 2026-11-27). 「예압」 의 하중이 볼트
#: 예압뿐이라 하중 = 예압 + 외력 — v1 이 두 단계(조임 → 잠그고 끌어올림)로 푸는 그대로다.
BOLT_CHAIN_MODAL: dict[str, Any] = {
    **BOLT_TWO_CASES,
    "name": "조건_볼트예압_사슬모달",
    "conditions": {
        **BOLT_TWO_CASES["conditions"],
        "cases": [
            *BOLT_TWO_CASES["conditions"]["cases"],
            {
                "name": "모달",
                "depends_on": "외력",
                "target": {"solver": "calculix"},
                "analysis": {"type": "modal", "modes": 6},
                "constraints": _BOLT["constraints"],
            },
        ],
    },
}


def test_예압_외력_모달_사슬은_v1_선응력_모달_픽스처와_같은_조건으로_나간다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    """점 파일의 조건 · 영역 · 바디가 v1 「조건_볼트예압_선응력모달」 점 1(예압 1000 N)과
    같다 — 받는 쪽이 바뀌는 것이 없다. 조건은 지금 v1 을 내보낸 것과 견준다 — 커밋된
    픽스처(2026-11-16)는 그 뒤에 생긴 칸(`frequency_table` …)이 없다."""
    folder = _export(client, member, export_root, BOLT_CHAIN_MODAL)
    (point,) = _points(folder)
    v1 = _points(_export(client, member, export_root, BOLT_PRESTRESSED))[0]
    assert v1["point"]["params"]["예압 방식"] == "N"
    assert point["conditions"]["schema_version"] == 1
    assert "cases" not in point["conditions"]
    assert point["conditions"] == v1["conditions"]
    assert point["regions"] == v1["regions"]
    assert point["bodies"] == v1["bodies"]
    assert point["unresolved"] == []


def test_예압_외력_두_케이스는_스위치가_꺼져_있으면_v1_볼트_정적_픽스처와_같게_나간다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    """「조건_볼트예압_두케이스」 를 접은 점 파일이 v1 「조건_볼트예압_정적」 점 1 과 같다 —
    v1 의 볼트 정적이 바로 그 사슬이다(① 볼트 예압 → ② 잠그고 끌어올림, SimEngBay
    2026-11-27). 그쪽 실측: 「예압」 끝 볼트 1000 N, 「외력」 끝 볼트 1066.2 N, 바닥 -600 N."""
    v1 = _points(_export(client, member, export_root, BOLT_PRETENSION))[0]
    folded = {**BOLT_TWO_CASES, "name": "조건_볼트예압_사슬정적"}
    (point,) = _points(_export(client, member, export_root, folded))
    assert v1["point"]["params"]["예압 방식"] == "N"
    assert point["conditions"]["schema_version"] == 1
    assert "cases" not in point["conditions"]
    assert point["conditions"]["analysis"]["steps"] == 2
    assert point["conditions"] == v1["conditions"]
    assert point["regions"] == v1["regions"]
    assert point["bodies"] == v1["bodies"]
    assert point["unresolved"] == []


#: ⑧-6 **v2 사슬 픽스처**(SimEngBay 의 부탁, 2026-11-27 — 받는 쪽 v2 첫 판의 시험 기준).
#: 모두 스위치(`doe_conditions_v2`)를 켜고 뽑는다. 대상 솔버는 비운다 — 두 솔버가 같은 폴더를
#: 푼다.
_BOLT_STATIC = {"analysis": {"type": "static"}, "constraints": _BOLT["constraints"]}
_BOLT_MODAL = {"analysis": {"type": "modal", "modes": 6}, "constraints": _BOLT["constraints"]}


def _bolt_cases(name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "name": name,
        "recipe": BOLT_PRETENSION["recipe"],
        "factors": [],
        "conditions": {
            **{
                k: v for k, v in _BOLT.items() if k not in ("constraints", "loads", "analysis")
            },
            "schema_version": 2,
            "cases": cases,
        },
    }


#: ① 「정적 → 모달」 — v1 「조건_볼트예압_선응력모달」 점 1 과 같은 답.
CHAIN_STATIC_MODAL = _bolt_cases(
    "조건_볼트예압_사슬_정적모달",
    [
        {"name": "정적", **_BOLT_STATIC, "loads": _BOLT["loads"]},
        {"name": "모달", "depends_on": "정적", **_BOLT_MODAL},
    ],
)
#: ② 「예압 → 외력 → 모달」 — 같은 답.
CHAIN_THREE = _bolt_cases(
    "조건_볼트예압_사슬_세케이스",
    [
        {"name": "예압", **_BOLT_STATIC, "loads": [_BOLT["loads"][0]]},
        {"name": "외력", "depends_on": "예압", **_BOLT_STATIC, "loads": [_BOLT["loads"][1]]},
        {"name": "모달", "depends_on": "외력", **_BOLT_MODAL},
    ],
)
#: ③ 무관한 사슬 둘 — 「모달 단독」(선응력 없음)과 「예압 → 외력」. 작업이 둘로 갈린다.
CHAIN_TWO_CHAINS = _bolt_cases(
    "조건_볼트예압_사슬_둘",
    [
        {"name": "모달 단독", **_BOLT_MODAL},
        {"name": "예압", **_BOLT_STATIC, "loads": [_BOLT["loads"][0]]},
        {"name": "외력", "depends_on": "예압", **_BOLT_STATIC, "loads": [_BOLT["loads"][1]]},
    ],
)
#: ⑤ 「조건_볼트예압_두케이스」 의 대상 솔버를 비운 판 — 두 솔버가 같은 폴더를 푼다(SimEngBay
#: 의 부탁, 2026-11-27). calculix 로 적힌 옛 판은 「대상 솔버가 다르면 막는다」 의 시험으로
#: 그대로 둔다.
TWO_CASES_ANY_SOLVER = _bolt_cases(
    "조건_볼트예압_두케이스_솔버없음",
    [
        {k: v for k, v in one.items() if k != "target"}
        for one in BOLT_TWO_CASES["conditions"]["cases"]
    ],
)
#: ④ 정적 → 정적, 볼트가 아닌 하중 — 기둥(SECC, 10 x 10 x 100, 바디 하나라 이름은 `전체`) 바닥
#: 고정, 끝에 「힘 A」 100 N +X →
#: 「힘 B」 50 N +Y. 하중은 이어지지 않으므로 「힘 B」 끝은 B 하나만 건 답이다: 끝 처짐
#: δy = F·L³/(3EI) = 50 · 100³ / (3 · 205000 · 833.33) = 0.0976 mm(전단 0.0008 을 더하면 약
#: 0.098),
#: X 처짐 0, 바닥 반력 Fy -50 N · Fx 0, 바닥 굽힘 응력 M·c/I = 50 · 100 · 5 / 833.33 = 30 MPa.
#: 「힘 A」 끝은 δx = 0.195 mm, 반력 Fx -100 N.
COLUMN_TWO_CASES: dict[str, Any] = {
    "name": "조건_외팔보_두케이스",
    "recipe": {
        "nodes": [
            {"id": "기둥", "op": "box", "length": 10, "width": 10, "height": 100,
             "align": ["center", "center", "min"]},
        ],
    },
    "factors": [],
    "conditions": {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("바닥", {"normal": [0, 0, -1]}),
            _face("끝", {"normal": [0, 0, 1]}),
        ],
        "materials": [_material("M-000138", ["전체"])],
        "mesh_hints": [{"on": "전체", "element_size": 2, "order": "quadratic"}],
        "cases": [
            {
                "name": "힘 A",
                "analysis": {"type": "static"},
                "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}],
                "loads": [{"name": "A", "type": "force", "on": "끝", "magnitude": 100,
                           "direction": [1, 0, 0]}],
            },
            {
                "name": "힘 B",
                "depends_on": "힘 A",
                "analysis": {"type": "static"},
                "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}],
                "loads": [{"name": "B", "type": "force", "on": "끝", "magnitude": 50,
                           "direction": [0, 1, 0]}],
            },
        ],
    },
}  # fmt: skip


def test_v2_사슬_픽스처_넷_스위치를_켜고_뽑는다(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """케이스마다 v1 과 같은 길로 푼 칸, 공유 칸은 한 벌. 볼트 모델 셋은 영역 · 바디가 v1
    「조건_볼트예압_정적」 점 1 과 같다 — 받는 쪽이 v1 결과와 견준다."""
    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    v1 = json.loads(
        (COMMITTED / "조건_볼트예압_정적" / "points" / "p0001.json").read_text("utf-8")
    )
    expected = {
        "조건_볼트예압_사슬_정적모달": [("정적", ""), ("모달", "정적")],
        "조건_볼트예압_사슬_세케이스": [("예압", ""), ("외력", "예압"), ("모달", "외력")],
        "조건_볼트예압_사슬_둘": [("모달 단독", ""), ("예압", ""), ("외력", "예압")],
        "조건_볼트예압_두케이스_솔버없음": [("예압", ""), ("외력", "예압")],
    }
    for study in (CHAIN_STATIC_MODAL, CHAIN_THREE, CHAIN_TWO_CHAINS, TWO_CASES_ANY_SOLVER):
        folder = _export(client, member, export_root, study)
        (point,) = _points(folder)
        conditions = point["conditions"]
        assert conditions["schema_version"] == 2
        assert not {"analysis", "constraints", "loads", "initial"} & set(conditions)
        cases = conditions["cases"]
        assert [(one["name"], one["depends_on"]) for one in cases] == expected[study["name"]]
        for case in cases:
            assert case["target"] == {"solver": ""}
            assert [one["name"] for one in case["constraints"]] == ["바닥 고정"]
            assert case["initial"] == []
            # 선응력은 앞 케이스가 말한다 — 모달의 prestressed 칸은 비운 그대로(false).
            if case["analysis"]["type"] == "modal":
                assert case["analysis"]["prestressed"] is False
                assert case["loads"] == []
        bolts = [
            one for case in cases for one in case["loads"] if one["type"] == "bolt_pretension"
        ]
        assert [(one["preload"], one["unit"]) for one in bolts] == [(1000, "N")]
        assert point["regions"] == v1["regions"]
        assert point["bodies"] == v1["bodies"]
        assert point["unresolved"] == []
        _keep(folder)

    folder = _export(client, member, export_root, COLUMN_TWO_CASES)
    (point,) = _points(folder)
    first, second = point["conditions"]["cases"]
    assert (first["name"], second["name"], second["depends_on"]) == ("힘 A", "힘 B", "힘 A")
    (a,) = first["loads"]
    (b,) = second["loads"]
    assert (a["magnitude"], a["direction"], a["unit"]) == (100, [1, 0, 0], "N")
    assert (b["magnitude"], b["direction"], b["unit"]) == (50, [0, 1, 0], "N")
    regions = point["regions"]
    assert [(one["area"], one["centroid"]) for one in regions["바닥"]] == [
        (pytest.approx(100), [0.0, 0.0, 0.0])
    ]
    assert [(one["area"], one["centroid"]) for one in regions["끝"]] == [
        (pytest.approx(100), [0.0, 0.0, 100.0])
    ]
    assert point["unresolved"] == []
    _keep(folder)


#: ⑧-7 **② 비선형 정적 픽스처**(SimEngBay 와 정함, 2026-11-27) — 하중 단계 · 하중 이력 · 단계별
#: 켜기와 끄기. 받는 쪽은 v2 판 다음 판에서 받는다. 단계를 쓴 케이스는 하나여도 v2 로 나간다 —
#: 스위치(`doe_conditions_v2`)를 켜고 뽑는다. 대상 솔버는 비운다.
_COLUMN = COLUMN_TWO_CASES["conditions"]
_COLUMN_FIXED = {"name": "바닥 고정", "type": "fixed_support", "on": "바닥"}


def _one_case(
    name: str, recipe: dict[str, Any], shared: dict[str, Any], case: dict[str, Any]
) -> dict[str, Any]:
    return {
        "name": name,
        "recipe": recipe,
        "factors": [],
        "conditions": {**shared, "schema_version": 2, "cases": [case]},
    }


#: ① **끝 모멘트 엘라스티카** — 정사각 띠(SECC 2 x 2 x 100, 넓은 판 효과가 없게) 바닥 고정,
#: 끝에 모멘트 M(+Y). 닫힌 꼴: θ = ML/EI. I = 2⁴/12 = 1.3333 mm⁴, EI = 205000 · 1.3333 =
#: 273333 N·mm², θ = π/2 가 되게 M = (π/2) · EI / L = 4293.5 N·mm. 끝 자리: 축 방향
#: (L/θ)·sin θ = 63.662 mm →
#: uz = -36.338 mm, 옆 (L/θ)·(1 - cos θ) = 63.662 mm → ux = +63.662 mm(+Y 둘레 회전은 +Z 를 +X
#: 로 돌린다), 끝 회전 90°. 반력은 바닥에 모멘트 -M 하나(힘 0). 대변형은 해석 칸이다.
ELASTICA_MOMENT = _one_case(
    "조건_띠_끝모멘트_대변형",
    {
        "nodes": [
            {"id": "띠", "op": "box", "length": 2, "width": 2, "height": 100,
             "align": ["center", "center", "min"]},
        ],
    },
    {
        "units": {"system": "mm_n_tonne"},
        "named_selections": _COLUMN["named_selections"],
        "materials": _COLUMN["materials"],
        "mesh_hints": [{"on": "전체", "element_size": 1, "order": "quadratic"}],
    },
    {
        "name": "굽힘",
        "analysis": {
            "type": "static",
            "large_deflection": True,
            "load_steps": [
                {"name": "굽힘", "end_time": 1,
                 "substeps": {"initial": 20, "minimum": 10, "maximum": 200}},
            ],
        },
        "constraints": [_COLUMN_FIXED],
        "loads": [{"name": "끝 모멘트", "type": "moment", "on": "끝", "magnitude": 4293.5,
                   "direction": [0, 1, 0]}],
    },
)  # fmt: skip
#: ② **사슬 ↔ 단계 맞대기** — 「조건_볼트예압_두케이스_솔버없음」(예압 → 외력 사슬)을 케이스
#: 하나 · 단계 둘로 적은 것. 같은 답이어야 한다(SimEngBay 실측: ① 끝 볼트 1000 N, ② 끝 볼트
#: 1066.2 N, 바닥 -600 N). v1 볼트 정적과 같은 뜻: 볼트 [조임, 잠금], 볼트가 아닌 하중은 ② 만.
BOLT_IN_STEPS = _one_case(
    "조건_볼트예압_단계둘",
    BOLT_PRETENSION["recipe"],
    {k: v for k, v in _BOLT.items() if k not in ("constraints", "loads", "analysis")},
    {
        "name": "예압과 외력",
        "analysis": {"type": "static", "load_steps": [{"name": "예압"}, {"name": "외력"}]},
        "constraints": _BOLT["constraints"],
        "loads": [
            {**_BOLT["loads"][0], "bolt_steps": ["load", "lock"]},
            {**_BOLT["loads"][1], "active_steps": [2]},
        ],
    },
)
#: ③ **켜고 끄기** — 「조건_외팔보_두케이스」 의 기둥(SECC 10 x 10 x 100), 끝에 「A」 100 N
#: +X 를 ① 에만 건다. ① 끝 δx = F·L³/(3EI) = 100 · 100³ / (3 · 205000 · 833.33) = 0.195 mm,
#: 반력 Fx -100 N. ② 에서 꺼지며 그 단계 안에서 0 으로 내린다 — 선형이라 ② 끝 변위 · 반력 0.
COLUMN_ON_OFF = _one_case(
    "조건_외팔보_켜고끄기",
    COLUMN_TWO_CASES["recipe"],
    {k: v for k, v in _COLUMN.items() if k not in ("schema_version", "cases")},
    {
        "name": "걸고 끄기",
        "analysis": {"type": "static", "load_steps": [{"name": "걸기"}, {"name": "끄기"}]},
        "constraints": [_COLUMN_FIXED],
        "loads": [{"name": "A", "type": "force", "on": "끝", "magnitude": 100,
                   "direction": [1, 0, 0], "active_steps": [1]}],
    },
)  # fmt: skip
#: ④ **회전 속도의 시간별 배율** — 봉(SECC 100 x 10 x 10, x = 0 ~ 100) 뿌리(x = 0) 고정, 전역 Z
#: 축(원점 지남) 둘레 ω = 1000 rad/s 에 배율 [[0, 0], [1, 0.5]] — 배율은 ω 에 곱한다(끝에서 ω
#: 500 rad/s, 원심 하중은 ω² 이라 1/4). 1차원 봉(ρ = 7.85e-9 t/mm³): 끝 변위 u = ρω²L³/(3E) =
#: 7.85e-9 · 500² · 100³ / (3 · 205000) = 0.003191 mm(배율 1 이면 0.012764), 축 응력
#: σ(x) = ρω²(L² - x²)/2 — 가운데(x = 50) 7.359 MPa, 뿌리 9.813 MPa(뿌리는 고정면의 푸아송
#: 구속으로 조금 다르다), 뿌리 반력 Fx = -ρAω²L²/2 = -981.25 N(뿌리 응력 9.8125 MPa x A
#: 100 mm²).
BAR_SPIN = _one_case(
    "조건_회전봉_시간표",
    {
        "nodes": [
            {"id": "봉", "op": "box", "length": 100, "width": 10, "height": 10,
             "align": ["min", "center", "center"]},
        ],
    },
    {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [_face("뿌리", {"normal": [-1, 0, 0]})],
        "materials": _COLUMN["materials"],
        "mesh_hints": [{"on": "전체", "element_size": 2, "order": "quadratic"}],
    },
    {
        "name": "회전",
        "analysis": {"type": "static"},
        "constraints": [{"name": "뿌리 고정", "type": "fixed_support", "on": "뿌리"}],
        "loads": [{"name": "회전", "type": "rotational_velocity", "magnitude": 1000,
                   "direction": [0, 0, 1], "time_table": [[0, 0], [1, 0.5]]}],
    },
)  # fmt: skip


def test_비선형_정적_픽스처_넷_스위치를_켜고_뽑는다(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """단계를 쓴 케이스는 하나여도 v2 로 나간다. 스위치가 꺼져 있으면 까닭을 말하고 막는다."""
    blocked = client.post(
        "/api/doe", json={**COLUMN_ON_OFF, "name": "막힘"}, headers=member.headers
    )
    assert blocked.status_code == 400
    assert "케이스가 있는 조건(schema_version 2)으로만 받습니다" in blocked.text

    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    folder = _export(client, member, export_root, ELASTICA_MOMENT)
    (point,) = _points(folder)
    (case,) = point["conditions"]["cases"]
    assert point["conditions"]["schema_version"] == 2
    analysis = case["analysis"]
    assert analysis["large_deflection"] is True
    assert analysis["load_steps"] == [
        {
            "name": "굽힘",
            "end_time": 1,
            "substeps": {"initial": 20, "minimum": 10, "maximum": 200},
        }
    ]
    (moment,) = case["loads"]
    assert (moment["magnitude"], moment["direction"], moment["unit"]) == (
        4293.5,
        [0, 1, 0],
        "N*mm",
    )
    assert [(one["area"], one["centroid"]) for one in point["regions"]["끝"]] == [
        (pytest.approx(4), [0.0, 0.0, 100.0])
    ]
    _keep(folder)

    folder = _export(client, member, export_root, BOLT_IN_STEPS)
    (point,) = _points(folder)
    chain = json.loads(
        (COMMITTED / "조건_볼트예압_두케이스_솔버없음" / "points" / "p0001.json").read_text(
            "utf-8"
        )
    )
    (case,) = point["conditions"]["cases"]
    assert [one["name"] for one in case["analysis"]["load_steps"]] == ["예압", "외력"]
    bolt, outer = case["loads"]
    assert bolt["bolt_steps"] == ["load", "lock"] and outer["active_steps"] == [2]
    # 사슬과 같은 하중 · 구속 · 공유 칸 · 영역 · 바디 — 받는 쪽이 두 답을 맞댄다.
    first, second = chain["conditions"]["cases"]
    assert {k: v for k, v in bolt.items() if k != "bolt_steps"} == first["loads"][0]
    assert {k: v for k, v in outer.items() if k != "active_steps"} == second["loads"][0]
    assert case["constraints"] == first["constraints"]
    for key in ("units", "named_selections", "contacts", "mesh_hints", "materials"):
        assert point["conditions"][key] == chain["conditions"][key], key
    assert point["regions"] == chain["regions"]
    assert point["bodies"] == chain["bodies"]
    _keep(folder)

    folder = _export(client, member, export_root, COLUMN_ON_OFF)
    (point,) = _points(folder)
    (case,) = point["conditions"]["cases"]
    assert [one["end_time"] for one in case["analysis"]["load_steps"]] == [1, 2]
    (a,) = case["loads"]
    assert (a["magnitude"], a["direction"], a["active_steps"]) == (100, [1, 0, 0], [1])
    _keep(folder)

    folder = _export(client, member, export_root, BAR_SPIN)
    (point,) = _points(folder)
    (case,) = point["conditions"]["cases"]
    assert "load_steps" not in case["analysis"]
    (spin,) = case["loads"]
    assert (spin["magnitude"], spin["unit"], spin["time_table"]) == (
        1000,
        "rad/s",
        [[0, 0], [1, 0.5]],
    )
    assert [(one["area"], one["centroid"]) for one in point["regions"]["뿌리"]] == [
        (pytest.approx(100), [0.0, 0.0, 0.0])
    ]
    assert point["unresolved"] == []
    _keep(folder)


#: ⑧-8 **② 소성 픽스처**(SimEngBay 와 정함, 2026-11-27) — 손으로 적은 이선형 · 다선형. 봉(SECC
#: 10 x 10 x 100, z 0 ~ 100, E 205 GPa · 푸아송비 0.29)을 축 방향으로 당긴다. 지지는 축
#: 방향만이다 — 서로 직교하는 세 면(바닥 z 0 · 옆 x -5 · 옆 y -5)의 마찰 없는 지지. 단축 인장의
#: 변위장은 그 세 평면에서 법선 변위가 0 이라 옆 수축을 막지 않는다(바닥을 통째로 고정하면 3축
#: 응력이 된다). 대변형 끔 — 반력 = σ·A0. 이선형 σy 250 MPa · Et 2000 MPa, 같은 다선형 표의
#: 기울기 H = E·Et/(E - Et) = 2019.704 MPa.
_BAR_SUPPORTS = [
    {"name": "바닥 받침", "type": "frictionless", "on": "바닥"},
    {"name": "옆 X 받침", "type": "frictionless", "on": "옆 X"},
    {"name": "옆 Y 받침", "type": "frictionless", "on": "옆 Y"},
]
_BAR_SHARED: dict[str, Any] = {
    "units": {"system": "mm_n_tonne"},
    "named_selections": [
        _face("바닥", {"normal": [0, 0, -1]}),
        _face("끝", {"normal": [0, 0, 1]}),
        _face("옆 X", {"normal": [-1, 0, 0]}),
        _face("옆 Y", {"normal": [0, -1, 0]}),
    ],
    "mesh_hints": [{"on": "전체", "element_size": 2, "order": "quadratic"}],
}
_STEP_20 = {"initial": 20, "minimum": 10, "maximum": 200}
_PULL_28K = {"name": "당김", "type": "force", "on": "끝", "magnitude": 28000,
             "direction": [0, 0, 1]}  # fmt: skip
_H = 2019.704


def _bar(name: str, plastic: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    material = {**_material("M-000138", ["전체"]), **plastic}
    return _one_case(
        name, COLUMN_TWO_CASES["recipe"], {**_BAR_SHARED, "materials": [material]}, case
    )


_BILINEAR = {
    "model": "bilinear_isotropic",
    "plastic": {"yield_stress": 250, "tangent_modulus": 2000},
}
_MULTILINEAR = {
    "model": "multilinear_isotropic",
    "plastic": {"table": [[0, 250], [0.05, round(250 + 0.05 * _H, 3)]]},
}

#: ① **봉의 항복(이선형)** — 끝에 28000 N(σ = 280 MPa). ε = σy/E + (σ - σy)/Et = 0.0012195 +
#: 0.015 = 0.0162195 → 끝 δz = 1.62195 mm, 등가 소성 변형률 ε_p = ε - σ/E = 0.0148537, 바닥
#: 반력 Fz -28000 N. 옆 수축 ε_lat = -(푸아송비)·σ/E - ε_p/2 = -0.007823 → x 5 면 ux -0.0782
#: mm.
BAR_BILINEAR = _bar(
    "조건_봉_항복_이선형",
    _BILINEAR,
    {
        "name": "당기기",
        "analysis": {
            "type": "static",
            "load_steps": [{"name": "당기기", "substeps": _STEP_20}],
        },
        "constraints": _BAR_SUPPORTS,
        "loads": [_PULL_28K],
    },
)
#: ② **같은 봉 · 다선형 표** — [[0, 250], [0.05, 250 + 0.05·H = 350.985]]. ① 과 같은 답.
BAR_MULTILINEAR = _bar(
    "조건_봉_항복_다선형",
    _MULTILINEAR,
    {**BAR_BILINEAR["conditions"]["cases"][0]},
)
#: ③ **당겼다 풀기(이선형)** — 단계 둘(끝 1 · 2 s), 힘의 시간별 배율 [[0, 0], [1, 1], [2, 0]].
#: ① 끝은 ① 과 같고, ② 끝은 탄성으로 풀려 잔류 δz = ε_p·L = 1.48537 mm, 반력 0, 등가 소성
#: 변형률 0.0148537 그대로.
BAR_UNLOAD = _bar(
    "조건_봉_당겼다풀기",
    _BILINEAR,
    {
        "name": "당겼다 풀기",
        "analysis": {
            "type": "static",
            "load_steps": [
                {"name": "당기기", "end_time": 1, "substeps": _STEP_20},
                {"name": "풀기", "end_time": 2, "substeps": _STEP_20},
            ],
        },
        "constraints": _BAR_SUPPORTS,
        "loads": [{**_PULL_28K, "time_table": [[0, 0], [1, 1], [2, 0]]}],
    },
)
#: ④ **표 끝 넘어 당기기(다선형, 강제 변위)** — 표 [[0, 250], [0.01, 270.197]] 의 마지막
#: ε_p(0.01) 보다 1 % 더 가게 끝 면을 δz 2.13 mm(ε 0.0213) 당긴다. 힘으로 걸면 표 끝 뒤가 완전
#: 소성인 솔버에서 평형점이 없어 발산한다(SimEngBay). 끝 뒤가 평평하면 σ = 270.197 MPa → 반력
#: 27019.7 N(ε_p 0.019982), 기울기 H 가 이어지면 σ = 290.161 MPa → 29016.1 N(ε_p 0.019885).
BAR_PAST_TABLE = _bar(
    "조건_봉_표끝넘어",
    {
        "model": "multilinear_isotropic",
        "plastic": {"table": [[0, 250], [0.01, round(250 + 0.01 * _H, 3)]]},
    },
    {
        "name": "끌기",
        "analysis": {"type": "static", "load_steps": [{"name": "끌기", "substeps": _STEP_20}]},
        "constraints": [
            *_BAR_SUPPORTS,
            {"name": "끝 끌기", "type": "displacement", "on": "끝", "z": 2.13},
        ],
        "loads": [],
    },
)


def test_소성_픽스처_넷_스위치를_켜고_뽑는다(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """소성 재료가 든 조건은 v2 로만 나간다(스위치가 꺼져 있으면 까닭을 말하고 막는다)."""
    blocked = client.post(
        "/api/doe", json={**BAR_BILINEAR, "name": "막힘"}, headers=member.headers
    )
    assert blocked.status_code == 400 and "의 소성은(는) 해석 쪽(SimEngBay)이" in blocked.text

    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    expected = {
        "조건_봉_항복_이선형": {"yield_stress": 250, "tangent_modulus": 2000},
        "조건_봉_항복_다선형": {"table": [[0, 250], [0.05, 350.985]]},
        "조건_봉_당겼다풀기": {"yield_stress": 250, "tangent_modulus": 2000},
        "조건_봉_표끝넘어": {"table": [[0, 250], [0.01, 270.197]]},
    }
    for study in (BAR_BILINEAR, BAR_MULTILINEAR, BAR_UNLOAD, BAR_PAST_TABLE):
        folder = _export(client, member, export_root, study)
        (point,) = _points(folder)
        conditions = point["conditions"]
        assert conditions["schema_version"] == 2
        (material,) = conditions["materials"]
        plastic = {
            k: v for k, v in material["plastic"].items() if k not in ("source", "stress_unit")
        }
        assert plastic == expected[study["name"]], study["name"]
        assert (material["plastic"]["source"], material["plastic"]["stress_unit"]) == (
            "manual",
            "MPa",
        )
        (case,) = conditions["cases"]
        assert case["analysis"]["large_deflection"] is False
        assert [one["type"] for one in case["constraints"]][:3] == ["frictionless"] * 3
        regions = point["regions"]
        assert [(one["area"], one["centroid"]) for one in regions["옆 X"]] == [
            (pytest.approx(1000), [-5.0, 0.0, 50.0])
        ]
        assert [(one["area"], one["centroid"]) for one in regions["옆 Y"]] == [
            (pytest.approx(1000), [0.0, -5.0, 50.0])
        ]
        assert point["unresolved"] == []
        _keep(folder)


#: ③ 1단계 — **다물체의 질량 · 관성**(ADR 0014). 강철 막대(길이 x 20 x 10)와 알루미늄 막대
#: (120 x 10 x 10)를 조립으로 두고 강철 막대 길이를 훑는다. 점 파일 `bodies[]` 의 줄마다 질량 ·
#: 무게중심 · 관성(무게중심 기준 · 관성 텐서)이 내보내기 계로 실린다 — 상자의 손셈은
#: Ixx = m(b² + c²)/12. 조인트 · 구동은 2단계(그때 진자 · 슬라이더크랭크 픽스처)라 저장소에
#: 올리지 않는다.
LINKS: dict[str, Any] = {
    "name": "다물체_막대둘",
    "recipe": {
        "params": {"길이": 100.0},
        "nodes": [
            {"id": "크랭크", "op": "box", "length": "=길이", "width": 20, "height": 10,
             "align": ["min", "min", "min"]},
            {"id": "링크", "op": "box", "length": 120, "width": 10, "height": 10,
             "at": [0, 40, 0], "align": ["min", "min", "min"]},
            {"id": "조립", "op": "group", "targets": ["크랭크", "링크"]},
        ],
    },
    "factors": [{"name": "길이", "mode": "list", "values": [100, 80]}],
    "conditions": {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "materials": [_material("M-000138", ["크랭크"]), _material("M-000158", ["링크"])],
        "cases": [
            {
                "name": "떨어뜨리기",
                "analysis": {"type": "multibody", "end_time": 0.5, "output_count": 50},
                "loads": [{"name": "중력", "type": "standard_earth_gravity"}],
            }
        ],
    },
}  # fmt: skip


def test_다물체_점_파일에_질량과_관성이_실린다(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """다물체는 v2 로만 나간다(스위치가 꺼져 있으면 까닭을 말하고 막는다). 모든 파트의 거동을
    적고(줄이 없으면 강체), 파트마다 질량 · 무게중심 · 관성을 그 계로 싣는다."""
    blocked = client.post("/api/doe", json={**LINKS, "name": "막힘"}, headers=member.headers)
    assert blocked.status_code == 400
    assert "다물체 동역학(기구)은(는) 케이스가 있는 조건" in blocked.text

    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    folder = _export(client, member, export_root, LINKS)
    points = _points(folder)
    assert len(points) == 2
    for point, length in zip(points, (100, 80), strict=True):
        conditions = point["conditions"]
        assert conditions["schema_version"] == 2
        assert [(one["name"], one["behavior"]) for one in conditions["body_settings"]] == [
            ("크랭크", "rigid"),
            ("링크", "rigid"),
        ]
        assert point["mass_units"] == {
            "mass": "tonne",
            "length": "mm",
            "inertia": "tonne*mm^2",
        }
        assert point["length_units"]["mass_properties"] == "mm"
        crank, link = point["bodies"]
        m = 7.85e-9 * length * 20 * 10
        assert crank["mass"] == pytest.approx(m, rel=1e-6)
        assert crank["center_of_mass"] == pytest.approx([length / 2, 10, 5])
        assert crank["inertia"] == pytest.approx(
            [
                m * (20**2 + 10**2) / 12,
                m * (length**2 + 10**2) / 12,
                m * (length**2 + 20**2) / 12,
                0,
                0,
                0,
            ],
            rel=1e-5,
            abs=1e-15,
        )
        m_link = 2.68e-9 * 120 * 10 * 10
        assert link["mass"] == pytest.approx(m_link, rel=1e-6)
        assert link["center_of_mass"] == pytest.approx([60, 45, 5])


#: ③ 2단계 — **답을 아는 기구 셋**(ADR 0014, 동역학 설계 8장). 모두 SECC(7850 kg/m³) 강체,
#: mm · N · t 로 내보낸다. 판정은 `fixtures/simengbay/README.md` 의 「다물체」 절.
_SECC_ALL = [_material("M-000138", ["전체"])]
_MB_ANALYSIS: dict[str, Any] = {"type": "multibody"}

#: ① **진자** — 막대(20 x 길이 x 10, 길이 방향 -Y)의 끝 ⌀8 구멍(원점, 관통 Z)에 바닥과 회전
#: 조인트, 중력 -Y, 처음 3° 기울여 놓는다. 길이를 훑는다(200 · 150).
PENDULUM: dict[str, Any] = {
    "name": "동역학_진자",
    "recipe": {
        "params": {"길이": 200.0, "초기각": 3.0},
        "nodes": [
            {"id": "막대_원형", "op": "box", "length": 20, "width": "=길이", "height": 10,
             "at": [0, "=10 - 길이 / 2", 5]},
            {"id": "막대_구멍", "op": "hole", "target": "막대_원형", "at": [[0, 0]],
             "diameter": 8},
            {"id": "막대", "op": "transform", "target": "막대_구멍",
             "rotate": [0, 0, "=초기각"]},
            {"id": "진자", "op": "group", "targets": ["막대"]},
        ],
    },
    "factors": [{"name": "길이", "mode": "list", "values": [200, 150]}],
    "conditions": {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "named_selections": [_face("피벗 구멍", {"kind": "cylinder", "radius": 4})],
        "materials": _SECC_ALL,
        "coordinate_systems": [{"name": "피벗", "on": "피벗 구멍"}],
        "joints": [{"name": "피벗", "type": "revolute", "base": "ground", "action": "막대",
                    "cs": "피벗"}],
        "cases": [
            {
                "name": "흔들기",
                "analysis": {**_MB_ANALYSIS, "end_time": 3.0, "output_count": 600,
                             "max_time_step": 0.001},
                "loads": [{"name": "중력", "type": "standard_earth_gravity",
                           "direction": [0, -1, 0]}],
                "histories": [
                    {"type": "body_motion", "body": "막대"},
                    {"type": "joint_reaction", "joint": "피벗"},
                ],
            }
        ],
    },
}  # fmt: skip

#: ② **슬라이더크랭크** — 크랭크(반지름 r) · 링크(120) · 피스톤, 층을 1 mm 씩 띄워 쌓았다.
#: 구멍 ⌀8 의 원통면에 붙인 좌표계 셋(축 A · 핀 B · 핀 C)과 X 를 Z 로 둔 미끄럼 좌표계. 모터는
#: 60 rpm 을 0.2 s 동안 0 에서 올린다. 반지름을 훑는다(40 · 30) — 핀 자리가 설계점마다
#: 따라간다.
SLIDER_CRANK: dict[str, Any] = {
    "name": "동역학_슬라이더크랭크",
    "recipe": {
        "params": {"반지름": 40.0, "회전수": 60.0},
        "nodes": [
            {"id": "크랭크_원형", "op": "box", "length": "=반지름 + 20", "width": 20,
             "height": 10, "at": ["=반지름 / 2", 0, 5]},
            {"id": "크랭크", "op": "hole", "target": "크랭크_원형",
             "at": [[0, 0], ["=반지름", 0]], "diameter": 8},
            {"id": "링크_원형", "op": "box", "length": 140, "width": 16, "height": 10,
             "at": ["=반지름 + 60", 0, 16]},
            {"id": "링크", "op": "hole", "target": "링크_원형",
             "at": [["=반지름", 0], ["=반지름 + 120", 0]], "diameter": 8},
            {"id": "피스톤_원형", "op": "box", "length": 30, "width": 30, "height": 10,
             "at": ["=반지름 + 120", 0, 27]},
            {"id": "피스톤", "op": "hole", "target": "피스톤_원형",
             "at": [["=반지름 + 120", 0]], "diameter": 8},
            {"id": "기구", "op": "group", "targets": ["크랭크", "링크", "피스톤"]},
        ],
    },
    "factors": [{"name": "반지름", "mode": "list", "values": [40, 30]}],
    "conditions": {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("크랭크 축구멍", {"kind": "cylinder", "body": "크랭크", "near": [0, 0, 5],
                                 "limit": 1}),
            _face("크랭크 핀구멍", {"kind": "cylinder", "body": "링크",
                                 "near": ["=반지름", 0, 16], "limit": 1}),
            _face("피스톤 핀구멍", {"kind": "cylinder", "body": "피스톤",
                                 "near": ["=반지름 + 120", 0, 27], "limit": 1}),
        ],
        "materials": _SECC_ALL,
        "coordinate_systems": [
            {"name": "축A", "on": "크랭크 축구멍"},
            {"name": "핀B", "on": "크랭크 핀구멍"},
            {"name": "핀C", "on": "피스톤 핀구멍"},
            {"name": "미끄럼축", "origin": ["=반지름 + 120", 0, 27], "x_axis": [0, 1, 0],
             "y_axis": [0, 0, 1]},
        ],
        "curves": [{"name": "올리기", "x": "time", "points": [[0, 0], [0.2, 1]]}],
        "joints": [
            {"name": "크랭크 축", "type": "revolute", "base": "ground", "action": "크랭크",
             "cs": "축A"},
            {"name": "크랭크 핀", "type": "revolute", "base": "크랭크", "action": "링크",
             "cs": "핀B"},
            {"name": "피스톤 핀", "type": "revolute", "base": "링크", "action": "피스톤",
             "cs": "핀C"},
            {"name": "미끄럼", "type": "translational", "base": "ground", "action": "피스톤",
             "cs": "미끄럼축"},
        ],
        "cases": [
            {
                "name": "돌리기",
                "analysis": {**_MB_ANALYSIS, "end_time": 2.2, "output_count": 1100,
                             "max_time_step": 0.0005},
                "drivers": [{"name": "모터", "joint": "크랭크 축", "kind": "angular_velocity",
                             "value": "=회전수", "unit": "rpm", "curve": "올리기"}],
                "histories": [
                    {"type": "body_motion", "body": "피스톤"},
                    {"type": "driver_effort", "driver": "모터"},
                    {"type": "joint_reaction", "joint": "크랭크 핀"},
                ],
            }
        ],
    },
}  # fmt: skip

#: ③ **비대칭 회전체 — 곱관성의 부호**(SimEngBay 의 부탁, 2026-11-28). 축(10 x 10 x 100, Z)
#: 꼭대기에 팔(50 x 10 x 10, +X)을 붙인 ㄱ자를 바닥에 회전 조인트로 세워 10 rad/s 로 돌린다
#: (0.5 s 동안 0 에서 올린다). ∫xz dm 이 0 이 아니라 조인트의 반력 모멘트가 그 부호를 드러낸다.
ROTOR: dict[str, Any] = {
    "name": "동역학_비대칭회전체",
    "recipe": {
        "params": {},
        "nodes": [
            {"id": "축", "op": "box", "length": 10, "width": 10, "height": 100,
             "at": [0, 0, 50]},
            {"id": "팔", "op": "box", "length": 50, "width": 10, "height": 10,
             "at": [30, 0, 95]},
            {"id": "회전체", "op": "union", "targets": ["축", "팔"]},
            {"id": "조립", "op": "group", "targets": ["회전체"]},
        ],
    },
    "factors": [],
    "conditions": {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "materials": _SECC_ALL,
        "coordinate_systems": [{"name": "회전축", "origin": [0, 0, 0]}],
        "curves": [{"name": "올리기", "x": "time", "points": [[0, 0], [0.5, 1]]}],
        "joints": [{"name": "회전", "type": "revolute", "base": "ground", "action": "회전체",
                    "cs": "회전축"}],
        "cases": [
            {
                "name": "돌리기",
                "analysis": {**_MB_ANALYSIS, "end_time": 2.0, "output_count": 400,
                             "max_time_step": 0.001},
                "drivers": [{"name": "모터", "joint": "회전", "kind": "angular_velocity",
                             "value": 10, "curve": "올리기"}],
                "histories": [{"type": "joint_reaction", "joint": "회전"}],
            }
        ],
    },
}  # fmt: skip


#: ③ M-4 — **나머지 칸의 기구 열**(SimEngBay 의 부탁 Q9, 2026-12-18 · ADR 0014 의 12 · 13).
#: 항목마다 손셈이 서는 가장 작은 기구다. 모두 SECC 강체, mm · N · t, 설계 하나. 판정은 README
#: 「다물체 — 나머지 칸」.
_G_DOWN = {"name": "중력", "type": "standard_earth_gravity", "direction": [0, -1, 0]}


def _mb(name: str, nodes: list[dict[str, Any]], **conditions: Any) -> dict[str, Any]:
    return {
        "name": name,
        "recipe": {"params": {}, "nodes": nodes},
        "factors": [],
        "conditions": {
            "schema_version": 2,
            "units": {"system": "mm_n_tonne"},
            "materials": _SECC_ALL,
            **conditions,
        },
    }


def _case(name: str, end: float, count: int, step: float, **fields: Any) -> dict[str, Any]:
    analysis = {**_MB_ANALYSIS, "end_time": end, "output_count": count, "max_time_step": step}
    return {"name": name, "analysis": analysis, **fields}


#: 매단 막대(20 x 200 x 10, 길이 방향 -Y) — 끝 ⌀8 구멍(원점, 관통 Z)이 피벗. ① 진자와 같고
#: 기울이지 않는다.
_HANGING_BAR: list[dict[str, Any]] = [
    {"id": "막대_원형", "op": "box", "length": 20, "width": 200, "height": 10,
     "at": [0, -90, 5]},
    {"id": "막대", "op": "hole", "target": "막대_원형", "at": [[0, 0]], "diameter": 8},
    {"id": "진자", "op": "group", "targets": ["막대"]},
]  # fmt: skip
_PIVOT_HOLE = [_face("피벗 구멍", {"kind": "cylinder", "radius": 4})]
_PIVOT = [{"name": "피벗", "on": "피벗 구멍"}]
_PIVOT_JOINT = [
    {"name": "피벗", "type": "revolute", "base": "ground", "action": "막대", "cs": "피벗"}
]

#: ④ **고정 외팔** — 막대(200 x 20 x 10, +X)의 끝(원점)을 바닥에 고정 조인트로. 조인트 좌표계는
#: x' = Y · y' = Z · z' = X 로 돌렸다. 중력 -Y.
FIXED_CANTILEVER = _mb(
    "동역학_고정외팔",
    [
        {"id": "막대", "op": "box", "length": 200, "width": 20, "height": 10,
         "at": [100, 0, 0]},
        {"id": "외팔", "op": "group", "targets": ["막대"]},
    ],
    coordinate_systems=[
        {"name": "고정점", "origin": [0, 0, 0], "x_axis": [0, 1, 0], "y_axis": [0, 0, 1]}
    ],
    joints=[{"name": "뿌리", "type": "fixed", "base": "ground", "action": "막대",
             "cs": "고정점"}],
    cases=[
        _case(
            "매달기", 0.5, 50, 0.001, loads=[_G_DOWN],
            histories=[{"type": "joint_reaction", "joint": "뿌리"}],
        )
    ],
)  # fmt: skip

#: ⑤ **구면 진자** — 매단 막대(구멍 없음, 위 끝에서 10 mm 아래가 원점)를 X 축 둘레로 3° 돌려
#: 놓는다. 원점의 구면 조인트로 YZ 면에서 흔들린다(회전 조인트 Z 로는 못 흔들린다).
SPHERICAL_PENDULUM = _mb(
    "동역학_구면진자",
    [
        {"id": "막대_원형", "op": "box", "length": 20, "width": 200, "height": 10,
         "at": [0, -90, 0]},
        {"id": "막대", "op": "transform", "target": "막대_원형", "rotate": [3, 0, 0]},
        {"id": "진자", "op": "group", "targets": ["막대"]},
    ],
    coordinate_systems=[{"name": "볼", "origin": [0, 0, 0]}],
    joints=[{"name": "볼", "type": "spherical", "base": "ground", "action": "막대",
             "cs": "볼"}],
    cases=[
        _case(
            "흔들기", 3.0, 600, 0.001, loads=[_G_DOWN],
            histories=[
                {"type": "body_motion", "body": "막대"},
                {"type": "joint_reaction", "joint": "볼"},
            ],
        )
    ],
)  # fmt: skip

#: ⑥ **원통 + 구동 둘** — 몸통(60 x 20 x 30, 무게중심 (20, 0, 0))을 연직 원통 조인트(축 =
#: 원점을 지나는 Y, 편심 e = 20)에. 「구동 둘」 은 각속도 6 rad/s 와 속도 200 mm/s 를 0.4 s
#: 동안 함께 올리고, 「돌리며 떨어뜨리기」 는 각가속도 4 rad/s² 만 걸어 축 방향은 자유낙하한다.
#: 중력 -Y.
CYLINDRICAL_TWO_DRIVERS = _mb(
    "동역학_원통구동둘",
    [
        {"id": "몸통", "op": "box", "length": 60, "width": 20, "height": 30, "at": [20, 0, 0]},
        {"id": "원통", "op": "group", "targets": ["몸통"]},
    ],
    coordinate_systems=[
        {"name": "원통축", "origin": [0, 0, 0], "x_axis": [1, 0, 0], "y_axis": [0, 0, -1]}
    ],
    curves=[{"name": "올리기", "x": "time", "points": [[0, 0], [0.4, 1]]}],
    joints=[
        {"name": "원통", "type": "cylindrical", "base": "ground", "action": "몸통",
         "cs": "원통축"}
    ],
    cases=[
        _case(
            "구동 둘", 1.0, 200, 0.001, loads=[_G_DOWN],
            drivers=[
                {"name": "돌림", "joint": "원통", "kind": "angular_velocity", "value": 6,
                 "unit": "rad/s", "curve": "올리기"},
                {"name": "올림", "joint": "원통", "kind": "velocity", "value": 200,
                 "curve": "올리기"},
            ],
            histories=[
                {"type": "driver_effort", "driver": "돌림"},
                {"type": "driver_effort", "driver": "올림"},
                {"type": "joint_reaction", "joint": "원통"},
                {"type": "body_motion", "body": "몸통"},
            ],
        ),
        _case(
            "돌리며 떨어뜨리기", 0.5, 100, 0.001, loads=[_G_DOWN],
            drivers=[
                {"name": "돌림", "joint": "원통", "kind": "angular_acceleration", "value": 4,
                 "unit": "rad/s^2"},
            ],
            histories=[
                {"type": "driver_effort", "driver": "돌림"},
                {"type": "joint_reaction", "joint": "원통"},
                {"type": "body_motion", "body": "몸통"},
            ],
        ),
    ],
)  # fmt: skip

#: ⑦ **회전각 진자** — 매단 막대를 회전각 구동으로 1 s 동안 90° 들어 올리고 둔다(0 s 에 0 —
#: ADR 0014 의 13). 사이에서 각가속도가 0 이라 토크는 중력 몫뿐이다. 중력 -Y.
ANGLE_PENDULUM = _mb(
    "동역학_회전각진자",
    _HANGING_BAR,
    named_selections=_PIVOT_HOLE,
    coordinate_systems=_PIVOT,
    curves=[{"name": "들기", "x": "time", "points": [[0, 0], [1, 1]]}],
    joints=_PIVOT_JOINT,
    cases=[
        _case(
            "들어 올리기", 1.5, 300, 0.001, loads=[_G_DOWN],
            drivers=[{"name": "올림각", "joint": "피벗", "kind": "angle", "value": 90,
                      "unit": "deg", "curve": "들기"}],
            histories=[
                {"type": "driver_effort", "driver": "올림각"},
                {"type": "joint_reaction", "joint": "피벗"},
                {"type": "body_motion", "body": "막대"},
            ],
        )
    ],
)  # fmt: skip

#: ⑧ **연직 피스톤** — 피스톤(30 x 40 x 30)을 연직 미끄럼 조인트(z' = Y)에. 케이스 셋이 미끄럼
#: 구동 셋이다 — 가속도(2000 mm/s² 상수, 정지에서), 속도(500 mm/s 를 0.5 s 동안 올림), 변위
#: (100 mm 를 1 s 동안, 0 s 에 0). 중력 -Y.
VERTICAL_PISTON = _mb(
    "동역학_연직피스톤",
    [
        {"id": "피스톤", "op": "box", "length": 30, "width": 40, "height": 30,
         "at": [0, 0, 0]},
        {"id": "실린더", "op": "group", "targets": ["피스톤"]},
    ],
    coordinate_systems=[
        {"name": "피스톤축", "origin": [0, 0, 0], "x_axis": [1, 0, 0], "y_axis": [0, 0, -1]}
    ],
    curves=[
        {"name": "속도 올리기", "x": "time", "points": [[0, 0], [0.5, 1]]},
        {"name": "밀기", "x": "time", "points": [[0, 0], [1, 1]]},
    ],
    joints=[
        {"name": "미끄럼", "type": "translational", "base": "ground", "action": "피스톤",
         "cs": "피스톤축"}
    ],
    cases=[
        _case(
            name, end, int(end * 200), 0.001, loads=[_G_DOWN],
            drivers=[{"name": "구동", "joint": "미끄럼", **driver}],
            histories=[
                {"type": "driver_effort", "driver": "구동"},
                {"type": "body_motion", "body": "피스톤"},
                {"type": "joint_reaction", "joint": "미끄럼"},
            ],
        )
        for name, end, driver in (
            ("가속도", 0.5, {"kind": "acceleration", "value": 2000}),
            ("속도", 1.0, {"kind": "velocity", "value": 500, "curve": "속도 올리기"}),
            ("변위", 1.5, {"kind": "displacement", "value": 100, "curve": "밀기"}),
        )
    ],
)  # fmt: skip

#: ⑨ **스프링 예하중** — 블록(20 x 20 x 20, 중심 (50, 0, 0))을 X 미끄럼 조인트에 두고 바닥
#: 원점과 블록 왼면 가운데 (40, 0, 0) 를 스프링으로 잇는다. 자유 길이를 비워(처음 거리 40 mm)
#: 예하중 2 N 이 처음부터 민다. 중력 없음.
SPRING_PRELOAD = _mb(
    "동역학_스프링예하중",
    [
        {"id": "블록", "op": "box", "length": 20, "width": 20, "height": 20, "at": [50, 0, 0]},
        {"id": "레일", "op": "group", "targets": ["블록"]},
    ],
    coordinate_systems=[
        {"name": "바닥끝", "origin": [0, 0, 0]},
        {"name": "블록끝", "origin": [40, 0, 0]},
        {"name": "레일축", "origin": [50, 0, 0], "x_axis": [0, 1, 0], "y_axis": [0, 0, 1]},
    ],
    joints=[
        {"name": "레일", "type": "translational", "base": "ground", "action": "블록",
         "cs": "레일축"}
    ],
    force_elements=[
        {"name": "누름 스프링", "type": "spring_damper", "base": "ground", "action": "블록",
         "base_at": "바닥끝", "action_at": "블록끝", "stiffness": 0.4, "damping": 0.005,
         "free_length": None, "preload": 2}
    ],
    cases=[
        _case(
            "놓기", 0.5, 500, 0.0005,
            histories=[{"type": "body_motion", "body": "블록"}],
        )
    ],
)  # fmt: skip

#: ⑩ **부싱 — 돌린 틀 · 도는 base** — 팔(120 x 20 x 10)과 그 위 1 mm 띄운 추(20 x 20 x 20)를
#: Z 둘레로 30° 돌려 놓았다. 팔은 원점의 회전 조인트로 8 rad/s 까지 0.5 s 동안 올려 돌리고,
#: 추는 부싱(자리 = 추 중심, x' = 팔 방향 · y' = 접선)으로 팔에 붙는다. 중력 없음.
BUSHING_ON_ROTOR = _mb(
    "동역학_부싱",
    [
        {"id": "팔_원형", "op": "box", "length": 120, "width": 20, "height": 10,
         "at": [50, 0, 0]},
        {"id": "추_원형", "op": "box", "length": 20, "width": 20, "height": 20,
         "at": [100, 0, 16]},
        {"id": "팔", "op": "transform", "target": "팔_원형", "rotate": [0, 0, 30]},
        {"id": "추", "op": "transform", "target": "추_원형", "rotate": [0, 0, 30]},
        {"id": "회전팔", "op": "group", "targets": ["팔", "추"]},
    ],
    coordinate_systems=[
        {"name": "회전축", "origin": [0, 0, 0]},
        {"name": "부싱", "origin": [86.60254037844386, 50, 16],
         "x_axis": [0.8660254037844386, 0.5, 0], "y_axis": [-0.5, 0.8660254037844386, 0]},
    ],
    curves=[{"name": "올리기", "x": "time", "points": [[0, 0], [0.5, 1]]}],
    joints=[{"name": "회전", "type": "revolute", "base": "ground", "action": "팔",
             "cs": "회전축"}],
    force_elements=[
        {"name": "고무", "type": "bushing", "base": "팔", "action": "추", "cs": "부싱",
         "stiffness": [4, 1, 4], "damping": [0.022, 0.011, 0.022],
         "rotational_stiffness": [2000, 2000, 2000], "rotational_damping": [4, 4, 4]}
    ],
    cases=[
        _case(
            "돌리기", 2.0, 400, 0.0005,
            drivers=[{"name": "모터", "joint": "회전", "kind": "angular_velocity", "value": 8,
                      "unit": "rad/s", "curve": "올리기"}],
            histories=[
                {"type": "body_motion", "body": "추"},
                {"type": "driver_effort", "driver": "모터"},
            ],
        )
    ],
)  # fmt: skip

#: ⑪ **바디 외력 — 공간에 고정된 방향** — 막대(200 x 20 x 10, +X, ① 의 구멍)의 끝 좌표계
#: (180, 0, 5) 에 +Y 2 N. 막대가 돌아도 힘은 +Y 그대로라 0 ~ 180° 를 오간다. 중력 없음.
BODY_FORCE = _mb(
    "동역학_바디외력",
    [
        {"id": "막대_원형", "op": "box", "length": 200, "width": 20, "height": 10,
         "at": [90, 0, 5]},
        {"id": "막대", "op": "hole", "target": "막대_원형", "at": [[0, 0]], "diameter": 8},
        {"id": "레버", "op": "group", "targets": ["막대"]},
    ],
    named_selections=_PIVOT_HOLE,
    coordinate_systems=[*_PIVOT, {"name": "끝", "origin": [180, 0, 5]}],
    joints=_PIVOT_JOINT,
    cases=[
        _case(
            "밀기", 1.5, 600, 0.0005,
            body_loads=[{"name": "끝 힘", "type": "force", "body": "막대", "cs": "끝",
                         "magnitude": 2, "direction": [0, 1, 0]}],
            histories=[
                {"type": "body_motion", "body": "막대", "at": "끝"},
                {"type": "joint_reaction", "joint": "피벗"},
            ],
        )
    ],
)  # fmt: skip

#: ⑫ **외부 토크** — 가운데에 ⌀8 구멍이 있는 막대(100 x 20 x 10)를 그 구멍의 회전 조인트에.
#: 토크 좌표계는 x' = Z 로 돌려 두고 방향 (1, 0, 0) — 전역 Z 둘레 2 N·mm. 중력 없음.
BODY_TORQUE = _mb(
    "동역학_외부토크",
    [
        {"id": "막대_원형", "op": "box", "length": 100, "width": 20, "height": 10,
         "at": [0, 0, 5]},
        {"id": "막대", "op": "hole", "target": "막대_원형", "at": [[0, 0]], "diameter": 8},
        {"id": "바퀴", "op": "group", "targets": ["막대"]},
    ],
    named_selections=_PIVOT_HOLE,
    coordinate_systems=[
        *_PIVOT,
        {"name": "토크축", "origin": [30, 0, 5], "x_axis": [0, 0, 1], "y_axis": [1, 0, 0]},
    ],
    joints=_PIVOT_JOINT,
    cases=[
        _case(
            "비틀기", 1.0, 200, 0.001,
            body_loads=[{"name": "비틀기", "type": "torque", "body": "막대", "cs": "토크축",
                         "magnitude": 2, "direction": [1, 0, 0]}],
            histories=[
                {"type": "body_motion", "body": "막대"},
                {"type": "joint_reaction", "joint": "피벗"},
            ],
        )
    ],
)  # fmt: skip

#: ⑬ **처음 속도 진자** — 매단 막대 전체에 처음 속도 +X 500 mm/s. 피벗이 그 속도를 다 받지
#: 못한다 — 해석 쪽이 운동 에너지가 가장 작은 쪽으로 투영한다(ADR 0014 의 13). 중력 -Y.
INITIAL_VELOCITY_PENDULUM = _mb(
    "동역학_처음속도진자",
    _HANGING_BAR,
    named_selections=_PIVOT_HOLE,
    coordinate_systems=_PIVOT,
    joints=_PIVOT_JOINT,
    cases=[
        _case(
            "밀어 놓기", 2.0, 400, 0.001, loads=[_G_DOWN],
            initial=[{"type": "velocity", "on": "전체", "vector": [500, 0, 0]}],
            histories=[
                {"type": "body_motion", "body": "막대"},
                {"type": "joint_reaction", "joint": "피벗"},
            ],
        )
    ],
)  # fmt: skip


def _frame(point: dict[str, Any], name: str) -> dict[str, Any]:
    return next(one for one in point["coordinate_systems"] if one["name"] == name)


def test_다물체_픽스처_셋_진자_슬라이더크랭크_비대칭회전체(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """판정은 README 「다물체」 — 여기서는 점 파일이 그 판정을 셀 값을 싣는지 본다."""
    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    g = 9806.65  # mm/s²

    # ① 진자 — 점 파일의 질량 · 관성으로 주기 T = 2π √(I_O / (m g d)), I_O = I_G + m d².
    folder = _export(client, member, export_root, PENDULUM)
    for point, period in zip(_points(folder), (0.716168, 0.61632), strict=True):
        (bar,) = point["bodies"]
        pivot = _frame(point, "피벗")
        # 구멍 원통면에 붙인 좌표계 — 원점은 축 위 깊이 가운데, Z 는 구멍 축.
        assert (pivot["origin"], pivot["z"]) == ([0.0, 0.0, 5.0], [0.0, 0.0, 1.0])
        d = math.dist(bar["center_of_mass"][:2], pivot["origin"][:2])
        i_o = bar["inertia"][2] + bar["mass"] * d**2
        got = 2 * math.pi * math.sqrt(i_o / (bar["mass"] * g * d))
        assert got == pytest.approx(period, rel=1e-5)
        conditions = point["conditions"]
        assert conditions["joints"][0]["cs"] == "피벗"
        assert conditions["cases"][0]["loads"][0]["direction"] == [0, -1, 0]
        assert point["unresolved"] == []
    _keep(folder)

    # ② 슬라이더크랭크 — 핀 자리가 반지름을 따라간다. 모터는 적힌 rpm 그대로, 곡선은 표로.
    folder = _export(client, member, export_root, SLIDER_CRANK)
    for point, r in zip(_points(folder), (40, 30), strict=True):
        assert _frame(point, "축A")["origin"] == [0.0, 0.0, 5.0]
        assert _frame(point, "핀B")["origin"] == [float(r), 0.0, 16.0]
        assert _frame(point, "핀C")["origin"] == [float(r + 120), 0.0, 27.0]
        assert _frame(point, "미끄럼축")["z"] == [1.0, 0.0, 0.0]
        assert [one["name"] for one in point["bodies"]] == ["크랭크", "링크", "피스톤"]
        (motor,) = point["conditions"]["cases"][0]["drivers"]
        assert (motor["value"], motor["unit"], motor["time_table"]) == (
            60,
            "rpm",
            [[0, 0], [0.2, 1]],
        )
        link = point["bodies"][1]
        assert link["center_of_mass"] == pytest.approx([r + 60, 0, 16], abs=1e-9)
        assert point["unresolved"] == []
    _keep(folder)

    # ③ 비대칭 회전체 — 관성 텐서(비대각 = -∫(x-x̄)(z-z̄) dm). 원점 기준으로 옮기면
    # T_O,xz = T_G,xz - m x̄ z̄ = -∫xz dm = -ρ · 5000 · 30 · 95.
    folder = _export(client, member, export_root, ROTOR)
    (point,) = _points(folder)
    (rotor,) = point["bodies"]
    m = 7.85e-9 * 15000
    assert rotor["mass"] == pytest.approx(m, rel=1e-6)
    assert rotor["center_of_mass"] == pytest.approx([10, 0, 65], abs=1e-9)
    assert rotor["inertia"][5] == pytest.approx(-0.035325, rel=1e-6)
    x_g, _, z_g = rotor["center_of_mass"]
    t_o_xz = rotor["inertia"][5] - rotor["mass"] * x_g * z_g
    assert t_o_xz == pytest.approx(-7.85e-9 * 5000 * 30 * 95, rel=1e-6)
    # 정속 10 rad/s 에서 조인트가 회전체에 거는 모멘트(몸에 붙은 축) — (0, T_O,xz ω², 0).
    assert t_o_xz * 10**2 == pytest.approx(-11.18625, rel=1e-6)
    assert point["unresolved"] == []
    _keep(folder)


M4_FIXTURES = (
    FIXED_CANTILEVER,
    SPHERICAL_PENDULUM,
    CYLINDRICAL_TWO_DRIVERS,
    ANGLE_PENDULUM,
    VERTICAL_PISTON,
    SPRING_PRELOAD,
    BUSHING_ON_ROTOR,
    BODY_FORCE,
    BODY_TORQUE,
    INITIAL_VELOCITY_PENDULUM,
)


def test_다물체_나머지_칸_픽스처_열(
    client: TestClient, member: Signed, export_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M-4(SimEngBay 의 Q9) — 항목마다 점 파일 하나. 여기서는 손셈이 쓰는 값이 실리는지
    본다(판정은 README 「다물체 — 나머지 칸」)."""
    monkeypatch.setattr(get_settings(), "doe_conditions_v2", True)
    got: dict[str, dict[str, Any]] = {}
    for study in M4_FIXTURES:
        folder = _export(client, member, export_root, study)
        (point,) = _points(folder)
        assert point["unresolved"] == [], study["name"]
        assert point["conditions"]["schema_version"] == 2
        got[study["name"]] = point
        _keep(folder)

    # ④ 고정 외팔 — 조인트 좌표계는 z' = X, 무게중심은 막대 가운데.
    point = got["동역학_고정외팔"]
    root = _frame(point, "고정점")
    assert (root["origin"], root["z"]) == ([0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    (bar,) = point["bodies"]
    assert bar["center_of_mass"] == pytest.approx([100, 0, 0], abs=1e-9)
    assert point["conditions"]["joints"][0]["type"] == "fixed"

    # ⑤ 구면 진자 — X 둘레로 3° 돌린 자세, 무게중심은 YZ 면 위.
    point = got["동역학_구면진자"]
    (bar,) = point["bodies"]
    x_g, y_g, z_g = bar["center_of_mass"]
    assert x_g == pytest.approx(0, abs=1e-9)
    assert math.degrees(math.atan2(-z_g, -y_g)) == pytest.approx(3, abs=1e-6)

    # ⑥ 원통 — 축은 원점을 지나는 Y, 편심 20. 케이스 둘, 미끄럼 구동은 내보내기 계 이름으로.
    point = got["동역학_원통구동둘"]
    axis = _frame(point, "원통축")
    assert (axis["origin"], axis["z"]) == ([0.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    (body,) = point["bodies"]
    assert body["center_of_mass"] == pytest.approx([20, 0, 0], abs=1e-9)
    both, falling = point["conditions"]["cases"]
    assert [(one["kind"], one["unit"], one["time_table"]) for one in both["drivers"]] == [
        ("angular_velocity", "rad/s", [[0, 0], [0.4, 1]]),
        ("velocity", "mm/s", [[0, 0], [0.4, 1]]),
    ]
    assert [(one["kind"], one["time_table"]) for one in falling["drivers"]] == [
        ("angular_acceleration", [])
    ]

    # ⑦ 회전각 — 0 s 에 0 인 표.
    point = got["동역학_회전각진자"]
    (lift,) = point["conditions"]["cases"][0]["drivers"]
    assert (lift["kind"], lift["value"], lift["unit"], lift["time_table"]) == (
        "angle",
        90,
        "deg",
        [[0, 0], [1, 1]],
    )

    # ⑧ 연직 피스톤 — 케이스 셋이 미끄럼 구동 셋.
    point = got["동역학_연직피스톤"]
    assert [one["drivers"][0]["kind"] for one in point["conditions"]["cases"]] == [
        "acceleration",
        "velocity",
        "displacement",
    ]
    assert _frame(point, "피스톤축")["z"] == [0.0, 1.0, 0.0]

    # ⑨ 스프링 — 자유 길이는 비운 채(처음 거리), 예하중 2 N.
    point = got["동역학_스프링예하중"]
    (spring,) = point["conditions"]["force_elements"]
    assert (spring["free_length"], spring["preload"], spring["stiffness"]) == (None, 2, 0.4)
    assert _frame(point, "블록끝")["origin"] == [40.0, 0.0, 0.0]

    # ⑩ 부싱 — 틀은 팔 방향(30°)으로 돌렸다, 자리는 추의 무게중심.
    point = got["동역학_부싱"]
    _, weight = point["bodies"]
    frame = _frame(point, "부싱")
    # 점 파일의 좌표계는 1e-5 mm 로 반올림해 싣는다.
    assert frame["origin"] == pytest.approx(weight["center_of_mass"], abs=1e-5)
    assert frame["x"] == pytest.approx([math.cos(math.pi / 6), 0.5, 0], abs=1e-6)

    # ⑪ 외력 — 끝 좌표계는 피벗에서 180 mm.
    point = got["동역학_바디외력"]
    assert _frame(point, "끝")["origin"] == [180.0, 0.0, 5.0]
    assert _frame(point, "피벗")["origin"] == [0.0, 0.0, 5.0]

    # ⑫ 토크 — 좌표계 x' 가 전역 Z 라 방향 (1, 0, 0) 은 Z 둘레.
    point = got["동역학_외부토크"]
    assert _frame(point, "토크축")["x"] == [0.0, 0.0, 1.0]
    (bar,) = point["bodies"]
    assert bar["center_of_mass"] == pytest.approx([0, 0, 5], abs=1e-9)

    # ⑬ 처음 속도 — 전체에 +X 500 mm/s.
    point = got["동역학_처음속도진자"]
    (initial,) = point["conditions"]["cases"][0]["initial"]
    assert (initial["on"], initial["vector"], initial["unit"]) == ("전체", [500, 0, 0], "mm/s")


def test_조건_픽스처를_실제_내보내기로_만든다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    two = _export(client, member, export_root, TWO_BODIES)
    hole = _export(client, member, export_root, HOLE_SI)
    sweep = _export(client, member, export_root, MATERIAL_SWEEP)
    combo = _export(client, member, export_root, CONDITION_SWEEP)

    # ① 바디마다 재료가 따로 — 받는 쪽이 부피 · 무게중심으로 짝지을 수 있게 둘 다 실린다.
    for point in _points(two):
        bodies = {one["name"]: one for one in point["bodies"]}
        assert set(bodies) == {"받침판", "블록"}
        for one in bodies.values():
            assert one["volume"] > 0 and len(one["centroid"]) == 3
        materials = point["conditions"]["materials"]
        assert [one["apply_to"] for one in materials] == [["받침판"], ["블록"]]
        assert materials[0]["ref"]["code"] == "M-000138"
        assert materials[1]["ref"]["code"] == "M-000158"
        # 접촉 · 구속 · 하중의 선택 그룹이 이 점에서 풀렸다 — **그룹마다 그 면 하나만.**
        assert point["unresolved"] == []
        assert point["conditions"]["analysis"]["type"] == "static"
        top = 5.0 if point["point"]["params"]["두께"] == 5 else 8.0
        assert {
            name: [(face["area"], face["centroid"][2]) for face in faces]
            for name, faces in point["regions"].items()
        } == {
            "바닥": [(6000.0, 0.0)],
            "블록 윗면": [(1600.0, top + 20)],
            "판 윗면": [(6000.0, top)],
            "블록 아랫면": [(1600.0, top)],
        }
    thick = [
        {one["name"]: one["volume"] for one in point["bodies"]}["받침판"]
        for point in _points(two)
    ]
    assert thick == [pytest.approx(30000), pytest.approx(48000)]

    # ② SI 로 옮겨져 나간다 — 베어링 500 N 은 그대로, 모달의 칸만.
    for point in _points(hole):
        conditions = point["conditions"]
        assert conditions["units"]["system"] == "si"
        assert point["unresolved"] == []
        bearing = next(one for one in conditions["loads"] if one["type"] == "bearing")
        assert bearing["magnitude"] == 500 and bearing["unit"] == "N"
        assert conditions["constraints"][0]["tangential"] == "free"
        assert conditions["mesh_hints"][0]["element_size"] == pytest.approx(0.002)
        assert set(conditions["analysis"]) == {
            "type",
            "modes",
            "frequency_range",
            "prestressed",
            "solver",
        }

    # ③ 재료만 바뀐다 — 형상 하나를 나눠 쓰고, 블록에 붙은 재료가 점마다 다르다.
    swept = _points(sweep)
    assert [one["point"]["params"]["블록 재료"] for one in swept] == [
        "AL5052H32DEMO_-_-",
        "SECC-EXAD87-DP_선언물성_0.8",
    ]
    assert swept[0]["point"]["step_file"] == swept[1]["point"]["step_file"]
    assert swept[0]["point"]["step_file"].startswith("shapes/")
    on_block = [
        [
            one["ref"]["code"]
            for one in point["conditions"]["materials"]
            if "블록" in one["apply_to"]
        ]
        for point in swept
    ]
    assert on_block == [["M-000158"], ["M-000138"]]
    # 받침판은 그대로 SECC — 한 바디에 재료 하나.
    for point in swept:
        plate = [
            one for one in point["conditions"]["materials"] if "받침판" in one["apply_to"]
        ]
        assert [one["ref"]["code"] for one in plate] == ["M-000138"]
    manifest = (sweep / "manifest.csv").read_text(encoding="utf-8-sig")
    assert "블록 재료" in manifest.splitlines()[0] and "AL5052H32DEMO_-_-" in manifest

    # ④ 조건 훑기 — 네 점이 한 형상을 나눠 쓰고, 접촉 종류 · 블록 탄성계수만 다르다.
    combos = _points(combo)
    assert len(combos) == 4 and len({one["point"]["step_file"] for one in combos}) == 1
    for point in combos:
        params = point["point"]["params"]
        conditions = point["conditions"]
        assert conditions["contacts"][0]["type"] == params["접촉 종류"]
        # 인자가 아닌 도면 변수(압력)와 정수 칸의 식(모드 수)도 풀린다.
        assert conditions["loads"][0]["magnitude"] == pytest.approx(1.5)
        assert conditions["analysis"]["modes"] == 10
        block = next(m for m in conditions["materials"] if "블록" in m["apply_to"])
        support = next(m for m in conditions["materials"] if "받침판" in m["apply_to"])
        youngs = next(
            r
            for r in block["converted"]["properties"]
            if r["key"] == "mechanical.youngs_modulus"
        )
        original = next(
            one for one in block["payload"]["declared_properties"] if one["item"] == "탄성계수"
        )["points"][0]["value_si"]
        # mm · N · t 로 옮긴 값(MPa)에 배율 — 원본(payload, Pa)은 그대로.
        assert youngs["points"][0]["value"] == pytest.approx(
            original / 1e6 * params["블록 탄성계수 배율"]
        )
        assert block["converted"]["scaled"] == {"탄성계수": params["블록 탄성계수 배율"]}
        assert "scaled" not in support["converted"]
        # 물성 사전이 있어 표준 열쇠가 붙고, 탄성계수를 「없다」 고 하지 않는다.
        assert "missing_structural" not in block["converted"]

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out)
        target.mkdir(parents=True, exist_ok=True)
        for folder in (two, hole, sweep, combo):
            # 폴더 이름의 끝(스터디 id 여덟 자리)은 돌릴 때마다 달라진다 — 이름만 남긴다.
            name = folder.name.rsplit("-", 1)[0]
            shutil.rmtree(target / name, ignore_errors=True)
            shutil.copytree(folder, target / name)


#: ⑦ **기준정보가 이어진 DOE** — 「조건_두바디_두재료」 를 작업으로 그려 부품으로 등록하고,
#: 그 부품의 「적용 모델」 에 기본 모델 「P5 플립」 을, 작업에 태그 둘(일반 태그 「본딩」 ·
#: 「시험 목적」 타입의 「강성 검토」)을 이었다. `study.json` 의 `ontology` 가 차는 모양을
#: 받는 쪽이 보게(온톨로지 이식 E 단계, 2026-10-26). 다른 픽스처는 대상 작업이 없어 빈 칸이다.
LINKED: dict[str, Any] = {**TWO_BODIES, "name": "기준정보_태그_적용모델"}


def test_기준정보_픽스처_태그와_적용_모델이_실린다(
    client: TestClient, member: Signed, admin: Signed, export_root: Path
) -> None:
    def ok(response: Any) -> Any:
        assert response.status_code in (200, 201, 202), response.text
        return response.json()

    # 관리자가 정의를 둔다 — 부품 원 표 타입은 태그의 기본 정의가 만든다.
    ok(client.get("/api/tags/types", headers=admin.headers))
    ok(
        client.post(
            "/api/ontology/types",
            json={"slug": "base_model", "label": "기본 모델", "key_policy": "optional"},
            headers=admin.headers,
        )
    )
    ok(
        client.post(
            "/api/ontology/relation-types",
            json={
                "slug": "model_parts",
                "label": "사용 부품",
                "inverse_label": "적용 모델",
                "src_type_slugs": ["base_model"],
                "dst_type_slugs": ["cc_part"],
            },
            headers=admin.headers,
        )
    )
    phone = ok(
        client.post(
            "/api/objects/base_model",
            json={"label": "P5 플립", "key": "SM-P500"},
            headers=admin.headers,
        )
    )
    ok(
        client.post(
            "/api/ontology/types",
            json={"slug": "test_purpose", "label": "시험 목적", "kind_class": "reference"},
            headers=admin.headers,
        )
    )
    grow = {"mode": "grow"}
    ok(client.put("/api/tags/settings/test_purpose", json=grow, headers=admin.headers))

    # 사람이 작업을 그려 부품으로 등록하고, 태그 · 적용 모델을 잇는다.
    work = ok(
        client.post(
            "/api/works",
            json={"name": "두바디 본딩 조립", "kind": "part", "recipe": TWO_BODIES["recipe"]},
            headers=member.headers,
        )
    )
    part = ok(
        client.post(f"/api/works/{work['id']}/promote/part", json={}, headers=member.headers)
    )["part_id"]
    ok(
        client.post(
            f"/api/parts/{part}/ontology/links",
            json={"relation": "model_parts", "object_id": phone["id"]},
            headers=member.headers,
        )
    )
    tagged = f"/api/tags/work/{work['id']}"
    ok(client.post(tagged, json={"label": "본딩"}, headers=member.headers))
    purpose = {"type_slug": "test_purpose", "label": "강성 검토"}
    ok(client.post(tagged, json=purpose, headers=member.headers))

    folder = _export(client, member, export_root, {**LINKED, "work_id": work["id"]})
    written = json.loads((folder / "study.json").read_text(encoding="utf-8"))["ontology"]
    tags = [(one["label"], one["type_slug"], one["type_label"]) for one in written["tags"]]
    assert tags == [
        ("본딩", "cc_tag", "일반 태그"),
        ("강성 검토", "test_purpose", "시험 목적"),
    ]
    [link] = written["links"]
    assert link["on"] == {"kind": "part", "id": part, "name": "두바디 본딩 조립"}
    assert (link["relation"], link["relation_label"]) == ("model_parts", "적용 모델")
    assert (link["label"], link["key"]) == ("P5 플립", "SM-P500")
    assert link["type_slug"] == "base_model"
    readme = (folder / "README.txt").read_text(encoding="utf-8")
    assert "  - 태그: 강성 검토 (시험 목적)" in readme
    assert "  - 두바디 본딩 조립 — 적용 모델: P5 플립 [SM-P500]" in readme
    # 형상 · 조건은 「조건_두바디_두재료」 와 같다 — 기준정보만 더 실렸다.
    assert [len(point["bodies"]) for point in _points(folder)] == [2, 2]
    _copy_fixture(folder)


def test_DOE_는_조건을_안_주면_작업의_현재_조건을_싣는다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    """화면 · MCP 가 조건을 따로 실어 보내지 않아 DOE 폴더에 조건이 빠지고 있었다."""
    work = client.post(
        "/api/works",
        json={"name": "조건 따라가기", "recipe": TWO_BODIES["recipe"]},
        headers=member.headers,
    ).json()
    saved = client.put(
        f"/api/works/{work['id']}/versions/1/conditions",
        json={"conditions": TWO_BODIES["conditions"]},
        headers=member.headers,
    )
    assert saved.status_code == 200, saved.text
    study = {
        "name": "조건 따라가기",
        "recipe": TWO_BODIES["recipe"],
        "factors": TWO_BODIES["factors"],
        "work_id": work["id"],
    }
    made = client.post("/api/doe", json=study, headers=member.headers)
    assert made.status_code == 201, made.text
    assert made.json()["conditions"]["contacts"][0]["name"] == "블록-판"
    # 재료 인자도 작업의 조건에서 후보를 찾는다.
    swept = client.post(
        "/api/doe",
        json={**study, "name": "작업 재료 훑기", "factors": MATERIAL_SWEEP["factors"]},
        headers=member.headers,
    )
    assert swept.status_code == 201, swept.text
    # 빈 한 벌을 주면 형상만 훑는다.
    bare = client.post(
        "/api/doe", json={**study, "name": "형상만", "conditions": {}}, headers=member.headers
    )
    assert bare.status_code == 201 and bare.json()["conditions"] == {}


def test_재료_인자는_조건에_담긴_재료와_도면의_바디만_받는다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    def create(factor: dict[str, Any], conditions: dict[str, Any] | None = None) -> Any:
        body = {
            **MATERIAL_SWEEP,
            "factors": [factor],
            "conditions": TWO_BODIES["conditions"] if conditions is None else conditions,
        }
        return client.post("/api/doe", json=body, headers=member.headers)

    base = MATERIAL_SWEEP["factors"][0]
    bad = create({**base, "values": ["없는재료"]})
    assert bad.status_code >= 400 and "조건에 없습니다" in bad.text
    bad = create({**base, "bodies": ["다리"]})
    assert bad.status_code >= 400 and "도면에 없는 바디" in bad.text
    bad = create(base, conditions={})
    assert bad.status_code >= 400 and "조건에 재료가 없습니다" in bad.text


def test_남의_작업의_조건은_DOE_로_가져오지_못한다(
    client: TestClient, member: Signed, db: Session, export_root: Path
) -> None:
    """조건에는 그 사람의 물성 · 하중이 들어 있다 — 작업 id 만 알면 가져가게 두지 않는다."""
    from tests.api.conftest import _login, make_user

    work = client.post(
        "/api/works",
        json={"name": "내 것", "recipe": TWO_BODIES["recipe"]},
        headers=member.headers,
    ).json()
    other = make_user(db, label="other", is_system_admin=False)
    headers = {"Authorization": f"Bearer {_login(client, other.email)}"}
    got = client.post(
        "/api/doe",
        json={
            "name": "남의 조건",
            "recipe": TWO_BODIES["recipe"],
            "factors": TWO_BODIES["factors"],
            "work_id": work["id"],
        },
        headers=headers,
    )
    assert got.status_code == 403, got.text


def test_고르기_배율_인자가_틀리면_만들기_전에_말한다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    def create(factor: dict[str, Any]) -> Any:
        body = {**CONDITION_SWEEP, "name": "틀린 인자", "factors": [factor]}
        return client.post("/api/doe", json=body, headers=member.headers)

    choice = CONDITION_SWEEP["factors"][0]
    bad = create({**choice, "target": {**choice["target"], "item": "없는접촉"}})
    assert bad.status_code >= 400 and "없는접촉" in bad.text
    bad = create({**choice, "values": ["bonded", "sticky"]})
    assert bad.status_code >= 400 and "sticky" in bad.text
    scale = CONDITION_SWEEP["factors"][1]
    bad = create({**scale, "property": "없는물성"})
    assert bad.status_code >= 400 and "없는물성" in bad.text
    # 조건의 식이 도면에 없는 이름을 부르면 설계점을 만들기 전에 말한다.
    broken = {
        **CONDITION_SWEEP,
        "name": "모르는 이름",
        "conditions": {
            **CONDITION_SWEEP["conditions"],
            "loads": [{**CONDITION_SWEEP["conditions"]["loads"][0], "magnitude": "=없는것"}],
        },
    }
    bad = client.post("/api/doe", json=broken, headers=member.headers)
    assert bad.status_code >= 400 and "없는것" in bad.text


def test_재료를_훑는_바디의_배율은_후보마다_그_물성이_있어야_한다(
    client: TestClient, member: Signed, export_root: Path
) -> None:
    """SECC(선언 물성)에는 항복강도가 없다 — 그 후보에서 배율이 조용히 빠지지 않게 막는다."""
    body = {
        **MATERIAL_SWEEP,
        "name": "항복강도 배율",
        "factors": [
            *MATERIAL_SWEEP["factors"],
            {
                "name": "항복강도 배율",
                "mode": "scale",
                "bodies": ["블록"],
                "property": "항복강도",
                "values": [0.9, 1.1],
            },
        ],
    }
    got = client.post("/api/doe", json=body, headers=member.headers)
    assert got.status_code >= 400, got.text
    assert "SECC" in got.text and "항복강도" in got.text
    # 둘 다 가진 물성(탄성계수)이면 된다.
    body["factors"][1] = {**body["factors"][1], "property": "탄성계수"}
    assert client.post("/api/doe", json=body, headers=member.headers).status_code == 201


# --- 셸 모델(시트 바디) — SimEngBay 의 부탁, 2026-10-15 ---------------------------------
#
# 두께 없는 시트 STEP 을 **올려서**(사람이 하는 그대로) 그 작업을 「설계 하나」 로 내보낸다.
# 받는 쪽은 본 형상(pNNNN.step)의 시트를 넓이 · 무게중심으로 찾아 빼고 중간면(_mid.step)의
# 셸로 짓는다 — gmsh · Mechanical 이 본 형상의 시트를 실제로 어떻게 읽는지 이 셋으로 본다.
# 매처가 아직 면 · 점만 알아(모서리는 모른다) 고정 · 하중은 모두 **면**에 건다.

#: 시트 판 — 폭 20(y 0 ~ 20), 높이 z, 면을 x 에서 나눈다(이음 엣지를 함께 쓰게 꿰맨다).
SHEET_WIDTH = 20.0
SHEET_THICKNESS = 1.2
SHEET_PRESSURE = 0.001  # MPa — 처짐이 L 의 0.3 % 로 선형에 머문다


def _sheet(cuts: list[float], z: float = 0.0) -> Any:
    from itertools import pairwise

    from build123d import Face, Shell, Wire

    faces = [
        Face(
            Wire.make_polygon(
                [(x0, 0, z), (x1, 0, z), (x1, SHEET_WIDTH, z), (x0, SHEET_WIDTH, z)],
                close=True,
            )
        )
        for x0, x1 in pairwise(cuts)
    ]
    return Shell(faces)


def _upload(client: TestClient, member: Signed, tmp_path: Path, shape: Any, name: str) -> Any:
    """STEP 으로 쓰고 「STEP 에서 시작」 으로 올린다 — 그 작업의 레시피(`import_step`)를
    돌려준다. 조립의 구성품 이름은 STEP 의 이름 그대로라 ASCII 로 붙인다(한글은 STEP 에서
    깨진다)."""
    from build123d import export_step

    path = tmp_path / f"{name}.step"
    assert export_step(shape, str(path))
    with path.open("rb") as stream:
        got = client.post(
            "/api/works/from-step",
            files={"file": (path.name, stream, "application/step")},
            headers=member.headers,
        )
    assert got.status_code == 201, got.text
    work = got.json()
    assert work["current"]["job"]["status"] == "done", work["current"]["job"]["error"]
    return work["current"]["recipe"]


def _sheet_conditions(thickness: float | None) -> dict[str, Any]:
    shell: dict[str, Any] = {
        "name": "전체",
        "representation": "shell",
        "mesh": {"element_size": 2},
    }
    if thickness is not None:
        shell["thickness"] = thickness
    return {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("물림 띠", {"near": [5, 10, 0]}),
            _face("하중면", {"near": [55, 10, 0]}),
        ],
        "materials": [_material("M-000138", ["전체"])],
        "constraints": [{"name": "물림", "type": "fixed_support", "on": "물림 띠"}],
        "loads": [{"name": "누름", "type": "pressure", "on": "하중면",
                   "magnitude": SHEET_PRESSURE, "direction": "normal"}],
        "body_settings": [shell],
        "analysis": {"type": "static"},
    }  # fmt: skip


def _copy_fixture(folder: Path) -> None:
    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / folder.name.rsplit("-", 1)[0]
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)


def test_셸모델_시트_외팔보_픽스처(
    client: TestClient, member: Signed, export_root: Path, tmp_path: Path
) -> None:
    """⑧ 시트 하나(100 x 20)를 물림 띠(x 0 ~ 10)와 나머지(x 10 ~ 100)로. 띠를 고정하고 나머지에
    압력 — 손셈은 README(외팔보 L 90 · qL⁴/8EI)."""
    recipe = _upload(client, member, tmp_path, _sheet([0, 10, 100]), "sheet_cantilever")
    study = {"name": "셸모델_시트외팔보", "recipe": recipe, "factors": [],
             "conditions": _sheet_conditions(SHEET_THICKNESS)}  # fmt: skip
    folder = _export(client, member, export_root, study)
    (point,) = _points(folder)
    assert point["unresolved"] == []
    (body,) = point["bodies"]
    assert body["name"] == "전체" and body["kind"] == "sheet" and body["volume"] == 0
    assert body["area"] == pytest.approx(100 * SHEET_WIDTH)
    mid = point["midsurface"]
    (shell,) = mid["bodies"]
    assert shell["source"] == "sheet" and shell["thickness"] == SHEET_THICKNESS
    assert shell["area"] == pytest.approx(100 * SHEET_WIDTH) and "failed" not in mid
    assert (folder / mid["step_file"]).exists()
    # 영역 — 면 그대로가 중간면의 면이다(겉면 → t/2 안쪽이 아니다).
    strip, load = _only(point["regions"], "물림 띠"), _only(point["regions"], "하중면")
    assert strip["area"] == pytest.approx(10 * SHEET_WIDTH)
    assert load["area"] == pytest.approx(90 * SHEET_WIDTH)
    (mid_load,) = load["mid"]
    assert mid_load["face"]["area"] == pytest.approx(load["area"])
    assert mid_load["face"]["normal"] == [0.0, 0.0, 1.0]
    settings = point["conditions"]["body_settings"][0]
    assert settings["thickness"] == SHEET_THICKNESS
    _copy_fixture(folder)


#: 모서리 외팔보 — 시트(100 x 20)의 x 80 · y 10 에 반지름 4 구멍. 보 이론으로 처짐을 +0.5 % 만
#: 바꾸는 자리다(구멍 없는 판정값 0.5535 mm 의 ±3 % 안).
EDGE_HOLE = (80.0, SHEET_WIDTH / 2, 4.0)


def _holed_sheet() -> Any:
    from build123d import Circle, Pos, Rectangle, Shell

    x, y, radius = EDGE_HOLE
    plate = Pos(50, SHEET_WIDTH / 2) * Rectangle(100, SHEET_WIDTH) - Pos(x, y) * Circle(radius)
    return Shell(plate.faces())


def _edge(name: str, select: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "entity": "edge", "select": {"what": "edges", **select}}


def test_셸모델_시트_외팔보_모서리_픽스처(
    client: TestClient, member: Signed, export_root: Path, tmp_path: Path
) -> None:
    """⑧-2 시트(100 x 20, 구멍 하나)의 **모서리**에 건다 — 뿌리 모서리(x 0) 고정, 끝 모서리
    (x 100)에 힘 1 N, 끝 모서리와 구멍 둘레에 요소 크기. 엣지 그룹 셋(직선 둘 · 닫힌 원 하나)을
    받는 쪽이 중점 · 길이 · 반지름으로 짝짓는다(SimEngBay v0.48.0). 손셈은 README(PL³/3EI)."""
    recipe = _upload(client, member, tmp_path, _holed_sheet(), "sheet_edges")
    x, y, radius = EDGE_HOLE
    conditions = {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _edge("뿌리", {"kind": "line", "axis": "y", "near": [0, y, 0]}),
            _edge("끝", {"kind": "line", "axis": "y", "near": [100, y, 0]}),
            _edge("구멍 둘레", {"kind": "circle", "radius": radius}),
        ],
        "materials": [_material("M-000138", ["전체"])],
        "constraints": [{"name": "뿌리 고정", "type": "fixed_support", "on": "뿌리"}],
        "loads": [{"name": "끝 힘", "type": "force", "on": "끝", "magnitude": 1,
                   "direction": [0, 0, -1]}],
        "mesh_hints": [{"on": "끝", "element_size": 0.5},
                       {"on": "구멍 둘레", "element_size": 1}],
        "body_settings": [{"name": "전체", "representation": "shell",
                           "thickness": SHEET_THICKNESS, "mesh": {"element_size": 2}}],
        "analysis": {"type": "static"},
    }  # fmt: skip
    study = {"name": "셸모델_시트외팔보_모서리", "recipe": recipe, "factors": [],
             "conditions": conditions}  # fmt: skip
    folder = _export(client, member, export_root, study)
    (point,) = _points(folder)
    assert point["unresolved"] == []
    (body,) = point["bodies"]
    assert body["kind"] == "sheet" and body["volume"] == 0
    assert body["area"] == pytest.approx(100 * SHEET_WIDTH - math.pi * radius**2, abs=0.01)
    # 엣지 그룹 — 그룹마다 모서리 하나. 시트는 그 자체가 중간면이라 `mid` 의 모서리도 같다.
    for name, at in (("뿌리", [0.0, y, 0.0]), ("끝", [100.0, y, 0.0])):
        (line,) = point["regions"][name]
        assert line["midpoint"] == at and line["length"] == SHEET_WIDTH
        assert "radius" not in line
        assert line["mid"] == [{"edge": {"midpoint": at, "length": SHEET_WIDTH}}]
    (rim,) = point["regions"]["구멍 둘레"]
    assert rim["radius"] == radius
    assert rim["length"] == pytest.approx(2 * math.pi * radius, abs=0.001)
    # 닫힌 원의 중점은 원 위의 한 점이다 — 받는 쪽은 「그 점이 원 위에 있나」 로 본다.
    assert math.dist(rim["midpoint"], [x, y, 0.0]) == pytest.approx(radius, abs=0.001)
    fingerprint = {key: rim[key] for key in ("midpoint", "length", "radius")}
    assert rim["mid"] == [{"edge": fingerprint}]
    got = point["conditions"]
    assert [(one["on"], one["element_size"]) for one in got["mesh_hints"]] == [
        ("끝", 0.5),
        ("구멍 둘레", 1),
    ]
    assert got["loads"][0]["magnitude"] == 1 and got["loads"][0]["on"] == "끝"
    _copy_fixture(folder)


def test_셸모델_시트_받침_조립_픽스처(
    client: TestClient, member: Signed, export_root: Path, tmp_path: Path
) -> None:
    """⑨ 솔리드 받침(20 x 20 x 10) 윗면에 시트(z 10, 접착 띠 x 0 ~ 20 · 나머지 x 20 ~ 100)를
    본딩. 받침 바닥 고정, 나머지 면에 압력. 솔리드는 부피로, 시트는 넓이로 짝지어지는지
    본다."""
    from build123d import Box, Compound, Pos

    base = Pos(10, 10, 5) * Box(20, 20, 10)
    base.label = "base"
    skin = _sheet([0, 20, 100], z=10)
    skin.label = "skin"
    assembly = Compound(children=[base, skin])
    recipe = _upload(client, member, tmp_path, assembly, "sheet_on_base")
    conditions = {
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            _face("받침 바닥", {"body": "base", "normal": [0, 0, -1]}),
            _face("받침 윗면", {"body": "base", "normal": [0, 0, 1]}),
            _face("접착 띠", {"body": "skin", "near": [10, 10, 10]}),
            _face("하중면", {"body": "skin", "near": [60, 10, 10]}),
        ],
        "materials": [_material("M-000138", ["base", "skin"])],
        "constraints": [{"name": "바닥 고정", "type": "fixed_support", "on": "받침 바닥"}],
        "loads": [{"name": "누름", "type": "pressure", "on": "하중면",
                   "magnitude": SHEET_PRESSURE, "direction": "normal"}],
        "contacts": [{"name": "시트 접착", "type": "bonded", "source": "접착 띠",
                      "target": "받침 윗면"}],
        "body_settings": [
            {"name": "skin", "representation": "shell", "thickness": SHEET_THICKNESS,
             "mesh": {"element_size": 2}},
            {"name": "base", "mesh": {"element_size": 4}},
        ],
        "analysis": {"type": "static"},
    }  # fmt: skip
    study = {"name": "셸모델_시트받침조립", "recipe": recipe, "factors": [],
             "conditions": conditions}  # fmt: skip
    folder = _export(client, member, export_root, study)
    (point,) = _points(folder)
    assert point["unresolved"] == []
    bodies = {one["name"]: one for one in point["bodies"]}
    assert bodies["base"]["kind"] == "solid"
    assert bodies["base"]["volume"] == pytest.approx(4000)
    assert bodies["skin"]["kind"] == "sheet" and bodies["skin"]["volume"] == 0
    assert bodies["skin"]["area"] == pytest.approx(100 * SHEET_WIDTH)
    # 넓이 무게중심 — 중간면 요약과 같은 자리라야 받는 쪽이 짝짓는다(엣지 길이로 재면 45.714).
    assert bodies["skin"]["centroid"] == [50.0, 10.0, 10.0]
    mid = point["midsurface"]
    # 중간면은 시트만 — 받침은 솔리드라 쉘로 고르지 않았다.
    assert [(one["name"], one["source"]) for one in mid["bodies"]] == [("skin", "sheet")]
    assert mid["bodies"][0]["step_product"] == bodies["skin"]["step_product"]
    assert mid["bodies"][0]["centroid"] == bodies["skin"]["centroid"]
    regions = point["regions"]
    assert _only(regions, "접착 띠")["body"] == "skin"
    assert _only(regions, "받침 윗면")["body"] == "base"
    assert _only(regions, "하중면")["area"] == pytest.approx(80 * SHEET_WIDTH)
    assert "mid" not in _only(regions, "받침 바닥")  # 솔리드 파트에는 붙지 않는다
    _copy_fixture(folder)


def test_셸모델_두께_없는_시트_픽스처(
    client: TestClient, member: Signed, export_root: Path, tmp_path: Path
) -> None:
    """⑩ ⑧ 에서 두께만 뺐다 — 중간면을 지을 수 없다는 것이 `midsurface.failed` 로 나간다(받는
    쪽은 그 점을 실패로 보고한다)."""
    recipe = _upload(client, member, tmp_path, _sheet([0, 10, 100]), "sheet_no_thickness")
    study = {"name": "셸모델_두께없음", "recipe": recipe, "factors": [],
             "conditions": _sheet_conditions(None)}  # fmt: skip
    folder = _export(client, member, export_root, study)
    (point,) = _points(folder)
    mid = point["midsurface"]
    assert "step_file" not in mid and "bodies" not in mid
    (failed,) = mid["failed"]
    assert failed["name"] == "전체" and "두께" in failed["error"]
    assert point["conditions"]["body_settings"][0]["thickness"] is None
    _copy_fixture(folder)


def _halved_plate() -> Any:
    """판 80 x 50 x 10(x 0 ~ 80 · y ±25 · z 0 ~ 10)에 관통 구멍 ⌀12(20, 0)와 모서리에 걸친
    반쪽 구멍 ⌀10(60, 25). **닫힌 원통면(관통 구멍)만 반쪽 둘로 가른다** — 상용 CAD 의 STEP 이
    흔히 이렇고, STEP 을 오가도 남는다. 모서리 반쪽 구멍은 처음부터 열린 반쪽 하나다."""
    from build123d import Align, Box, Cylinder, Pos, Solid
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed

    bottom = (Align.CENTER, Align.CENTER, Align.MIN)
    plate = Box(80, 50, 10, align=(Align.MIN, Align.CENTER, Align.MIN))
    plate -= Pos(20, 0, 0) * Cylinder(6, 10, align=bottom)
    plate -= Pos(60, 25, 0) * Cylinder(5, 10, align=bottom)
    divide = ShapeUpgrade_ShapeDivideClosed(plate.wrapped)
    divide.SetNbSplitPoints(1)
    divide.Perform()
    return Solid(divide.Result())


#: ⑪ **반쪽 원통면** — 갈린 관통 구멍 둘을 한 그룹에. 원통 지지 · 베어링 하중 · `cs_origin`
#: 원격 변위가 모두 그 그룹이라 두 솔버가 축 자리를 대조한다(SimEngBay 요청, 2026-11-01).
HALVED_CONDITIONS: dict[str, Any] = {
    "units": {"system": "mm_n_tonne"},
    "named_selections": [
        _face("구멍", {"kind": "cylinder", "radius": 6}),
        _face("모서리 반쪽 구멍", {"kind": "cylinder", "radius": 5}),
    ],
    "coordinate_systems": [{"name": "구멍 축", "on": "구멍"}],
    "materials": [_material("M-000138", ["전체"])],
    "constraints": [
        {"name": "핀", "type": "cylindrical", "on": "구멍", "tangential": "free"},
        # 축 위의 원격점을 그 자리에 두고 0.5° 돌린다 — 원격점이 축 위면 원통 지지(반지름
        # 고정 · 접선 자유)와 어긋나지 않아 판이 강체로 돈다. 축 밖이면 서로 싸운다.
        {"name": "축 돌림", "type": "remote_displacement", "on": "구멍", "cs": "구멍 축",
         "location": "cs_origin", "x": 0, "y": 0, "rz": 0.5},
    ],
    "loads": [
        {"name": "핀 하중", "type": "bearing", "on": "구멍", "magnitude": 1000,
         "direction": [0, -1, 0]},
        {"name": "홈 누름", "type": "pressure", "on": "모서리 반쪽 구멍", "magnitude": 1.0,
         "direction": "normal"},
    ],
    "mesh_hints": [{"on": "구멍", "element_size": 1.5}],
    "analysis": {"type": "static"},
}  # fmt: skip


def test_반쪽_구멍_픽스처_축_위의_점과_넓이_무게중심(
    client: TestClient, member: Signed, export_root: Path, tmp_path: Path
) -> None:
    """⑪ 곡면 지문의 `centroid` 는 **넓이 무게중심**(Mechanical 이 내는 것)이고, 회전면에는
    축 위의 점 `axis_at` 이 따로 있다. 좌표계는 그 점에 선다 — 반쪽 원통면의 넓이 무게중심은
    축에서 2r/π 밖이다."""
    import math

    recipe = _upload(client, member, tmp_path, _halved_plate(), "halved_hole")
    study = {"name": "조건_반쪽구멍", "recipe": recipe, "factors": [],
             "conditions": HALVED_CONDITIONS}  # fmt: skip
    folder = _export(client, member, export_root, study)
    (point,) = _points(folder)
    assert point["unresolved"] == []

    halves = point["regions"]["구멍"]
    assert len(halves) == 2
    for one in halves:
        assert one["radius"] == pytest.approx(6.0)
        assert one["area"] == pytest.approx(math.pi * 6 * 10, abs=0.01)  # 188.50
        assert one["axis_at"] == pytest.approx([20.0, 0.0, 5.0], abs=1e-3)
        off = math.dist(one["centroid"][:2], [20.0, 0.0])
        assert off == pytest.approx(2 * 6 / math.pi, abs=1e-3)  # 3.820 — 축 밖

    (notch,) = point["regions"]["모서리 반쪽 구멍"]
    assert notch["radius"] == pytest.approx(5.0)
    assert notch["area"] == pytest.approx(math.pi * 5 * 10, abs=0.01)  # 157.08
    assert notch["axis_at"] == pytest.approx([60.0, 25.0, 5.0], abs=1e-3)
    assert notch["centroid"] == pytest.approx([60.0, 25 - 2 * 5 / math.pi, 5.0], abs=1e-3)

    (frame,) = [one for one in point["coordinate_systems"] if one["name"] == "구멍 축"]
    assert frame["origin"] == pytest.approx([20.0, 0.0, 5.0], abs=1e-3)
    assert abs(frame["z"][2]) == pytest.approx(1.0)
    _copy_fixture(folder)


#: ⑨ **자동 파이프라인**(ADR 0016) — 「조건_두바디_두재료」 의 도면 · 조건을 과제
#: `FAKE-TASK-001` 에 태그로 이은 작업으로, 엔진이 부르는 차례(`auto_profiles` → `auto_check` →
#: `auto_submit` → 저절로 내보내기 → `auto_status` → `auto_result`)를 끝까지 돈다. 폴더는 실제
#: 내보내기가 쓴 그대로이고(`study.json` 의 `auto`), 그때의 답(백엔드 JSON = MCP 성공 답)을 옆
#: 폴더에 둔다. SimEngBay 는 봉투의 `compcore_study` 위치(스터디 id)로 이 폴더를 찾는다.
AUTO_PROFILE = "two-body-thickness"
AUTO_SUBJECT = {"project": "FAKE-TASK-001", "revision": "dv1"}


def test_자동_파이프라인_픽스처_엔진의_차례를_끝까지(
    client: TestClient,
    db: Session,
    admin: Signed,
    member: Signed,
    export_root: Path,
    service_token: dict[str, str],  # noqa: F811
) -> None:
    from app.modules.autopipe import services as autopipe
    from app.modules.objects.models import ObjectInstance, ObjectLink
    from app.modules.ontology.models import ObjectType

    def ok(response: Any) -> Any:
        assert response.status_code in (200, 201), response.text
        return response.json()

    export_root.mkdir(parents=True, exist_ok=True)
    (export_root / ".compcore-share").write_text("", encoding="utf-8")
    body = {"factors": TWO_BODIES["factors"], "method": "factorial", "seed": 1}
    ok(
        client.post(
            "/api/auto/admin/profiles",
            headers=admin.headers,
            json={"slug": AUTO_PROFILE, "title": "두바디 판 두께 훑기", "body": body},
        )
    )
    ok(
        client.post(
            f"/api/auto/admin/profiles/{AUTO_PROFILE}/enabled",
            headers=admin.headers,
            json={"enabled": True},
        )
    )
    # PLM 사본의 과제 하나와, 거기에 태그로 이은 작업 하나.
    kind = ObjectType(slug="plm_task", label="과제", key_policy="required")
    db.add(kind)
    db.flush()
    task = ObjectInstance(
        type_id=kind.id, key=AUTO_SUBJECT["project"], label="가짜 과제(시험)"
    )
    db.add(task)
    db.commit()
    work = ok(
        client.post(
            "/api/works",
            json={"name": "두바디 본딩 조립", "kind": "part", "recipe": TWO_BODIES["recipe"]},
            headers=member.headers,
        )
    )
    ok(
        client.put(
            f"/api/works/{work['id']}/versions/1/conditions",
            json={"conditions": TWO_BODIES["conditions"]},
            headers=member.headers,
        )
    )
    db.add(
        ObjectLink(
            src_type="cc_work",
            src_id=uuid.UUID(work["id"]),
            dst_type="plm_task",
            dst_id=task.id,
            relation="cc_tagged",
        )
    )
    db.commit()

    catalog = ok(client.get("/api/auto/profiles", headers=service_token))
    catalog["profiles"] = [one for one in catalog["profiles"] if one["id"] == AUTO_PROFILE]
    ask = {"subject": AUTO_SUBJECT, "profile": AUTO_PROFILE}
    checked = ok(client.post("/api/auto/check", json=ask, headers=service_token))
    assert checked["ready"] is True, checked["missing"]
    key = hashlib.sha256(b"compcore-fixture-auto").hexdigest()
    submitted = ok(
        client.post("/api/auto/submit", json={**ask, "idem_key": key}, headers=service_token)
    )
    assert submitted["created"] is True
    run_ref = submitted["run_ref"]
    assert autopipe.export_waiting(db) == {"exported": 1}
    status = ok(client.get(f"/api/auto/runs/{run_ref}/status", headers=service_token))
    result = ok(client.get(f"/api/auto/runs/{run_ref}/result", headers=service_token))
    assert status["state"] == "done" and status["progress"] == 1.0

    folder = next(one for one in export_root.iterdir() if one.is_dir())
    _same_places(folder, "자동_형상DOE")
    written = json.loads((folder / "study.json").read_text(encoding="utf-8"))
    assert written["id"] == run_ref
    assert written["auto"] == {
        "subject": {**AUTO_SUBJECT, "refs": {}},
        "profile": AUTO_PROFILE,
        "profile_version": 1,
    }
    assert written["work_id"] == work["id"] and written["created_at"]
    assert [len(point["bodies"]) for point in _points(folder)] == [2, 2]
    # 봉투의 스터디 id 가 폴더의 `study.json` id 다 — SimEngBay 가 그것으로 폴더를 찾는다.
    assert result["artifacts"] == [{"kind": "compcore_study", "location": run_ref}]
    assert result["subject"]["refs"] == {"compcore": work["id"]}
    assert result["inputs"] == checked["inputs"]

    out = os.environ.get("COMPCORE_FIXTURE_OUT")
    if out:
        target = Path(out) / "자동_형상DOE"
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(folder, target)
        answers = Path(out) / "자동_형상DOE_답"
        shutil.rmtree(answers, ignore_errors=True)
        answers.mkdir()
        for name, value in (
            ("auto_profiles", catalog),
            ("auto_check", checked),
            ("auto_submit", submitted),
            ("auto_status", status),
            ("auto_result", result),
        ):
            (answers / f"{name}.json").write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
