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

from app.core.conditions.common import ALL_BODIES, ConditionError, applied_bodies
from app.core.conditions.materials import body_density, converted_material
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
