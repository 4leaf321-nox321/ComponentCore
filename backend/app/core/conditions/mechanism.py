"""기구 — 조인트 · 힘 요소 · 구동 · 바디 외력 · 시간 이력(③ 2단계, ADR 0014).

`app.core.conditions` 를 나눈 것 — 밖에서는 패키지의 이름으로 부른다(`__init__`). 모델만
둔다(공통만 가져온다 — 케이스 모델이 이것을 쓴다). 점검은 `multibody`.

- **공유 「연결」**: 조인트(`joints`)와 두 점 · 한 자리의 힘 요소(`force_elements` —
  스프링-댐퍼 · 부싱). 형상의 두 파트를 잇는 것이라 접촉과 같은 자리다.
- **케이스**: 구동(`drivers`), 바디 외력 · 외부 토크(`body_loads`), 시간 이력 요청
  (`histories`).
- 이름 · 뜻은 Ansys Motion 의 말(동역학 설계 4 · 12 · 13장)을 따른다 — `base` · `action` 은
  파트 이름 또는 바닥(`ground`), 자리 · 축은 좌표계(`cs` — 원점이 자리, Z 가 축). 좌표계는
  설계점마다 그 면을 따라가므로 조인트 · 힘 요소 · 출력이 늘 같은 자리를 가리킨다.
- **시간 변화는 곡선이다** — 값 = 크기 * 시간 배율(`time_table` 또는 곡선 `curve`, 선형
  보간, t = 0 에서 시작, 마지막 점 뒤는 그 배율 그대로). 비우면 상수다.
- 단위 — 구동은 `unit` 을 늘 적어 내보낸다(회전은 적힌 deg · rad · rpm 그대로, 미끄럼은
  내보내기 계의 길이 · 속도 · 가속도). 힘 요소 · 바디 외력의 값은 다른 하중처럼 내보내기 계로
  옮기고 이름은 단위계 선언(`units`)에 있다. 회전 강성 · 회전 감쇠는 rad 기준이다.
- 틀과 시각(ADR 0014 의 12) — 조인트 반력은 `base` 에 붙어 함께 도는 조인트 좌표계 성분
  (구동이 걸린 축의 성분은 0 — 그 값은 구동 힘 · 토크로만 낸다. 미끄럼 · 원통의 모멘트는
  action 쪽 조인트 점 둘레), 바디 외력은 처음 자세의 방향에 고정(따라 돌지 않는다), 바디
  운동은 전역 성분, 출력은 `output_count` = N 이면 0 s 를 넣어 N + 1 점.
- 요소의 뜻(ADR 0014 의 13) — 구동의 자리는 처음 자세에서 잰다(회전각 · 변위는 0초에 0),
  스프링 힘(당김 +) = k(L - L0) + c · dL/dt - 예하중, 부싱의 틀은 기준 파트에 붙고 작은 상대
  회전이다. 처음 속도와 조인트가 어긋나면 해석 쪽이 투영한다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.core.conditions.common import Base, Number, _extra

#: 바닥 — 조인트 · 힘 요소의 `base` · `action` 에 파트 대신 쓴다.
GROUND = "ground"

JOINT_LABELS: dict[str, str] = {
    "fixed": "고정",
    "revolute": "회전",
    "translational": "미끄럼",
    "cylindrical": "원통",
    "spherical": "구면",
}
JOINT_NOTES: dict[str, str] = {
    "fixed": "두 파트를 붙입니다. 좌표계의 원점만 사용합니다.",
    "revolute": "좌표계의 Z축을 중심으로 돕니다.",
    "translational": "좌표계의 Z축 방향으로 미끄러집니다.",
    "cylindrical": "좌표계의 Z축을 중심으로 돌고 그 방향으로 미끄러집니다.",
    "spherical": "좌표계의 원점에서 모든 방향으로 돕니다. 두 파트가 그 점에서 만나야 합니다.",
}

#: 구동 종류 — 회전과 미끄럼.
ROTATION_KINDS = ("angle", "angular_velocity", "angular_acceleration")
TRANSLATION_KINDS = ("displacement", "velocity", "acceleration")
DRIVER_LABELS: dict[str, str] = {
    "angle": "회전각",
    "angular_velocity": "각속도",
    "angular_acceleration": "각가속도",
    "displacement": "변위",
    "velocity": "속도",
    "acceleration": "가속도",
}
#: 조인트가 허락하는 구동 — 원통 조인트는 둘 다(회전 하나 · 미끄럼 하나까지).
DRIVERS_OF: dict[str, tuple[str, ...]] = {
    "fixed": (),
    "revolute": ROTATION_KINDS,
    "translational": TRANSLATION_KINDS,
    "cylindrical": (*ROTATION_KINDS, *TRANSLATION_KINDS),
    "spherical": (),
}
#: 회전 구동의 단위 — 첫 것이 비웠을 때의 기본(원격 변위의 회전은 도, 회전 속도 하중은
#: rad/s 와 같다).
ROTATION_UNITS: dict[str, tuple[str, ...]] = {
    "angle": ("deg", "rad"),
    "angular_velocity": ("rad/s", "deg/s", "rpm"),
    "angular_acceleration": ("rad/s^2", "deg/s^2"),
}

FORCE_ELEMENT_LABELS: dict[str, str] = {
    "spring_damper": "스프링-댐퍼",
    "bushing": "부싱",
}
BODY_LOAD_LABELS: dict[str, str] = {"force": "바디 외력", "torque": "외부 토크"}
HISTORY_LABELS: dict[str, str] = {
    "joint_reaction": "조인트 반력",
    "driver_effort": "구동 힘·토크",
    "body_motion": "바디 운동",
}

Vector3 = tuple[Number, Number, Number]


class Joint(Base):
    """조인트 — 두 파트(또는 바닥)를 잇는다. 자리 · 축은 좌표계(`cs`)다."""

    name: str = Field(min_length=1, max_length=60, title="조인트 이름")
    type: Literal["fixed", "revolute", "translational", "cylindrical", "spherical"] = Field(
        default="revolute",
        title="종류",
        json_schema_extra=_extra({"labels": JOINT_LABELS, "notes": JOINT_NOTES}),
    )
    base: str = Field(
        default=GROUND,
        min_length=1,
        max_length=60,
        title="기준 파트",
        description="파트 이름 또는 바닥(ground)입니다.",
    )
    action: str = Field(
        min_length=1, max_length=60, title="움직이는 파트", description="파트 이름입니다."
    )
    cs: str = Field(
        min_length=1,
        max_length=40,
        title="좌표계",
        description="원점이 조인트 자리이고 Z축이 회전축 또는 미끄럼 방향입니다. 구멍의 "
        "원통면에 붙인 좌표계는 원점이 축 위이고 Z축이 구멍의 축입니다.",
    )


class ForceElement(Base):
    """힘 요소 — 스프링-댐퍼(두 좌표계의 원점 사이)와 부싱(한 좌표계 자리의 여섯 성분).

    값은 입력 계(mm · N · s)다 — 강성 N/mm, 감쇠 N·s/mm, 회전 강성 N·mm/rad, 회전 감쇠
    N·mm·s/rad. 내보낼 때 내보내기 계로 옮긴다."""

    name: str = Field(min_length=1, max_length=60, title="이름")
    type: Literal["spring_damper", "bushing"] = Field(
        default="spring_damper",
        title="종류",
        json_schema_extra=_extra({"labels": FORCE_ELEMENT_LABELS}),
    )
    base: str = Field(default=GROUND, min_length=1, max_length=60, title="기준 파트")
    action: str = Field(min_length=1, max_length=60, title="움직이는 파트")
    # ── 스프링-댐퍼 ───────────────────────────────────────────────────────
    base_at: str = Field(
        default="",
        max_length=40,
        title="기준 쪽 좌표계",
        description="스프링의 한 끝입니다(좌표계의 원점).",
        json_schema_extra=_extra({"only_for": ["spring_damper"]}),
    )
    action_at: str = Field(
        default="",
        max_length=40,
        title="움직이는 쪽 좌표계",
        description="스프링의 다른 끝입니다(좌표계의 원점).",
        json_schema_extra=_extra({"only_for": ["spring_damper"]}),
    )
    free_length: Number | None = Field(
        default=None,
        title="자유 길이",
        description="힘이 0인 길이입니다. 비워 두면 처음 자세의 길이입니다.",
        json_schema_extra=_extra({"only_for": ["spring_damper"], "unit": "mm"}),
    )
    preload: Number = Field(
        default=0,
        title="예하중",
        description="자유 길이에서도 걸리는 힘입니다. 양수는 두 끝을 밀어냅니다(힘 = "
        "강성 x (길이 - 자유 길이) + 감쇠 x 늘어나는 빠르기 - 예하중, 당김이 양수).",
        json_schema_extra=_extra({"only_for": ["spring_damper"], "unit": "N"}),
    )
    # ── 부싱 ──────────────────────────────────────────────────────────────
    cs: str = Field(
        default="",
        max_length=40,
        title="좌표계",
        description="부싱의 자리와 축입니다. 강성 · 감쇠는 이 좌표계의 X · Y · Z 성분이고, "
        "좌표계는 기준 파트에 붙어 함께 움직입니다. 작은 상대 회전(0.1 rad 안)을 전제로 "
        "합니다.",
        json_schema_extra=_extra({"only_for": ["bushing"]}),
    )
    # ── 값 — 스프링은 수 하나, 부싱은 X · Y · Z 셋(성분 수는 점검이 말한다 — `multibody`) ──
    stiffness: Number | list[Number] | None = Field(
        default=None,
        title="강성",
        description="스프링은 값 하나(N/mm), 부싱은 X · Y · Z 성분 셋(N/mm)입니다.",
    )
    damping: Number | list[Number] | None = Field(
        default=None,
        title="감쇠",
        description="스프링은 값 하나(N·s/mm), 부싱은 X · Y · Z 성분 셋입니다. 비워 두면 "
        "0입니다.",
    )
    rotational_stiffness: list[Number] | None = Field(
        default=None,
        title="회전 강성",
        description="X · Y · Z 축 둘레(N·mm/rad)입니다.",
        json_schema_extra=_extra({"only_for": ["bushing"]}),
    )
    rotational_damping: list[Number] | None = Field(
        default=None,
        title="회전 감쇠",
        description="X · Y · Z 축 둘레(N·mm·s/rad)입니다. 비워 두면 0입니다.",
        json_schema_extra=_extra({"only_for": ["bushing"]}),
    )


class Driver(Base):
    """구동 — 조인트의 회전 또는 미끄럼을 시간에 따라 정한다. 값 = 크기 * 시간 배율."""

    name: str = Field(min_length=1, max_length=60, title="구동 이름")
    joint: str = Field(min_length=1, max_length=60, title="조인트")
    kind: Literal[
        "angle",
        "angular_velocity",
        "angular_acceleration",
        "displacement",
        "velocity",
        "acceleration",
    ] = Field(
        default="angular_velocity",
        title="구동 종류",
        json_schema_extra=_extra({"labels": DRIVER_LABELS}),
    )
    value: Number = Field(default=0, title="크기")
    unit: str = Field(
        default="",
        max_length=20,
        title="단위",
        description="회전은 deg · rad(각), rad/s · deg/s · rpm(각속도), rad/s^2 · deg/s^2"
        "(각가속도) 가운데 하나입니다. 비워 두면 deg · rad/s · rad/s^2입니다. 미끄럼은 "
        "mm · mm/s · mm/s^2이며 비워 둡니다.",
    )
    curve: str = Field(
        default="",
        max_length=60,
        title="시간 곡선",
        description="크기에 곱하는 시간 곡선(배율)입니다. 비워 두면 처음부터 끝까지 같은 "
        "크기입니다. 정지에서 속도를 바로 걸면 첫 순간에 큰 토크가 생기므로 0에서 올리는 "
        "곡선을 권합니다. 회전각 · 변위는 처음 자세에서 잰 값이라 0초에 0이어야 합니다.",
    )
    time_table: list[list[Number]] = Field(
        default_factory=list,
        title="시간별 배율",
        description="[시간(s), 배율]을 시간 순서로 적습니다. 0초에서 시작하며 마지막 점 "
        "뒤는 그 배율 그대로입니다.",
        json_schema_extra=_extra({"hidden": True, "default": []}),
    )


class BodyLoad(Base):
    """바디 외력 · 외부 토크 — 파트 하나의 좌표계 원점에 건다. 방향은 그 좌표계의 성분이고,
    처음 자세로 공간에 고정된다(파트를 따라 돌지 않는다 — ADR 0014 의 12)."""

    name: str = Field(min_length=1, max_length=60, title="이름")
    type: Literal["force", "torque"] = Field(
        default="force",
        title="종류",
        json_schema_extra=_extra({"labels": BODY_LOAD_LABELS}),
    )
    body: str = Field(min_length=1, max_length=60, title="파트")
    cs: str = Field(
        min_length=1,
        max_length=40,
        title="좌표계",
        description="원점이 거는 자리이고 파트와 함께 움직입니다. 방향은 이 좌표계의 처음 "
        "자세 성분으로 고정되어 파트를 따라 돌지 않습니다.",
    )
    magnitude: Number = Field(
        title="크기", description="힘은 N, 토크는 N·mm입니다(오른손 법칙)."
    )
    direction: Vector3 = Field(
        default=(0, 0, 1),
        title="방향",
        description="방향만 봅니다(길이는 무시하고 크기는 ‘크기’입니다).",
    )
    curve: str = Field(default="", max_length=60, title="시간 곡선")
    time_table: list[list[Number]] = Field(
        default_factory=list,
        title="시간별 배율",
        json_schema_extra=_extra({"hidden": True, "default": []}),
    )


class History(Base):
    """시간 이력 요청 — 무엇을 어디서 읽나. 결과는 해석 쪽 화면에서 본다(ADR 0010)."""

    type: Literal["joint_reaction", "driver_effort", "body_motion"] = Field(
        title="종류", json_schema_extra=_extra({"labels": HISTORY_LABELS})
    )
    joint: str = Field(
        default="",
        max_length=60,
        title="조인트",
        description="조인트가 움직이는 파트에 거는 힘 · 모멘트를 조인트 좌표계 성분으로 "
        "읽습니다. 그 좌표계는 기준 파트에 붙어 함께 돕니다. 구동이 걸린 축의 성분은 0이고 "
        "그 값은 구동 힘 · 토크 이력에 나옵니다. 미끄럼 · 원통 조인트의 모멘트는 움직이는 "
        "파트 쪽 조인트 점 둘레입니다.",
        json_schema_extra=_extra({"only_for": ["joint_reaction"]}),
    )
    driver: str = Field(
        default="",
        max_length=60,
        title="구동",
        description="구동이 움직이는 파트에 거는 토크 또는 힘(조인트 Z 축 성분)입니다.",
        json_schema_extra=_extra({"only_for": ["driver_effort"]}),
    )
    body: str = Field(
        default="",
        max_length=60,
        title="파트",
        json_schema_extra=_extra({"only_for": ["body_motion"]}),
    )
    at: str = Field(
        default="",
        max_length=40,
        title="좌표계",
        description="그 원점의 변위 · 속도 · 가속도와 파트의 각속도 · 각가속도를 전역 "
        "성분으로 읽습니다. 비워 두면 무게중심입니다.",
        json_schema_extra=_extra({"only_for": ["body_motion"]}),
    )


#: 공유 칸 · 케이스 칸 — 다물체가 아니면 비어 있어야 하고 내보내지 않는다.
SHARED_FIELDS = ("joints", "force_elements")
CASE_FIELDS = ("drivers", "body_loads", "histories")
