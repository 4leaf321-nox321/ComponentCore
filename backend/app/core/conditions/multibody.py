"""다물체 동역학(③, ADR 0014) — 1단계: 해석 종류 · 파트 거동 · 질량 · 관성.

`app.core.conditions` 를 나눈 것 — 밖에서는 패키지의 이름으로 부른다(`__init__`).

- **해석 케이스에서만** 쓴다(v1 조건은 막는다 — `check_v1`). 내보내기도 v2 로만(`blocked`).
  다른 종류의 케이스와 한 조건에 섞지 않고 사슬에 들지 않는다(`cases._check_multibody_alone`).
- **설정 줄이 없는 파트는 강체다.** 줄의 `deformable` 은 유연체인데 유연체 칸(`flex`)은
  4단계에서 연다 — 그 전에는 막는다. 화면은 파트 줄에 거동을 늘 적으므로(기본값 「변형체」
  까지) 「적지 않음」 과 「변형체」 를 가릴 수 없어, 조용히 강체로 읽지 않는다. 시트 바디는
  강체 쉘이 없어 막는다.
- **질량 · 관성은 CompCore 가 낸다** — 밀도는 조건의 물성. 밀도가 없는 강체가 있으면
  막는다(질량 없는 강체는 기본값으로 풀려 그럴듯한 답이 난다, 동역학 설계 3장). 값은 점 파일
  `bodies[]` 에 실린다(`doe.services` — 형상은 다른 프로세스가 재고, 점을 쓰는 쪽이 밀도를
  곱한다 — `digest.scaled_mass`).
- 내보낼 때 **모든 파트의 `behavior` 를 적는다**(`rigid_settings`) — 받는 쪽이 「안 적힌 것은
  무엇인가」 를 짐작하지 않게.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.conditions.common import (
    ALL_BODIES,
    GLOBAL_FRAMES,
    ConditionError,
    applied_bodies,
)
from app.core.conditions.loads import _check_table
from app.core.conditions.materials import body_density, converted_material
from app.core.conditions.mechanism import (
    BODY_LOAD_LABELS,
    DRIVER_LABELS,
    DRIVERS_OF,
    FORCE_ELEMENT_LABELS,
    GROUND,
    HISTORY_LABELS,
    JOINT_LABELS,
    ROTATION_KINDS,
    ROTATION_UNITS,
    BodyLoad,
    Driver,
)
from app.core.conditions.registry import ANALYSES

if TYPE_CHECKING:
    from app.core.conditions.model import Conditions

MULTIBODY = "multibody"
LABEL = ANALYSES[MULTIBODY].label


def check_v1(conditions: Conditions) -> None:
    """케이스가 없는 조건(v1)에는 다물체를 쓰지 않는다 — 받는 쪽이 v2 로만 받는다."""
    if conditions.analysis.type == MULTIBODY:
        raise ConditionError(
            f"analysis: {LABEL}은(는) 해석 케이스에서 지정합니다. 해석 케이스로 나누어 "
            "지정하십시오."
        )


def blocked(name: str, view: Conditions) -> str:
    """v1 으로 내보낼 때 다물체 케이스면 막는 까닭 — 아니면 `""`."""
    if view.analysis.type != MULTIBODY:
        return ""
    where = f"케이스 ‘{name}’의 " if name else ""
    return (
        f"{where}{LABEL}은(는) 케이스가 있는 조건(schema_version 2)으로만 내보냅니다. 지금은 "
        "내보낼 수 없습니다."
    )


def check_parts(view: Conditions, bodies: list[str] | None, sheets: set[str] | None) -> None:
    """다물체 케이스의 파트 — 모두 강체 솔리드이고 밀도가 있는가. `bodies` · `sheets` 를
    모르면(도면을 못 보는 자리) 아는 만큼만 본다."""
    if view.analysis.type != MULTIBODY:
        return
    off = {one.name for one in view.body_settings if one.suppressed}
    for index, one in enumerate(view.body_settings):
        if not one.suppressed and one.behavior == "deformable":
            raise ConditionError(
                f"body_settings[{index}]: {LABEL}에서 파트 ‘{one.name}’을(를) "
                "변형체(유연체)로 둘 수 없습니다. 유연체는 아직 지원하지 않습니다. 거동을 "
                "강체로 두거나 해석에서 제외하십시오."
            )
    for name in sorted(sheets or ()):
        if name not in off:
            raise ConditionError(
                f"body_settings: 파트 ‘{name}’은(는) 시트 바디(셸 모델)라 {LABEL}의 강체로 "
                "둘 수 없습니다. 해석에서 제외하십시오."
            )
    system = view.units.system
    if bodies is None:
        # 파트를 모르면 붙은 재료만 — 밀도 없는 재료가 어느 파트에 붙었는지는 안다.
        for index, material in enumerate(view.materials):
            if material.apply_to and _density(material.payload, system) is None:
                raise ConditionError(_no_density(f"materials[{index}]", material.ref.name))
        return
    for body in bodies:
        if body in off:
            continue
        found = [
            (index, material)
            for index, material in enumerate(view.materials)
            if body in (where := applied_bodies(material.apply_to)) or ALL_BODIES in where
        ]
        if not found:
            raise ConditionError(
                f"materials: 파트 ‘{body}’에 물성이 없습니다. {LABEL}은(는) 물성의 밀도로 "
                "질량과 관성을 계산합니다. 물성을 지정하거나 해석에서 제외하십시오."
            )
        index, material = found[0]
        if _density(material.payload, system) is None:
            raise ConditionError(_no_density(f"materials[{index}]", material.ref.name, body))


def _density(payload: dict[str, Any], system: str) -> float | None:
    value = converted_material(payload, system).get("density")
    return float(value) if isinstance(value, int | float) else None


def _no_density(where: str, name: str, body: str = "") -> str:
    on = f"(파트 ‘{body}’)" if body else ""
    return (
        f"{where}: 재료 ‘{name or '이름 없음'}’{on}에 밀도가 없습니다. {LABEL}은(는) 밀도로 "
        "질량과 관성을 계산합니다. 밀도가 있는 재료를 지정하십시오."
    )


def in_resolved(resolved: dict[str, Any] | None) -> bool:
    """풀린 조건(점 파일에 싣는 것)이 다물체인가 — 다물체 케이스는 다른 종류와 섞이지 않으므로
    케이스 하나라도 다물체면 그렇다. v1 은 다물체가 아니다."""
    if not isinstance(resolved, dict):
        return False
    return any(
        (one.get("analysis") or {}).get("type") == MULTIBODY
        for one in resolved.get("cases") or []
        if isinstance(one, dict)
    )


def rigid_settings(resolved: dict[str, Any], bodies: list[str]) -> dict[str, Any]:
    """점 파일의 조건에서 **모든 파트의 거동**을 적는다 — 줄이 없는 파트는 강체 한 줄을 더한다.
    해석 제외 줄은 그대로다. 다물체가 아니면 그대로 돌려준다."""
    from app.core.conditions.bodies import BodySetting

    if not in_resolved(resolved):
        return resolved
    rows = [dict(one) for one in resolved.get("body_settings") or []]
    have = {one.get("name") for one in rows}
    rows.extend(
        BodySetting.model_validate({"name": name, "behavior": "rigid"}).model_dump(mode="json")
        for name in bodies
        if name not in have
    )
    return {**resolved, "body_settings": rows}


def densities(resolved: dict[str, Any], bodies: list[str]) -> dict[str, float]:
    """질량을 낼 파트마다 밀도(내보내기 계) — 해석 제외는 뺀다. 밀도가 없으면 막는다(저장 ·
    DOE 생성이 먼저 막지만, 재료를 바꿔 끼우는 인자가 설계점마다 재료를 바꾼다)."""
    off = {
        str(one.get("name"))
        for one in resolved.get("body_settings") or []
        if isinstance(one, dict) and one.get("suppressed")
    }
    out: dict[str, float] = {}
    for body in bodies:
        if body in off:
            continue
        density = body_density(resolved, body)
        if density is None:
            raise ConditionError(
                f"파트 ‘{body}’의 재료에 밀도가 없습니다. {LABEL}은(는) 밀도로 질량과 관성을 "
                "계산합니다."
            )
        out[body] = density
    return out


# ── 기구(2단계) — 조인트 · 힘 요소 · 구동 · 바디 외력 · 시간 이력 ──────────────────

#: 칸 → 사람이 읽는 이름(다물체가 아닌 한 벌에 있으면 막는다).
_WHAT: dict[str, str] = {
    "joints": "조인트",
    "force_elements": "힘 요소",
    "drivers": "구동",
    "body_loads": "바디 외력",
    "histories": "시간 이력",
}
#: 미끄럼 구동이 적어도 되는 단위 — 입력 계(mm · s) 그대로.
_TRANSLATION_UNITS: dict[str, str] = {
    "displacement": "mm",
    "velocity": "mm/s",
    "acceleration": "mm/s^2",
}


def check_mechanism(
    view: Conditions, bodies: list[str] | None, frames: list[str] | None
) -> None:
    """기구 칸 — 가리키는 파트 · 좌표계 · 조인트 · 구동이 있나, 종류와 값이 맞나(동역학 설계
    6장). `bodies` · `frames`(도면의 좌표계)를 모르면 아는 만큼만 본다. 다물체가 아닌 한
    벌에 기구 칸이 있으면 막는다."""
    lists: dict[str, list[Any]] = {key: getattr(view, key) for key in _WHAT}
    if view.analysis.type != MULTIBODY:
        for key, items in lists.items():
            if items:
                raise ConditionError(
                    f"{key}[0]: {_WHAT[key]}은(는) {LABEL} 해석에서만 사용합니다. 해석 종류를 "
                    "바꾸거나 이 항목을 삭제하십시오."
                )
        return
    for key in ("joints", "force_elements", "drivers", "body_loads"):
        _unique(key, lists[key])
    names = _Names(view, bodies, frames)
    joints = {one.name: one for one in view.joints}
    for index, joint in enumerate(view.joints):
        where = f"joints[{index}]"
        label = f"{JOINT_LABELS[joint.type]} 조인트 ‘{joint.name}’"
        names.pair(where, label, joint.base, joint.action)
        names.frame(where, label, joint.cs)
    for index, element in enumerate(view.force_elements):
        _check_element(f"force_elements[{index}]", element, names)
    driven: dict[tuple[str, bool], str] = {}
    for index, driver in enumerate(view.drivers):
        where = f"drivers[{index}]"
        label = f"{DRIVER_LABELS[driver.kind]} 구동 ‘{driver.name}’"
        moved = joints.get(driver.joint)
        if moved is None:
            raise ConditionError(f"{where}: {label}의 조인트 ‘{driver.joint}’이(가) 없습니다.")
        allowed = DRIVERS_OF[moved.type]
        if driver.kind not in allowed:
            what = ", ".join(DRIVER_LABELS[one] for one in allowed) or "없음"
            raise ConditionError(
                f"{where}: {JOINT_LABELS[moved.type]} 조인트 ‘{moved.name}’은(는) "
                f"{DRIVER_LABELS[driver.kind]} 구동을 받지 않습니다(받는 구동: {what})."
            )
        turning = driver.kind in ROTATION_KINDS
        if (moved.name, turning) in driven:
            raise ConditionError(
                f"{where}: 조인트 ‘{moved.name}’의 {'회전' if turning else '미끄럼'}은 이미 "
                f"구동 ‘{driven[(moved.name, turning)]}’이(가) 정합니다. 한 방향에는 구동을 "
                "하나만 겁니다."
            )
        driven[(moved.name, turning)] = driver.name
        _check_driver_unit(where, label, driver)
        table = _check_time(where, label, driver, view)
        check_start(where, label, driver.kind, driver.value, driver.unit, table)
    for index, load in enumerate(view.body_loads):
        where = f"body_loads[{index}]"
        label = f"{BODY_LOAD_LABELS[load.type]} ‘{load.name}’"
        names.part(where, label, load.body, ground=False)
        names.frame(where, label, load.cs)
        if all(not isinstance(one, str) for one in load.direction) and not any(
            float(one) for one in load.direction
        ):
            raise ConditionError(f"{where}: {label}의 방향이 0입니다.")
        _check_time(where, label, load, view)
    drivers = {one.name for one in view.drivers}
    for index, history in enumerate(view.histories):
        where = f"histories[{index}]"
        label = HISTORY_LABELS[history.type]
        if history.type == "joint_reaction" and history.joint not in joints:
            raise ConditionError(
                f"{where}: {label}의 조인트 ‘{history.joint}’이(가) 없습니다."
            )
        if history.type == "driver_effort" and history.driver not in drivers:
            raise ConditionError(f"{where}: {label}의 구동 ‘{history.driver}’이(가) 없습니다.")
        if history.type == "body_motion":
            names.part(where, label, history.body, ground=False)
            if history.at:
                names.frame(where, label, history.at)


def _unique(key: str, items: list[Any]) -> None:
    seen: dict[str, int] = {}
    for index, one in enumerate(items):
        if one.name in seen:
            raise ConditionError(
                f"{key}[{index}]: {_WHAT[key]} 이름 ‘{one.name}’이(가) 중복됩니다"
                f"({key}[{seen[one.name]}])."
            )
        seen[one.name] = index


class _Names:
    """가리키는 파트 · 좌표계가 있나 — 모르면(도면을 못 보는 자리) 넘어간다."""

    def __init__(
        self, view: Conditions, bodies: list[str] | None, frames: list[str] | None
    ) -> None:
        self.parts = set(bodies) if bodies is not None else None
        self.off = {one.name for one in view.body_settings if one.suppressed}
        local = {one.name for one in view.coordinate_systems}
        self.frames = local | set(frames) if frames is not None else None

    def part(self, where: str, label: str, name: str, *, ground: bool = True) -> None:
        if name == GROUND:
            if not ground:
                raise ConditionError(f"{where}: {label}은(는) 바닥(ground)에 걸 수 없습니다.")
            return
        if self.parts is not None and name not in self.parts:
            raise ConditionError(
                f"{where}: {label}의 파트 ‘{name}’이(가) 없습니다"
                f"(존재하는 파트: {', '.join(sorted(self.parts)) or '없음'})."
            )
        if name in self.off:
            raise ConditionError(
                f"{where}: {label}의 파트 ‘{name}’은(는) 해석에서 제외되었습니다."
            )

    def pair(self, where: str, label: str, base: str, action: str) -> None:
        if base == action:
            raise ConditionError(
                f"{where}: {label}의 기준 파트와 움직이는 파트가 같습니다(‘{base}’)."
            )
        self.part(where, label, base)
        self.part(where, label, action)

    def frame(self, where: str, label: str, name: str) -> None:
        if not name:
            raise ConditionError(f"{where}: {label}에 좌표계가 없습니다.")
        if name in GLOBAL_FRAMES:
            raise ConditionError(
                f"{where}: {label}의 자리를 전역 좌표계로 둘 수 없습니다. 전역 좌표계의 "
                "원점은 모델과 무관한 위치입니다. 좌표계를 만들어 지정하십시오."
            )
        if self.frames is not None and name not in self.frames:
            raise ConditionError(
                f"{where}: {label}의 좌표계 ‘{name}’이(가) 없습니다"
                f"(정의된 좌표계: {', '.join(sorted(self.frames)) or '없음'})."
            )


def _check_element(where: str, element: Any, names: _Names) -> None:
    label = f"{FORCE_ELEMENT_LABELS[element.type]} ‘{element.name}’"
    names.pair(where, label, element.base, element.action)
    if element.type == "spring_damper":
        names.frame(where, f"{label}의 기준 쪽", element.base_at)
        names.frame(where, f"{label}의 움직이는 쪽", element.action_at)
        if element.cs or element.rotational_stiffness or element.rotational_damping:
            raise ConditionError(
                f"{where}: {label}에는 좌표계(cs) · 회전 강성 · 회전 감쇠를 적지 않습니다. "
                "부싱의 칸입니다."
            )
        _scalar(where, label, "강성", element.stiffness, required=True)
        _scalar(where, label, "감쇠", element.damping)
        length = element.free_length
        if isinstance(length, int | float) and length <= 0:
            raise ConditionError(f"{where}: {label}의 자유 길이는 0보다 커야 합니다.")
        return
    names.frame(where, label, element.cs)
    if element.base_at or element.action_at or element.free_length is not None:
        raise ConditionError(
            f"{where}: {label}에는 두 끝의 좌표계 · 자유 길이를 적지 않습니다. 스프링-댐퍼의 "
            "칸입니다."
        )
    _vector(where, label, "강성", element.stiffness, required=True)
    for title, value in (
        ("감쇠", element.damping),
        ("회전 강성", element.rotational_stiffness),
        ("회전 감쇠", element.rotational_damping),
    ):
        _vector(where, label, title, value)


def _scalar(where: str, label: str, title: str, value: Any, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise ConditionError(f"{where}: {label}에 {title}이(가) 없습니다.")
        return
    if isinstance(value, list | tuple):
        raise ConditionError(f"{where}: {label}의 {title}은(는) 값 하나입니다.")
    if isinstance(value, int | float) and value < 0:
        raise ConditionError(f"{where}: {label}의 {title}은(는) 0 이상이어야 합니다.")


def _vector(where: str, label: str, title: str, value: Any, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise ConditionError(f"{where}: {label}에 {title}이(가) 없습니다.")
        return
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise ConditionError(
            f"{where}: {label}의 {title}은(는) X · Y · Z 성분 셋입니다(좌표계의 축)."
        )
    if any(isinstance(one, int | float) and one < 0 for one in value):
        raise ConditionError(f"{where}: {label}의 {title}은(는) 0 이상이어야 합니다.")


def _check_driver_unit(where: str, label: str, driver: Driver) -> None:
    if driver.kind in ROTATION_UNITS:
        allowed = ROTATION_UNITS[driver.kind]
        if driver.unit and driver.unit not in allowed:
            raise ConditionError(
                f"{where}: {label}의 단위 ‘{driver.unit}’을(를) 읽지 못합니다"
                f"(사용 가능: {', '.join(allowed)})."
            )
        return
    own = _TRANSLATION_UNITS[driver.kind]
    if driver.unit and driver.unit != own:
        raise ConditionError(
            f"{where}: {label}의 값은 {own}로 적습니다. 단위를 비우십시오(내보낼 때 내보내기 "
            "단위계로 옮깁니다)."
        )


def _check_time(
    where: str, label: str, item: Driver | BodyLoad, view: Conditions
) -> list[list[Any]]:
    """시간 배율 — 표나 곡선 하나. 0초에서 시작해 시간이 커지는 순서(곡선이면 시간 축 · 선형
    보간 · 단위 없는 배율). 그 표를 돌려준다(비었으면 늘 1 — `check_start`)."""
    if item.curve and item.time_table:
        raise ConditionError(
            f"{where}: {label}에 시간별 배율 표와 곡선을 함께 적을 수 없습니다. 하나만 "
            "적으십시오."
        )
    table: list[list[Any]] = item.time_table
    what = f"{where}: {label}의 시간별 배율"
    if item.curve:
        curve = next((one for one in view.curves if one.name == item.curve), None)
        if curve is None:
            raise ConditionError(f"{where}: {label}의 곡선 ‘{item.curve}’이(가) 없습니다.")
        if curve.x != "time" or curve.interpolation != "linear" or curve.unit:
            raise ConditionError(
                f"{where}: {label}에는 시간 축 · 선형 보간 · 단위 없는(배율) 곡선만 쓸 수 "
                f"있습니다(곡선 ‘{curve.name}’)."
            )
        from app.core.conditions.curves import table_of

        table = table_of(curve)
        what = f"{where}: {label}의 곡선 ‘{curve.name}’(배율 곱)"
    if not table:
        return table
    _check_table(what, table, low=None, signed=True, axis="시간")
    first = table[0][0]
    if not isinstance(first, str) and first != 0:
        raise ConditionError(f"{what}은(는) 0초에서 시작해야 합니다(지금 {float(first):g}초).")
    return table


#: 자리 구동 — 값이 처음 자세에서 잰 자리다(ADR 0014 의 13).
POSITION_KINDS = ("angle", "displacement")


def check_start(
    where: str, label: str, kind: str, value: Any, unit: str, table: list[list[Any]]
) -> None:
    """**자리 구동은 0초에 0이다**(ADR 0014 의 13, SimEngBay 의 물음 Q2). 회전각 · 변위는 처음
    자세에서 잰 값이라 값 x 배율(0초)이 0이 아니면 처음 자세와 어긋나 첫 걸음에서 튄다 — 받는
    쪽이 처음 자세를 다시 맞출 수는 없다. 표가 비면 배율은 늘 1이다. 식이 남아 있으면(저장할
    때) 넘어가고, 풀린 뒤(`model.resolve` — 다물체 구동을 채운 뒤) 다시 본다."""
    if kind not in POSITION_KINDS:
        return
    scale = table[0][1] if table else 1
    if isinstance(value, str) or isinstance(scale, str):
        return
    start = float(value) * float(scale)
    if start == 0:
        return
    shown = f"{start:g} {unit}".rstrip()
    raise ConditionError(
        f"{where}: {label}의 0초 값이 {shown}입니다. 회전각 · 변위 구동은 처음 자세에서 잰 "
        "값이라 0초에 0이어야 합니다. 시간별 배율이 0에서 시작하게 하십시오"
        "(예: [[0, 0], [1, 1]])."
    )
