"""기구 칸(③ 2단계, ADR 0014) — 조인트 · 힘 요소 · 구동 · 바디 외력 · 시간 이력.

- 다물체에서만 쓰고, 다른 한 벌의 점 파일에는 실리지 않는다.
- 가리키는 파트 · 좌표계 · 조인트가 있고, 구동은 조인트가 허락하는 종류 · 단위다.
- 내보낼 때 값은 내보내기 계로(회전 구동은 적힌 단위 그대로), 곡선은 시간별 배율 표로.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from app.core.conditions import ConditionError, parse, resolve

STEEL: dict[str, Any] = {
    "ref": {"source": "matnexus", "code": "S", "name": "강"},
    "apply_to": ["전체"],
    "payload": {"density": 7850.0, "density_unit": "kg/m3"},
}
PARTS = ["크랭크", "링크"]
FRAMES: list[dict[str, Any]] = [
    {"name": "축A", "origin": [0, 0, 0]},
    {"name": "핀B", "origin": [40, 0, 0]},
    {"name": "끝", "origin": [160, 0, 0]},
]
JOINTS: list[dict[str, Any]] = [
    {
        "name": "크랭크 축",
        "type": "revolute",
        "base": "ground",
        "action": "크랭크",
        "cs": "축A",
    },
    {
        "name": "크랭크-링크",
        "type": "revolute",
        "base": "크랭크",
        "action": "링크",
        "cs": "핀B",
    },
]
SPRING: dict[str, Any] = {
    "name": "복귀 스프링",
    "type": "spring_damper",
    "base": "ground",
    "action": "링크",
    "base_at": "축A",
    "action_at": "끝",
    "stiffness": 5,
    "damping": 0.01,
    "preload": 2,
}
BUSHING: dict[str, Any] = {
    "name": "부싱",
    "type": "bushing",
    "base": "ground",
    "action": "크랭크",
    "cs": "핀B",
    "stiffness": [800, 800, 200],
    "rotational_stiffness": [5e4, 5e4, 1e4],
}
MOTOR: dict[str, Any] = {
    "name": "모터",
    "joint": "크랭크 축",
    "kind": "angular_velocity",
    "value": "=회전수 * 2 * pi / 60",
    "curve": "올리기",
}
PUSH: dict[str, Any] = {
    "name": "누름",
    "type": "force",
    "body": "링크",
    "cs": "끝",
    "magnitude": 200,
    "direction": [0, 0, -1],
}
HISTORIES: list[dict[str, Any]] = [
    {"type": "joint_reaction", "joint": "크랭크-링크"},
    {"type": "driver_effort", "driver": "모터"},
    {"type": "body_motion", "body": "링크", "at": "끝"},
]


def _mechanism(system: str = "mm_n_tonne", **case: Any) -> dict[str, Any]:
    made = {
        "schema_version": 2,
        "units": {"system": system},
        "materials": [STEEL],
        "coordinate_systems": FRAMES,
        "curves": [{"name": "올리기", "x": "time", "points": [[0, 0], [0.2, 1]]}],
        "joints": JOINTS,
        "force_elements": [SPRING, BUSHING],
        "cases": [
            {
                "name": "돌리기",
                "analysis": {"type": "multibody", "end_time": 2},
                "loads": [{"name": "중력", "type": "standard_earth_gravity"}],
                "drivers": [MOTOR],
                "body_loads": [PUSH],
                "histories": HISTORIES,
                **case,
            }
        ],
    }
    return deepcopy(made)


def test_기구를_저장하고_v2_로_내보낸다() -> None:
    raw = _mechanism()
    parse(raw, PARTS, [])
    out = resolve(raw, {"회전수": 60}, cases=True)
    assert [one["name"] for one in out["joints"]] == ["크랭크 축", "크랭크-링크"]
    (case,) = out["cases"]
    (motor,) = case["drivers"]
    # 식은 풀리고 곡선은 시간별 배율 표로 — 회전 구동은 적힌(비우면 rad/s) 단위 그대로.
    assert motor["value"] == pytest.approx(2 * 3.141592653589793)
    assert (motor["unit"], motor["time_table"]) == ("rad/s", [[0, 0], [0.2, 1]])
    assert "curve" not in motor
    assert case["body_loads"][0]["magnitude"] == 200
    assert case["histories"] == [
        {**one, **{k: "" for k in ("joint", "driver", "body", "at") if k not in one}}
        for one in HISTORIES
    ]
    # 다물체 선언에는 질량 · 관성 · 속도 · 감쇠 · 회전 강성의 이름이 더 있다.
    assert (out["units"]["inertia"], out["units"]["damping"]) == ("tonne*mm^2", "N.s/mm")


def test_SI_로_내보내면_차원대로_옮긴다() -> None:
    slide = {
        "name": "피스톤 구동",
        "joint": "미끄럼",
        "kind": "velocity",
        "value": 100,
    }
    raw = _mechanism("si", drivers=[MOTOR, slide])
    raw["joints"].append(
        {
            "name": "미끄럼",
            "type": "translational",
            "base": "ground",
            "action": "링크",
            "cs": "끝",
        }
    )
    raw["cases"][0]["body_loads"].append({**PUSH, "name": "비틂", "type": "torque"})
    out = resolve(raw, {"회전수": 60}, cases=True)
    spring, bushing = out["force_elements"]
    assert spring["stiffness"] == pytest.approx(5e3)  # N/mm → N/m
    assert spring["damping"] == pytest.approx(10)  # N·s/mm → N·s/m
    assert spring["preload"] == pytest.approx(2)
    assert bushing["rotational_stiffness"] == pytest.approx([50, 50, 10])  # N·mm/rad → N·m/rad
    (case,) = out["cases"]
    motor, piston = case["drivers"]
    assert motor["unit"] == "rad/s"
    assert (piston["value"], piston["unit"]) == (pytest.approx(0.1), "m/s")
    force, torque = case["body_loads"]
    assert (force["magnitude"], torque["magnitude"]) == (200, pytest.approx(0.2))
    assert out["units"]["rotational_stiffness"] == "N*m/rad"


def test_다른_한_벌에는_기구_칸이_없고_실리지_않는다() -> None:
    static = {"analysis": {"type": "static"}, "joints": JOINTS}
    with pytest.raises(
        ConditionError,
        match=r"^joints\[0\]: 조인트은\(는\) 다물체 동역학\(기구\) 해석에서만 사용합니다",
    ):
        parse(static)
    out = resolve({"analysis": {"type": "static"}}, {})
    assert not {"joints", "force_elements", "drivers", "body_loads", "histories"} & set(out)
    assert "inertia" not in out["units"]
    two = {
        "schema_version": 2,
        "cases": [
            {"name": "정적", "analysis": {"type": "static"}},
            {"name": "모달", "analysis": {"type": "modal"}},
        ],
    }
    out = resolve(two, {}, cases=True)
    assert "joints" not in out
    assert all("drivers" not in one and "histories" not in one for one in out["cases"])


def test_원통_조인트는_회전과_미끄럼을_하나씩_구동한다() -> None:
    raw = _mechanism()
    raw["joints"][0]["type"] = "cylindrical"
    raw["cases"][0]["drivers"] = [
        MOTOR,
        {
            "name": "밀기",
            "joint": "크랭크 축",
            "kind": "displacement",
            "value": 5,
            "curve": "올리기",
        },
    ]
    parse(raw, PARTS, [])
    raw["cases"][0]["drivers"].append(
        {"name": "또 돌리기", "joint": "크랭크 축", "kind": "angle", "value": 30}
    )
    with pytest.raises(
        ConditionError,
        match=r"^cases\[0\]\.drivers\[2\]: 조인트 ‘크랭크 축’의 회전은 이미 구동 ‘모터’",
    ):
        parse(raw, PARTS, [])


def _with(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    raw = _mechanism()
    at: Any = raw
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return raw


CASE = ("cases", 0)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (
            ("joints", 0, "base"),
            "크랭크",
            r"^joints\[0\]: 회전 조인트 ‘크랭크 축’의 기준 파트와 움직이는 파트가 같습니다",
        ),
        (
            ("joints", 1, "action"),
            "피스톤",
            r"^joints\[1\]: .*파트 ‘피스톤’이\(가\) 없습니다\(존재하는 파트: 링크, 크랭크\)",
        ),
        (
            ("joints", 0, "cs"),
            "global",
            r"^joints\[0\]: .*전역 좌표계로 둘 수 없습니다",
        ),
        (("joints", 0, "cs"), "없는", r"^joints\[0\]: .*좌표계 ‘없는’이\(가\) 없습니다"),
        (
            ("joints", 1, "name"),
            "크랭크 축",
            r"^joints\[1\]: 조인트 이름 ‘크랭크 축’이\(가\) 중복됩니다",
        ),
        (
            ("force_elements", 0, "stiffness"),
            None,
            r"^force_elements\[0\]: 스프링-댐퍼 ‘복귀 스프링’에 강성이\(가\) 없습니다",
        ),
        (
            ("force_elements", 0, "cs"),
            "핀B",
            r"^force_elements\[0\]: .*에는 좌표계\(cs\) · 회전 강성 · 회전 감쇠를 적지 "
            r"않습니다",
        ),
        (
            ("force_elements", 0, "free_length"),
            0,
            r"자유 길이는 0보다 커야 합니다",
        ),
        (
            ("force_elements", 1, "stiffness"),
            [800, 800],
            r"^force_elements\[1\]: 부싱 ‘부싱’의 강성은\(는\) X · Y · Z 성분 셋입니다",
        ),
        (
            ("force_elements", 1, "rotational_stiffness"),
            [1, -1, 1],
            r"회전 강성은\(는\) 0 이상이어야 합니다",
        ),
        (
            (*CASE, "drivers", 0, "joint"),
            "없는 조인트",
            r"^cases\[0\]\.drivers\[0\]: 각속도 구동 ‘모터’의 조인트 ‘없는 조인트’이\(가\) "
            r"없습니다",
        ),
        (
            (*CASE, "drivers", 0, "kind"),
            "velocity",
            r"^cases\[0\]\.drivers\[0\]: 회전 조인트 ‘크랭크 축’은\(는\) 속도 구동을 받지 "
            r"않습니다\(받는 구동: 회전각, 각속도, 각가속도\)",
        ),
        (
            (*CASE, "drivers", 0, "unit"),
            "rev/s",
            r"단위 ‘rev/s’을\(를\) 읽지 못합니다\(사용 가능: rad/s, deg/s, rpm\)",
        ),
        (
            (*CASE, "drivers", 0, "time_table"),
            [[0, 0], [1, 1]],
            r"시간별 배율 표와 곡선을 함께 적을 수 없습니다",
        ),
        (
            (*CASE, "drivers", 0, "curve"),
            "없는 곡선",
            r"곡선 ‘없는 곡선’이\(가\) 없습니다",
        ),
        (
            (*CASE, "body_loads", 0, "body"),
            "ground",
            r"^cases\[0\]\.body_loads\[0\]: 바디 외력 ‘누름’은\(는\) 바닥\(ground\)에 걸 수 "
            r"없습니다",
        ),
        (
            (*CASE, "body_loads", 0, "direction"),
            [0, 0, 0],
            r"^cases\[0\]\.body_loads\[0\]: 바디 외력 ‘누름’의 방향이 0입니다",
        ),
        (
            (*CASE, "histories", 0, "joint"),
            "없는 조인트",
            r"^cases\[0\]\.histories\[0\]: 조인트 반력의 조인트 ‘없는 조인트’이\(가\) "
            r"없습니다",
        ),
        (
            (*CASE, "histories", 1, "driver"),
            "없는 구동",
            r"^cases\[0\]\.histories\[1\]: 구동 힘·토크의 구동 ‘없는 구동’이\(가\) 없습니다",
        ),
    ],
)
def test_기구_칸의_잘못을_짚는다(path: tuple[Any, ...], value: Any, message: str) -> None:
    with pytest.raises(ConditionError, match=message):
        parse(_with(path, value), PARTS, [])


def test_시간_배율은_0초에서_시작하는_시간_곡선이다() -> None:
    raw = _mechanism()
    raw["curves"] = [{"name": "올리기", "x": "time", "points": [[0.1, 0], [0.3, 1]]}]
    with pytest.raises(
        ConditionError, match=r"은\(는\) 0초에서 시작해야 합니다\(지금 0\.1초\)"
    ):
        parse(raw, PARTS, [])
    raw["curves"] = [{"name": "올리기", "x": "frequency", "points": [[0, 0], [10, 1]]}]
    with pytest.raises(
        ConditionError, match=r"시간 축 · 선형 보간 · 단위 없는\(배율\) 곡선만"
    ):
        parse(raw, PARTS, [])
    table = _mechanism()
    table["cases"][0]["drivers"][0] = {**MOTOR, "curve": "", "time_table": [[0, 0], [0, 1]]}
    with pytest.raises(ConditionError, match=r"시간은 위 행보다 커야 합니다"):
        parse(table, PARTS, [])


def test_미끄럼_구동의_값은_입력_계로_적는다() -> None:
    raw = _mechanism()
    raw["joints"].append(
        {
            "name": "미끄럼",
            "type": "translational",
            "base": "ground",
            "action": "링크",
            "cs": "끝",
        }
    )
    raw["cases"][0]["drivers"].append(
        {"name": "밀기", "joint": "미끄럼", "kind": "velocity", "value": 1, "unit": "m/s"}
    )
    with pytest.raises(ConditionError, match=r"값은 mm/s로 적습니다\. 단위를 비우십시오"):
        parse(raw, PARTS, [])
    raw["cases"][0]["drivers"][-1]["unit"] = "mm/s"
    parse(raw, PARTS, [])


def test_자리_구동은_0초에_0이다() -> None:
    """회전각 · 변위 구동은 처음 자세에서 잰 값이다(ADR 0014 의 12) — 값 x 배율(0초)이 0이
    아니면 처음 자세와 어긋나 첫 걸음에서 튄다. 표가 비면 배율은 늘 1이라 값이 0이 아니면
    막힌다. 식은 풀린 뒤(내보낼 때) 다시 본다."""
    raw = _mechanism()
    tilt = {"name": "기울임", "joint": "크랭크-링크", "kind": "angle", "value": 30}
    raw["cases"][0]["drivers"].append(tilt)
    with pytest.raises(
        ConditionError,
        match=r"^cases\[0\]\.drivers\[1\]: 회전각 구동 ‘기울임’의 0초 값이 30입니다\. "
        r"회전각 · 변위 구동은 처음 자세에서 잰 값이라 0초에 0이어야 합니다",
    ):
        parse(raw, PARTS, [])
    tilt.update(unit="rad", time_table=[[0, 0.5], [1, 1]])
    with pytest.raises(ConditionError, match=r"0초 값이 15 rad입니다"):
        parse(raw, PARTS, [])
    tilt["time_table"] = [[0, 0], [1, 1]]
    parse(raw, PARTS, [])
    # 0 이면 표 없이도 된다 — 처음 자세에 묶어 둔다.
    tilt.update(value=0, time_table=[])
    parse(raw, PARTS, [])
    # 속도 · 가속도 구동은 처음 자세에서 적분한다 — 0초 값이 있어도 막지 않는다(출발 충격은
    # 해석 쪽이 알린다).
    tilt.update(kind="angular_acceleration", value=4, unit="")
    parse(raw, PARTS, [])

    # 식은 설계점마다 풀린다 — 저장은 지나고, 풀린 값이 0이 아니면 내보내기에서 막는다.
    raw["cases"][0]["drivers"][1] = {**tilt, "kind": "angle", "value": "=회전수 / 6"}
    parse(raw, PARTS, [])
    with pytest.raises(
        ConditionError,
        match=r"^cases\[0\]\.drivers\[1\]: 회전각 구동 ‘기울임’의 0초 값이 10 deg입니다",
    ):
        resolve(raw, {"회전수": 60}, cases=True)
    resolve(raw, {"회전수": 0}, cases=True)


def test_해석에서_뺀_파트는_잇지_않는다() -> None:
    raw = _mechanism()
    raw["body_settings"] = [{"name": "링크", "suppressed": True}]
    with pytest.raises(
        ConditionError, match=r"^joints\[1\]: .*파트 ‘링크’은\(는\) 해석에서 제외되었습니다"
    ):
        parse(raw, PARTS, [])


def test_사양표에_기구_칸이_있다() -> None:
    """화면 · AI 가 읽는다 — 공유(조인트 · 힘 요소)와 케이스(구동 · 바디 외력 · 시간 이력),
    조인트가 받는 구동 · 회전 구동의 단위."""
    from app.core.conditions import spec

    mechanism = spec()["mechanism"]
    assert mechanism["only_for"] == ["multibody"] and mechanism["ground"] == "ground"
    assert list(mechanism["shared"]) == ["joints", "force_elements"]
    assert list(mechanism["case"]) == ["drivers", "body_loads", "histories"]
    assert mechanism["shared"]["joints"]["required"] == ["name", "action", "cs"]
    assert mechanism["drivers_of"]["fixed"] == []
    assert mechanism["rotation_units"]["angular_velocity"] == ["rad/s", "deg/s", "rpm"]
