"""변경 이력(감사 목록)을 **보는 사람의 눈으로** — 못 보는 객체의 이름을 뺀다(SP ADR 0123 A3).

감사 기록은 쓴 그대로 남는다(고칠 수 있으면 감사가 아니다). 관계 · 병합 기록은 그때 본 끝의
이름을 박아 둔다(`audit.relation_ends` 의 `src_label` · `dst_label`, 병합의
`merged_from_label`). 객체 이력(`history`)은 이것을 보는 사람에 맞게 가리는데, 변경 이력
화면(`GET /api/audit/entries`)과 MCP `audit_recent` 는 그대로 냈다 — 내 부서 객체와 비공개
부서의 객체를 이은 기록에서 그 객체의 이름이 보였다.

그래서 응답하기 전에 여기서 거른다 — **객체 이력과 같은 판정**(`system.hidden_objects`)으로:

- 관계 기록 — 보는 사람이 지금 못 보는 끝의 이름을 「(볼 수 없는 객체)」 로 바꾸고, 이름표
  (`target_label`)도 그 끝을 가린 모양으로 다시 짓는다. 이름표는 쓰는 자리마다 꼴이 달라
  (「A -uses-> B」 · 「A · uses」 · 끝의 id) 이름만 덜어 낼 수 없다. 묶음 되돌리기가 남긴 끊은
  선의 속성 · 근거(`removed`)는 뺀다 — 못 보는 끝과 이은 선은 「관련 객체」 에도 안 보인다.
- 병합 기록 — 진 쪽을 못 보면 그 이름을 가린다.
- 지우기 · 병합이 까닭에 걸린 객체의 이름을 박은 기록(「<지운 것> 을 삭제하면서 참조를 비움」 ·
  「<진 쪽> 을 <이긴 쪽> 에 합침」)은 걸린 객체를 못 보면 이름 없는 까닭으로
  (`history.told_reason` — 객체 이력과 같은 판정).

시스템 관리자에게는 질의를 하나도 더하지 않는다. 감사 목록은 기록 때의 부서로 고르므로
객체가 다른 부서로 옮겨 간 뒤에도 옛 기록은 옛 부서 관리자에게 보인다 — 가리기는 지금
부서로 한다.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.accounts.models import User
from app.modules.audit.models import AuditEntry
from app.modules.objects import history, system
from app.modules.objects.models import ObjectInstance
from app.shared.batches import chunks
from app.shared.extensions import AuditView

#: 관계를 맺고 끊고 고친 기록이 서는 표 — 양 끝을 id(`src` · `dst`)와 그때의 이름(`src_label` ·
#: `dst_label`)으로 남긴다. 객체 이력도 이 표들에서 찾는다(`history._entries`).
RELATION_TABLES = frozenset({"object_relations", "object_links"})


def shown(db: Session, viewer: User, rows: Sequence[AuditEntry]) -> dict[uuid.UUID, AuditView]:
    """`extensions.register_audit_view(shown)` 로 등록된다 — 손댄 기록만 싣는다."""
    if viewer.is_system_admin or not rows:
        return {}
    named = {one for row in rows for one in _named(row)}
    if not named:
        return {}
    hidden = {
        str(one)
        for one in system.hidden_objects(db, viewer, {uuid.UUID(one) for one in named})
    }
    if not hidden:
        return {}
    names = _names(db, rows, hidden)
    out: dict[uuid.UUID, AuditView] = {}
    for row in rows:
        view = _view(row, hidden, names)
        if view is not None:
            out[row.id] = view
    return out


def _id(value: Any) -> str | None:
    """객체 id 모양이면 그 글자(대소문자 · 모양을 맞춘 것), 아니면 None."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def _own(row: AuditEntry) -> str:
    """기록의 주인 객체 — 객체 기록이면 그 객체, 아니면 없음. 이름을 박은 까닭에서 뺀다."""
    return str(row.target_id) if row.target_table == "objects" and row.target_id else ""


def _named(row: AuditEntry) -> set[str]:
    """이 기록에 이름이 박혔을 수 있는 객체의 id — 관계의 양 끝, 병합에서 진 쪽, 이름을 박은
    까닭에 걸린 객체."""
    changes = row.changes or {}
    keys = ("src", "dst") if row.target_table in RELATION_TABLES else ()
    found = {_id(changes.get(key)) for key in keys}
    if "merged_from_label" in changes:
        found.add(_id(changes.get("merged_from")))
    return {one for one in found if one is not None} | history.reason_names(row, _own(row))


def _names(db: Session, rows: Sequence[AuditEntry], hidden: set[str]) -> dict[str, str]:
    """끝을 가려 이름표를 다시 지을 관계 기록에서, **이름을 안 남긴 보이는 끝**의 지금 이름 —
    지우기가 끊은 선은 끝의 이름을 비워 두고 이름표에 id 만 적었다."""
    wanted: set[uuid.UUID] = set()
    for row in rows:
        if row.target_table not in RELATION_TABLES:
            continue
        changes = row.changes or {}
        ends = {side: _id(changes.get(side)) for side in ("src", "dst")}
        if not any(one in hidden for one in ends.values()):
            continue
        for side, one in ends.items():
            if one is not None and one not in hidden and not changes.get(f"{side}_label"):
                wanted.add(uuid.UUID(one))
    out: dict[str, str] = {}
    for part in chunks(sorted(wanted)):
        for found_id, label in db.execute(
            select(ObjectInstance.id, ObjectInstance.label).where(ObjectInstance.id.in_(part))
        ):
            out[str(found_id)] = label
    return out


def _relation(
    changes: dict[str, Any], hidden: set[str], names: dict[str, str]
) -> tuple[dict[str, Any], str] | None:
    """관계 기록의 끝 중 못 보는 것이 있으면 (가린 기록, 다시 지은 이름표), 없으면 None."""
    ends = {side: _id(changes.get(side)) for side in ("src", "dst")}
    if not any(one in hidden for one in ends.values()):
        return None
    out = {key: value for key, value in changes.items() if key != "removed"}
    shown_ends: dict[str, str] = {}
    for side, one in ends.items():
        if one is not None and one in hidden:
            out[f"{side}_label"] = system.HIDDEN_LABEL
            shown_ends[side] = system.HIDDEN_LABEL
        else:
            label = str(changes.get(f"{side}_label") or "")
            shown_ends[side] = label or names.get(one or "", "?")
    relation = str(changes.get("relation") or "")
    return out, f"{shown_ends['src']} -{relation}-> {shown_ends['dst']}"


def _view(row: AuditEntry, hidden: set[str], names: dict[str, str]) -> AuditView | None:
    """기록 한 줄을 보는 사람에게 보일 모양 — 손댈 것이 없으면 None(그대로 낸다)."""
    changes: dict[str, Any] = dict(row.changes or {})
    target_label = row.target_label
    touched = False
    if row.target_table in RELATION_TABLES:
        relabeled = _relation(changes, hidden, names)
        if relabeled is not None:
            changes, target_label = relabeled
            touched = True
    if "merged_from_label" in changes and _id(changes.get("merged_from")) in hidden:
        changes["merged_from_label"] = system.HIDDEN_LABEL
        touched = True
    reason = history.told_reason(row, _own(row), hidden)
    if reason != row.reason:
        touched = True
    if not touched:
        return None
    return AuditView(target_label=target_label, changes=changes, reason=reason)
