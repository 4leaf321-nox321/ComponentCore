"""다물체 동역학(③ 1단계, ADR 0014) — 해석 종류 · 받는 항목 · 케이스 · 파트 · 질량.

- 해석 케이스에서만 쓰고(v1 은 막는다) v2 로만 내보낸다.
- 다른 종류의 케이스와 섞지 않고 사슬에 들지 않는다.
- 구조용 칸(면 구속 · 면 하중 · 접촉)은 받지 않는다 — 중력 · 초기 속도만.
- 줄 없는 파트는 강체, 변형체 · 시트 바디는 막는다, 강체에는 밀도가 있어야 한다.
- 질량 · 관성은 형상의 기하 모멘트 x 조건의 밀도(내보내기 계).
"""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

import pytest

from app.core.conditions import (
    ConditionError,
    check_untargeted,
    is_multibody,
    multibody_densities,
    parse,
    resolve,
    rigid_settings,
    spec,
)
from app.core.conditions.capabilities import read
from app.core.conditions.registry import ANALYSES, analyses_with

STEEL: dict[str, Any] = {
    "ref": {"source": "matnexus", "code": "S", "name": "강"},
    "apply_to": ["전체"],
    "payload": {"density": 7850.0, "density_unit": "kg/m3"},
}
GRAVITY: dict[str, Any] = {"name": "중력", "type": "standard_earth_gravity"}
SPIN: dict[str, Any] = {
    "type": "velocity",
    "on": "전체",
    "vector": [0, 0, -100],
}


def _mechanism(*cases: dict[str, Any], **shared: Any) -> dict[str, Any]:
    """다물체 케이스들 — 공유 칸은 `shared` 로 덮는다."""
    made = {
        "schema_version": 2,
        "units": {"system": "mm_n_tonne"},
        "named_selections": [
            {"name": "윗면", "entity": "face", "select": {"what": "faces", "role": "top"}},
            {"name": "바닥", "entity": "face", "select": {"what": "faces", "role": "bottom"}},
        ],
        "materials": [STEEL],
        "cases": list(cases)
        or [
            {
                "name": "움직임",
                "analysis": {"type": "multibody", "end_time": 2.0},
                "loads": [GRAVITY],
            }
        ],
        **shared,
    }
    return deepcopy(made)


def _case(**analysis: Any) -> dict[str, Any]:
    return {"name": "움직임", "analysis": {"type": "multibody", "end_time": 1, **analysis}}


# ── 종류 ──────────────────────────────────────────────────────────────────


def test_등록부에_다물체가_있고_시간_칸만_쓴다() -> None:
    kind = ANALYSES["multibody"]
    assert kind.label == "다물체 동역학(기구)"
    assert kind.fields == ("end_time", "output_count", "max_time_step")
    assert analyses_with("max_time_step") == ["multibody"]
    assert "multibody" in analyses_with("end_time")
    fields = spec()["analysis"]["properties"]
    assert (fields["max_time_step"]["only_for"], fields["max_time_step"]["unit"]) == (
        ["multibody"],
        "s",
    )
    assert fields["type"]["labels"]["multibody"] == "다물체 동역학(기구)"


def test_v1_조건에는_다물체를_쓰지_않는다() -> None:
    with pytest.raises(
        ConditionError, match=r"^analysis: 다물체 동역학\(기구\)은\(는\) 해석 케이스"
    ):
        parse({"analysis": {"type": "multibody", "end_time": 1}})


@pytest.mark.parametrize(
    ("analysis", "message"),
    [
        ({"end_time": None}, r"다물체 동역학\(기구\)에 종료 시간이 없습니다"),
        ({"max_time_step": 0}, r"최대 시간 간격은 0보다 커야 합니다"),
        ({"output_count": 0}, r"결과 저장 횟수는 1 이상"),
    ],
)
def test_해석_설정의_값을_본다(analysis: dict[str, Any], message: str) -> None:
    with pytest.raises(ConditionError, match=message):
        parse(_mechanism(_case(**analysis)))


def test_중력과_초기_속도를_받고_v2_로만_내보낸다() -> None:
    raw = _mechanism(
        {
            **_case(max_time_step=0.001, output_count=200),
            "loads": [GRAVITY],
            "initial": [SPIN],
        }
    )
    parse(raw)
    with pytest.raises(
        ConditionError,
        match=r"케이스 ‘움직임’의 다물체 동역학\(기구\)은\(는\) 케이스가 있는 조건",
    ):
        resolve(raw, {})
    out = resolve(raw, {}, cases=True)
    assert out["schema_version"] == 2
    (case,) = out["cases"]
    # 그 종류의 칸만 — 모달의 모드 수 같은 것이 따라가지 않는다.
    assert case["analysis"] == {
        "type": "multibody",
        "end_time": 1,
        "output_count": 200,
        "max_time_step": 0.001,
    }


@pytest.mark.parametrize(
    ("group", "item", "message"),
    [
        (
            "constraints",
            {"name": "바닥", "type": "fixed_support", "on": "윗면"},
            r"^cases\[0\]\.constraints\[0\]: 고정 지지 ‘바닥’은\(는\) .*면 구속을 사용하지 "
            r"않습니다\. 파트는 조인트로",
        ),
        (
            "loads",
            {
                "name": "누름",
                "type": "force",
                "on": "윗면",
                "magnitude": 1,
                "direction": [0, 0, 1],
            },
            r"^cases\[0\]\.loads\[0\]: 힘 ‘누름’은\(는\) 다물체 동역학\(기구\) 해석에서는 "
            r"사용할 수 없습니다\. 다물체 동역학에서는 면에 거는 하중을",
        ),
        (
            "initial",
            {"type": "environment_temperature", "value": 22},
            r"^cases\[0\]\.initial\[0\]: .*초기조건은 초기 속도입니다",
        ),
    ],
)
def test_구조용_칸은_받지_않는다(group: str, item: dict[str, Any], message: str) -> None:
    case = _case()
    case[group] = [item]
    with pytest.raises(ConditionError, match=message):
        parse(_mechanism(case))


def test_접촉은_받지_않는다() -> None:
    raw = _mechanism(
        contacts=[{"name": "닿음", "type": "bonded", "source": "윗면", "target": "바닥"}]
    )
    with pytest.raises(ConditionError, match=r"다물체 동역학의 접촉은 아직 지원하지 않습니다"):
        parse(raw)


# ── 케이스 ────────────────────────────────────────────────────────────────


def test_다른_종류의_케이스와_섞지_않는다() -> None:
    modal = {"name": "고유", "analysis": {"type": "modal", "modes": 6}}
    with pytest.raises(
        ConditionError,
        match=r"^cases\[1\]\.analysis: 다물체 동역학\(기구\) 케이스\(‘움직임’\)가 있는 "
        r"조건에는 다른 해석 종류의 케이스를 둘 수 없습니다",
    ):
        parse(_mechanism(_case(), modal))
    # 다물체끼리는 여럿이어도 된다 — 케이스마다 작업 하나.
    parse(_mechanism(_case(), {**_case(), "name": "빠르게"}))


def test_사슬에_들지_않는다() -> None:
    after = {**_case(), "name": "뒤", "depends_on": "움직임"}
    with pytest.raises(
        ConditionError,
        match=r"^cases\[1\]: 다물체 동역학\(기구\) 케이스 ‘뒤’은\(는\) 다른 케이스와",
    ):
        parse(_mechanism(_case(), after))


# ── 파트 ──────────────────────────────────────────────────────────────────


def test_줄_없는_파트는_강체이고_변형체는_막는다() -> None:
    parse(_mechanism(), ["크랭크", "링크"])
    rigid = _mechanism(body_settings=[{"name": "링크", "behavior": "rigid"}])
    parse(rigid, ["크랭크", "링크"])
    # 화면은 거동을 늘 적는다 — 기본값 「변형체」 도 유연체로 읽고 막는다.
    flexible = _mechanism(body_settings=[{"name": "링크", "behavior": "deformable"}])
    with pytest.raises(
        ConditionError,
        match=r"^body_settings\[0\]: 다물체 동역학\(기구\)에서 파트 ‘링크’을\(를\) "
        r"변형체\(유연체\)로 둘 수 없습니다",
    ):
        parse(flexible, ["크랭크", "링크"])
    # 해석에서 뺀 파트는 상관없다.
    off = _mechanism(body_settings=[{"name": "링크", "suppressed": True}])
    parse(off, ["크랭크", "링크"])


def test_시트_바디는_막는다() -> None:
    with pytest.raises(ConditionError, match=r"파트 ‘판’은\(는\) 시트 바디\(셸 모델\)라"):
        parse(_mechanism(), ["판", "블록"], sheets={"판"})
    off = _mechanism(
        body_settings=[{"name": "판", "suppressed": True, "representation": "shell"}]
    )
    parse(off, ["판", "블록"], sheets={"판"})


def test_강체에는_밀도가_있어야_한다() -> None:
    bare = _mechanism(materials=[{**STEEL, "payload": {"values": []}}])
    with pytest.raises(ConditionError, match=r"^materials\[0\]: 재료 ‘강’에 밀도가 없습니다"):
        parse(bare)
    with pytest.raises(
        ConditionError, match=r"^materials\[0\]: 재료 ‘강’\(파트 ‘크랭크’\)에 밀도가 없습니다"
    ):
        parse(bare, ["크랭크"])
    nothing = _mechanism(materials=[{**STEEL, "apply_to": ["크랭크"]}])
    with pytest.raises(ConditionError, match=r"^materials: 파트 ‘링크’에 물성이 없습니다"):
        parse(nothing, ["크랭크", "링크"])
    # 구조 해석은 그대로 — 밀도 없는 재료도 저장된다(경고는 점 파일이).
    parse({"materials": [{**STEEL, "payload": {"values": []}}]})


# ── 내보내기 ──────────────────────────────────────────────────────────────


def test_내보낼_때_모든_파트의_거동을_적고_밀도를_고른다() -> None:
    raw = _mechanism(body_settings=[{"name": "링크", "suppressed": True}])
    out = resolve(raw, {}, cases=True)
    assert is_multibody(out) and is_multibody(raw)
    assert not is_multibody(resolve({"analysis": {"type": "modal"}}, {}))
    filled = rigid_settings(out, ["크랭크", "링크"])
    assert [
        (one["name"], one["behavior"], one["suppressed"]) for one in filled["body_settings"]
    ] == [
        ("링크", "deformable", True),
        ("크랭크", "rigid", False),
    ]
    # 내보내기 계의 밀도 — 해석에서 뺀 파트는 없다.
    assert multibody_densities(filled, ["크랭크", "링크"]) == {
        "크랭크": pytest.approx(7.85e-9)
    }
    si = resolve(_mechanism(units={"system": "si"}), {}, cases=True)
    assert multibody_densities(si, ["크랭크"]) == {"크랭크": pytest.approx(7850.0)}
    bare = deepcopy(out)
    bare["materials"][0]["converted"].pop("density")
    with pytest.raises(ConditionError, match=r"파트 ‘크랭크’의 재료에 밀도가 없습니다"):
        multibody_densities(bare, ["크랭크"])


def test_대상_솔버를_비운_다물체는_받는_솔버가_있어야_DOE() -> None:
    import json
    from pathlib import Path

    tables = read(
        json.loads(
            (
                Path(__file__).parents[1] / "fixtures" / "simengbay" / "capabilities_v038.json"
            ).read_text(encoding="utf-8")
        )
    )
    raw = _mechanism()
    with pytest.raises(
        ConditionError,
        match=r"^cases\[0\]\.analysis: 해석 쪽 능력표의 솔버\(‘calculix’, ‘ansys’\) 중 다물체 "
        r"동역학\(기구\) 해석을 받는 솔버가 없습니다",
    ):
        check_untargeted(parse(raw), tables)
    # 대상 솔버를 정하면 저장할 때 그 솔버의 표로 거른다.
    targeted = deepcopy(raw)
    targeted["cases"][0]["target"] = {"solver": "calculix"}
    with pytest.raises(ConditionError, match=r"다물체 동역학\(기구\) 해석을 받지 않습니다"):
        parse(targeted, capabilities=tables)


# ── 질량 · 관성 ───────────────────────────────────────────────────────────


def test_원통의_질량과_관성이_손셈과_맞는다() -> None:
    from app.core.recipe import evaluate
    from app.core.recipe import parse as parse_recipe
    from app.core.recipe.digest import body_mass, body_moments, scaled_mass

    shape = evaluate(
        parse_recipe({"nodes": [{"id": "축", "op": "cylinder", "radius": 10, "height": 40}]})
    ).shape
    density = 7.85e-9  # t/mm³
    got = body_mass(shape, density, "mm_n_tonne")
    m = density * math.pi * 10**2 * 40
    assert got["mass"] == pytest.approx(m, rel=1e-6)
    # 축은 Z — Izz = m r²/2, Ixx = Iyy = m(3r² + h²)/12, 곱관성 0.
    izz = m * 10**2 / 2
    ixx = m * (3 * 10**2 + 40**2) / 12
    assert got["inertia"][:3] == pytest.approx([ixx, ixx, izz], rel=1e-5)
    assert got["inertia"][3:] == pytest.approx([0, 0, 0], abs=1e-12)
    assert got["units"] == {"mass": "tonne", "length": "mm", "inertia": "tonne*mm^2"}
    # 프로세스를 건너는 길(기하 모멘트 → 밀도)이 같은 값을 낸다.
    assert scaled_mass(body_moments(shape), density, "mm_n_tonne") == got
    si = body_mass(shape, 7850.0, "si")
    assert si["mass"] == pytest.approx(m * 1e3, rel=1e-6)
    assert si["inertia"][2] == pytest.approx(izz * 1e3 * 1e-6, rel=1e-5)
