"""받는 쪽 능력표의 **복사본** — 관리자가 「갱신」 을 누를 때 받아 두고, 저장 · 내보내기가
그것으로 거른다(`docs/해석-확장-설계.md` 5장).

서버 설정 표(`server_settings`)의 한 줄(`KEY`)에 둔다 — 값은 `{"tables": [받은 그대로],
"source": 바탕 주소}`, 받은 때와 사람은 그 줄의 `updated_at` · `updated_by`. 화면에서 바꾸는
정수 설정(`settings_store.KNOWN`)이 아니므로 설정 목록에는 나오지 않고 `set_int` 로 바꿀 수도
없다.

- **받은 그대로** 둔다 — 지금 읽지 않는 키(v2 판의 `follows`)도 남아, CompCore 가 그것을 읽게
  된 뒤 다시 받지 않아도 된다. 둘 때 한 번 읽어 보고(`capabilities.read`) 모양이 틀리면 두지
  않는다.
- 받지 못하면 **있던 복사본을 그대로 둔다** — 받는 쪽이 잠깐 꺼졌다고 거르기가 사라지지 않게.
- 복사본이 없으면(`None`) 거르지 않는다 — 능력표가 생기기 전과 같다.

## 저절로 받기(2026-12-11, SimEngBay 요청)

워커의 살림살이가 `CAPABILITIES_REFRESH_HOURS`(기본 24시간)마다 받는다(`auto_refresh`).
SimEngBay 를 올린 뒤 사람이 「갱신」 을 잊으면 새 해석 · 항목이 안 보이는 채로 남았다. 손
갱신은 그대로 있다.

- **받는 종류가 바뀌었을 때만 알린다** — 판 번호(`version` · `receiver_version`)를 뺀 지문
  (`kind_fingerprint`)으로 견주고, 무엇이 열리고 닫혔는지 몇 줄(`changes`)을 시스템 관리자에게.
- 실패하면 있던 복사본을 두고 기록만 하고, 한 시간 뒤 다시 해 본다(`RETRY_AFTER`). 사흘 넘게
  이어지면(`FAILING_NOTICE_AFTER`) 하루 한 번 알린다 — 까닭은 손 갱신과 같은 말
  (401 · 403 · 404).
- 이중화의 두 서버 워커가 함께 돌아도 한 번만 받는다 — 잠금(`singleton`)을 쥔 쪽이 DB 에 남은
  마지막 시도 시각을 보고 정한다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.conditions import capabilities
from app.core.conditions.registry import ANALYSES
from app.modules.notifications import services as notifications
from app.modules.server.models import ServerSetting
from app.shared import singleton
from app.shared.clients import simengbay
from app.shared.errors import AppError, code

log = logging.getLogger(__name__)

KEY = "simengbay_capabilities"
#: 저절로 받기의 상태 — 마지막 시도 · 실패 횟수 · 실패가 시작된 때 · 마지막 오류.
AUTO_KEY = "simengbay_capabilities_auto"
#: 실패한 뒤 다시 해 보는 간격 — 간격(하루)을 다 기다리면 잠깐의 끊김에도 하루가 빈다.
RETRY_AFTER = timedelta(hours=1)
#: 이만큼 이어서 못 받으면 시스템 관리자에게 알린다(하루 한 번 — `notify_system_admins_once`).
FAILING_NOTICE_AFTER = timedelta(days=3)
#: 알림 한 통에 싣는 바뀐 줄의 수 — 넘으면 「외 N가지」.
CHANGE_LINES = 8
#: 묶음 이름(능력표의 키 → 화면 말).
_GROUP_LABELS = {
    "constraints": "구속",
    "loads": "하중",
    "contacts": "접촉",
    "initial": "초기조건",
    "materials": "재료",
    "joints": "조인트",
    "force_elements": "힘 요소",
    "drivers": "구동",
    "body_loads": "바디 외력",
    "histories": "시간 이력",
}


def _row(db: Session) -> ServerSetting | None:
    row = db.get(ServerSetting, KEY)
    return row if row is not None and isinstance(row.value, dict) else None


def raw(db: Session) -> list[Any] | None:
    """받아 둔 그대로 — 화면이 솔버 목록 · 표를 그린다. 없으면 `None`."""
    row = _row(db)
    if row is None:
        return None
    tables = row.value.get("tables")
    return tables if isinstance(tables, list) else None


def tables(db: Session) -> list[capabilities.Table] | None:
    """거르는 데 쓰는 표 — 없으면 `None`(거르지 않는다). 둘 때 읽어 본 것이라 틀릴 일은 없지만,
    틀리면 거르지 않는 쪽으로 간다 — 복사본 때문에 저장이 막히면 사람이 고칠 길이 없다."""
    got = raw(db)
    if got is None:
        return None
    try:
        return capabilities.read(got)
    except capabilities.CapabilityError:
        return None


def accepts_contract(db: Session, number: int) -> bool:
    """이 설치의 받는 쪽이 그 판(`schema_version`)을 받나 — 복사본의 **모든** 솔버의 `contract`
    에 있어야 한다(작업의 솔버를 받는 쪽이 고르므로). 복사본이 없으면 모른다 — 받지 않는 것으로
    본다."""
    got = tables(db)
    return bool(got) and all(number in one.contract for one in got or [])


def fetched_at(db: Session) -> datetime | None:
    row = _row(db)
    return row.updated_at if row is not None else None


def status(db: Session) -> dict[str, Any]:
    """관리 화면 — 설정이 됐나(무엇이 비었나), 어디서 언제 받았나(저절로 · 손으로), 받은 표,
    저절로 받기의 다음 차례와 실패."""
    row = _row(db)
    hours = get_settings().capabilities_refresh_hours
    state = _auto(db)
    next_at = None
    if hours > 0 and simengbay.configured():
        last = _when(state.get("last_try_at"))
        next_at = last + _wait(state, timedelta(hours=hours)) if last else datetime.now(UTC)
    return {
        "configured": simengbay.configured(),
        "missing": simengbay.missing(),
        "base_url": simengbay.base_url(),
        "source": str(row.value.get("source") or "") if row is not None else "",
        "fetched_at": row.updated_at if row is not None else None,
        "mode": str(row.value.get("mode") or "") if row is not None else "",
        "auto_every_hours": hours,
        "next_at": next_at,
        "failures": int(state.get("failures") or 0),
        "failing_since": _when(state.get("failing_since")),
        "last_error": str(state.get("error") or ""),
        "tables": raw(db),
    }


def _fetch() -> Any:
    """받아 와 모양을 본다 — 못 받거나 모양이 틀리면 `AppError`(까닭은 화면 · 알림에
    그대로)."""
    try:
        got = simengbay.capabilities()
    except simengbay.SimEngBayUnavailable as failure:
        raise AppError(code("SERVER", 3), str(failure), status=502) from failure
    try:
        capabilities.read(got)
    except capabilities.CapabilityError as failure:
        raise AppError(
            code("SERVER", 4),
            f"SimEngBay의 능력표가 약속한 모양이 아닙니다: {failure} 받아 둔 능력표는 그대로 "
            "둡니다.",
            status=502,
        ) from failure
    return got


def _store(
    db: Session, got: Any, *, by: uuid.UUID | None, mode: str, now: datetime
) -> list[str]:
    """복사본을 바꾸고 **받는 종류가 바뀌었으면** 시스템 관리자에게 알린다. 바뀐 줄을 돌려준다.
    커밋한다."""
    row = db.get(ServerSetting, KEY)
    before = row.value.get("tables") if row is not None and row.value else None
    value = {
        "tables": got,
        "source": simengbay.base_url(),
        "mode": mode,
        "kinds": kind_fingerprint(got),
    }
    if row is None:
        db.add(ServerSetting(key=KEY, value=value, updated_by=by))
    else:
        row.value = value
        row.updated_by = by
        # 받은 것이 같아도 받은 때는 새로 — 「언제 마지막으로 확인했나」 가 이 줄의 뜻이다.
        row.updated_at = now
    _save_auto(db, last_try_at=now, last_ok_at=now, failures=0, failing_since=None, error="")
    changed: list[str] = []
    if before is not None and kind_fingerprint(before) != value["kinds"]:
        changed = changes(before, got)
        shown = changed[:CHANGE_LINES]
        more = len(changed) - len(shown)
        how = "저절로" if mode == "auto" else "손으로"
        notifications.notify_system_admins(
            db,
            kind=notifications.CAPABILITIES_CHANGED,
            title="해석 쪽 능력표의 받는 종류가 바뀌었습니다",
            body="\n".join(shown)
            + (f"\n외 {more}가지" if more > 0 else "")
            + f"\n({how} 받음 — 서버 화면에서 표를 확인하십시오.)",
            link="/admin/server",
        )
    db.commit()
    return changed


def refresh(db: Session, *, by: uuid.UUID) -> dict[str, Any]:
    """받아 와 복사본을 바꾼다. 못 받거나 모양이 틀리면 **있던 것을 두고** 까닭을 말한다."""
    got = _fetch()
    _store(db, got, by=by, mode="manual", now=datetime.now(UTC))
    return status(db)


def _due(state: dict[str, Any], now: datetime, every: timedelta) -> bool:
    last = _when(state.get("last_try_at"))
    return last is None or now - last >= _wait(state, every)


def _wait(state: dict[str, Any], every: timedelta) -> timedelta:
    """다음 시도까지 — 성공한 뒤면 간격, 실패하고 있으면 그보다 짧은 `RETRY_AFTER`."""
    return min(every, RETRY_AFTER) if int(state.get("failures") or 0) else every


def auto_refresh(*, now: datetime | None = None) -> str:
    """**저절로 받기 한 차례** — 차례가 됐으면 받는다. 무엇을 했는지 한 낱말로(`off` · `busy` ·
    `not_due` · `ok` · `failed`). 예외를 내지 않는다 — 워커의 살림살이가 부른다.

    잠금을 쥔 쪽만 본다 — 두 서버의 워커가 같은 때 깨도 한 번만 받는다. 차례는 DB 에 남은
    마지막 시도로 정한다(프로세스의 시계가 아니라 — 재시작 · 두 서버가 같은 답을 내게)."""
    hours = get_settings().capabilities_refresh_hours
    if hours <= 0 or not simengbay.configured():
        return "off"
    now = now or datetime.now(UTC)
    with singleton.held("simengbay-capabilities-auto") as db:
        if db is None:
            return "busy"
        state = _auto(db)
        # 읽은 트랜잭션을 **받기 전에 닫는다** — SimEngBay 의 답(최대 15초)을 기다리는 동안
        # `server_settings` 의 잠금을 쥔 채로 있지 않게(같은 때의 마이그레이션이 기다린다 —
        # SimEngBay 의 검토, 2026-12-11). advisory 잠금은 세션 단위라 그대로다.
        db.rollback()
        if not _due(state, now, timedelta(hours=hours)):
            return "not_due"
        try:
            got = _fetch()
        except AppError as failure:
            _failed(db, state, failure.message, now)
            return "failed"
        _store(db, got, by=None, mode="auto", now=now)
        return "ok"


def _failed(db: Session, state: dict[str, Any], reason: str, now: datetime) -> None:
    """한 번 실패는 기록만 — 사흘 넘게 이어지면 시스템 관리자에게(하루 한 번). 커밋한다."""
    since = _when(state.get("failing_since")) or now
    failures = int(state.get("failures") or 0) + 1
    _save_auto(
        db,
        last_try_at=now,
        last_ok_at=_when(state.get("last_ok_at")),
        failures=failures,
        failing_since=since,
        error=reason,
    )
    log.warning("해석 쪽 능력표를 저절로 받지 못했습니다(%d번째 잇달아): %s", failures, reason)
    if now - since >= FAILING_NOTICE_AFTER:
        notifications.notify_system_admins_once(
            db,
            kind=notifications.CAPABILITIES_FAILING,
            title="해석 쪽 능력표를 사흘 넘게 받지 못했습니다",
            body=f"{reason} 받아 둔 능력표는 그대로 씁니다. 고친 뒤 「서버 → 해석 쪽 능력표 → "
            "갱신」 으로 바로 받을 수 있습니다.",
            link="/admin/server",
            now=now,
        )
    db.commit()


def _auto(db: Session) -> dict[str, Any]:
    row = db.get(ServerSetting, AUTO_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _save_auto(
    db: Session,
    *,
    last_try_at: datetime | None,
    last_ok_at: datetime | None,
    failures: int,
    failing_since: datetime | None,
    error: str,
) -> None:
    value = {
        "last_try_at": last_try_at.isoformat() if last_try_at else None,
        "last_ok_at": last_ok_at.isoformat() if last_ok_at else None,
        "failures": failures,
        "failing_since": failing_since.isoformat() if failing_since else None,
        "error": error,
    }
    row = db.get(ServerSetting, AUTO_KEY)
    if row is None:
        db.add(ServerSetting(key=AUTO_KEY, value=value))
    else:
        row.value = value


def _when(text: Any) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None


def kind_fingerprint(tables: Any) -> str:
    """**받는 종류의 지문** — 장마다 판 번호(`version` · `receiver_version`)를 빼고 나머지를
    정렬한 JSON 의 sha256. 판 번호만 바뀐 갱신은 같은 지문이다(조용히 둔다)."""
    stripped = [
        {k: v for k, v in one.items() if k not in ("version", "receiver_version")}
        if isinstance(one, dict)
        else one
        for one in (tables if isinstance(tables, list) else [tables])
    ]
    stripped.sort(key=lambda one: json.dumps(one, sort_keys=True, ensure_ascii=False))
    text = json.dumps(stripped, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _paths(tables: Any) -> set[tuple[str, ...]]:
    """받는 것을 낱낱의 길로 — (솔버,) · (솔버, 판 n) · (솔버, 해석) · (솔버, 해석, 묶음,
    항목)."""
    out: set[tuple[str, ...]] = set()
    for one in tables if isinstance(tables, list) else []:
        if not isinstance(one, dict):
            continue
        solver = str(one.get("solver") or "?")
        out.add((solver,))
        for number in one.get("contract") or []:
            out.add((solver, f"계약 판 {number}"))
        for kind, analysis in (one.get("analyses") or {}).items():
            out.add((solver, kind))
            if not isinstance(analysis, dict):
                continue
            for group, label in _GROUP_LABELS.items():
                items = analysis.get(group)
                if items is None:
                    continue  # 없는 묶음은 거르지 않는다는 뜻 — 길로 세지 않는다
                for item in items:
                    name = item.get("name") if isinstance(item, dict) else item
                    out.add((solver, kind, label, str(name)))
            for field, items in (analysis.get("fields") or {}).items():
                for item in items or []:
                    name = item.get("name") if isinstance(item, dict) else item
                    out.add((solver, kind, f"칸 {field}", str(name)))
    return out


def _say(path: tuple[str, ...]) -> str:
    solver, *rest = path
    if not rest:
        return f"솔버 {solver}"
    kind = rest[0]
    shown = ANALYSES[kind].label if kind in ANALYSES else kind
    if len(rest) == 1:
        return (
            f"{solver} · {shown}" if not kind.startswith("계약 판") else f"{solver} · {kind}"
        )
    return f"{solver} · {shown} · {rest[1]} {rest[2]}"


def changes(before: Any, after: Any) -> list[str]:
    """무엇이 열리고 닫혔나 — 한 줄씩. 솔버 · 해석이 통째로 열리거나 닫히면 그 아래 항목은 줄로
    세지 않는다(그 한 줄이 말한다)."""
    old, new = _paths(before), _paths(after)
    lines: list[str] = []
    for verb, gone, kept in (("열림", new - old, old), ("닫힘", old - new, new)):
        for path in sorted(gone):
            # 윗길이 함께 열리거나 닫혔으면 그 줄이 말한다.
            if any(path[:n] in gone and path[:n] not in kept for n in range(1, len(path))):
                continue
            lines.append(f"{_say(path)} {verb}")
    return lines
