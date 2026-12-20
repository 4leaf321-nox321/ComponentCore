"""지운 속성의 키를 다시 세우면 **남은 저장값이 되살아난다** — 세고, 새 정의에 맞는지 본다
(SP ADR 0103 §5).

속성을 지워도 객체의 값은 남는다(`routes.delete_property` — 같은 키로 정의를 되살리면 값도
다시 보이게). 그래서 같은 키로 속성을 새로 만들면 그 값이 새 정의의 값으로 보인다. 예전 글
칸의 「12개」 가 새 숫자 칸에 뜨고, 그 객체는 다음에 고칠 때 「숫자여야 합니다」 로 거절된다.
화면의 새 속성과 정의 가져오기의 새 속성(가져오기 · 스냅샷 복원 · 묶음 · 코어 구독)을 같게
한다:

- **객체를 읽기 전에 감사 기록으로 거른다**(`_signal`). 속성에는 통째 색인이 없어 「이 키에
  값이 있나」 는 타입을 통째로 훑는다. 값을 남기는 길은 그 타입에서 그 키의 속성을 지운 것
  (`ontology.property.delete`)뿐이다. 그 기록이 없으면 안 읽는다. (SP 에는 타입 옮기기 ·
  slug 바꾸기가 있어 그 기록도 보지만, CompCore 에는 그 길이 없다.)
- 있으면 읽는다. 상한(`CAP`)까지만 읽고, 넘으면 앞의 것만 봤다고 말한다.
- 남은 값이 있으면 경고한다. **새 정의의 종류(모양)에 안 맞는 값**(숫자 칸의 글자 · 값 하나
  칸의 목록 …)이 있으면 막는다. 저장값에 맞는 종류로 만든 뒤 「종류 변경」, 또는 다른 키.
  종류는 맞는데 **제약**(고를 값 · 범위 · 모양 규칙 · 소수 자릿수)만 안 맞는 값은 경고다.
  그래야 같은 정의로 되살리는 스냅샷 복원이 늘 된다(고를 값을 뺀 뒤 지운 속성도).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditEntry
from app.modules.objects.models import ObjectInstance
from app.modules.ontology.conversion import key_of
from app.modules.ontology.models import ObjectType, PropertyDef
from app.modules.ontology.retype import READ_CHUNK, kind_label
from app.modules.ontology.services import InvalidValue, check_value

#: 한 번에 읽어 볼 남은 값의 상한 — 요청 안에서 끝나야 한다(SP 의 `bounded.CAP` 과 같은 수).
CAP = 20_000
#: 막을 때 싣는 견본 수.
SAMPLES = 3
#: 견본 값의 길이.
SAMPLE_CHARS = 40


@dataclass
class Leftover:
    """그 키에 남은 값 — 셈 · 맞지 않는 값."""

    count: int = 0
    """값이 남은 객체(지운 객체 포함) — 상한 + 1 에서 멈춘다."""
    misfits: int = 0
    """읽은 것 중 새 정의의 **종류**(모양)에 안 맞는 값 — 막는다."""
    loose: int = 0
    """종류는 맞는데 **제약**(고를 값 · 범위 · 모양 규칙)에 안 맞는 값 — 경고만."""
    samples: list[tuple[str, str]] = field(default_factory=list)
    """(값, 까닭) — 종류에 안 맞는 값의 앞 몇 개."""

    @property
    def partial(self) -> bool:
        """다 읽지 않았다(상한)."""
        return self.count > CAP


def _scalar_shape(kind: str, item: Any) -> str | None:
    """원소 하나가 그 종류의 **모양**인가 — 제약(고를 값 · 범위 · 규칙)은 보지 않는다."""
    if kind in ("text", "text_long", "url", "enum"):
        return None if isinstance(item, str) else "글자가 아닙니다"
    if kind == "number":
        ok = isinstance(item, (int, float)) and not isinstance(item, bool)
        return None if ok else "숫자가 아닙니다"
    if kind == "bool":
        return None if isinstance(item, bool) else "예/아니오 값이 아닙니다"
    if kind in ("date", "datetime"):
        parse = date.fromisoformat if kind == "date" else datetime.fromisoformat
        if not isinstance(item, str):
            return "날짜가 아닙니다"
        try:
            parse(item)
        except ValueError:
            return f"{kind_label(kind)} 형식이 아닙니다"
        return None
    if kind == "object_ref":
        if not isinstance(item, str):
            return "객체 id가 아닙니다"
        try:
            uuid.UUID(item)
        except ValueError:
            return "객체 id가 아닙니다"
        return None
    # 파일은 값이 `properties` 에 살지 않는다 — 남은 값은 무엇이든 안 맞는다.
    return f"{kind_label(kind)} 속성은 값을 properties에 두지 않습니다"


def shape_problem(definition: PropertyDef, raw: Any) -> str | None:
    """저장값 하나가 정의의 **종류 · 여러 값**에 안 맞는 까닭 — 맞으면 None. 빈 값은 맞는
    것으로 본다(보이지 않는다)."""
    if raw is None or raw == "" or raw == []:
        return None
    if definition.multi:
        if not isinstance(raw, list):
            return "여러 값의 목록이 아닙니다"
        items = raw
    else:
        if isinstance(raw, list):
            return "값 하나만 담는 속성에 목록이 있습니다"
        items = [raw]
    for item in items:
        problem = _scalar_shape(definition.data_type, item)
        if problem:
            return problem
    return None


def constraint_problem(definition: PropertyDef, raw: Any) -> str | None:
    """모양은 맞는 저장값이 정의의 **제약**에 안 맞는 까닭 — 저장할 때와 같은 검사
    (`check_value`)."""
    items = raw if isinstance(raw, list) else [raw]
    try:
        for item in items:
            if item is not None and item != "":
                check_value(definition, item)
    except InvalidValue as caught:
        return caught.message
    return None


def _signal(db: Session, owner: ObjectType, key: str) -> bool:
    """이 타입의 객체에 `key` 로 남은 값이 **있을 수 있나** — 객체를 안 읽고 감사 기록으로.

    속성 삭제의 이름표는 「<slug>.<키>」 다(`routes.delete_property`). 같은 slug 를 쓰던
    다른 타입(지우고 다시 만든 타입)의 기록에도 맞을 수 있다. 그때는 읽어 볼 뿐이다(잘못
    건너뛰는 쪽보다 낫다)."""
    found = db.scalar(
        select(AuditEntry.id)
        .where(
            AuditEntry.action == "ontology.property.delete",
            AuditEntry.target_label == f"{owner.slug}.{key}",
        )
        .limit(1)
    )
    return found is not None


def _values(db: Session, type_id: uuid.UUID, key: str, *, limit: int) -> Iterator[list[Any]]:
    """그 키에 값이 있는 객체(지운 것 포함)의 그 칸 — 덩어리로. `limit` 까지만."""
    last: uuid.UUID | None = None
    seen = 0
    while True:
        size = min(READ_CHUNK, limit - seen)
        if size <= 0:
            return
        stmt = (
            select(ObjectInstance.id, ObjectInstance.properties[key])
            .where(ObjectInstance.type_id == type_id, ObjectInstance.properties.has_key(key))
            .order_by(ObjectInstance.id)
            .limit(size)
        )
        if last is not None:
            stmt = stmt.where(ObjectInstance.id > last)
        rows = list(db.execute(stmt))
        if not rows:
            return
        seen += len(rows)
        last = rows[-1][0]
        yield [raw for _id, raw in rows]


def leftover(db: Session, owner: ObjectType, definition: PropertyDef) -> Leftover | None:
    """`owner` 타입의 객체에 `definition.key` 로 남은 값 — 없으면(또는 남을 길이 없었으면)
    None."""
    if not _signal(db, owner, definition.key):
        return None
    out = Leftover()
    for chunk in _values(db, owner.id, definition.key, limit=CAP + 1):
        for raw in chunk:
            out.count += 1
            if out.count > CAP:
                continue
            problem = shape_problem(definition, raw)
            if problem is None:
                if raw not in (None, "", []) and constraint_problem(definition, raw):
                    out.loose += 1
                continue
            out.misfits += 1
            if len(out.samples) < SAMPLES:
                out.samples.append((key_of(raw)[:SAMPLE_CHARS], problem))
    return out if out.count else None


def _counted(found: Leftover) -> str:
    return f"{CAP:,}건 이상" if found.partial else f"{found.count:,}건"


def warning(name: str, found: Leftover) -> str:
    """「저장된 값 N건이 다시 보입니다」."""
    loose = (
        f" 그중 {found.loose:,}건은 현재 정의의 제약(고를 값, 범위, 형식 규칙)에 맞지 않아, "
        "보이기는 하지만 해당 객체를 수정할 때 거절됩니다."
        if found.loose
        else ""
    )
    tail = f" 앞의 {CAP:,}건만 새 정의에 맞는지 확인했습니다." if found.partial else ""
    return (
        f"속성 {name}: 예전에 삭제한 같은 키의 속성이 남긴 저장값 {_counted(found)}이 다시 "
        f"보입니다(삭제한 객체 포함).{loose}{tail}"
    )


def refusal(name: str, definition: PropertyDef, found: Leftover) -> str:
    """새 정의의 종류에 안 맞는 남은 값이 있어 막는 말."""
    shown = ", ".join(f"‘{value}’({why})" for value, why in found.samples)
    kind = f"{kind_label(definition.data_type)}{', 여러 값' if definition.multi else ''}"
    return (
        f"속성 {name}: 예전에 삭제한 같은 키의 속성이 남긴 저장값 {_counted(found)} 중 "
        f"{found.misfits:,}건이 새 정의의 종류({kind})에 맞지 않습니다. 예: {shown}. 이대로 "
        "추가하면 그 값이 그대로 보이고, 해당 객체는 다음에 수정할 때 거절됩니다. 저장값에 "
        "맞는 종류로 추가한 뒤 ‘종류 변경’으로 바꾸거나, 그 값이 필요 없으면 다른 키를 "
        "사용하십시오."
    )
