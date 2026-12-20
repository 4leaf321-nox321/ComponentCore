"""정의 가져오기 계획의 **지문** — 미리 본 그 계획만 적용한다(SP ADR 0103 §3).

정의 가져오기와 스냅샷 복원은 적용하는 순간의 사실로 다시 계획해 넣는다. 사람이 미리 보고
「적용」 을 누르는 사이 다른 가져오기 · 화면 수정 · 동기화가 계획을 바꾸면, 사람이 읽지 않은
계획이 적용됐다. 그래서 미리 보기의 `fingerprint` 를 적용에 `expected_fingerprint` 로 돌려받아,
다르면 아무것도 안 바꾸고 409 로 거절한다. 안 보내면(옛 화면 · 스크립트) 예전처럼 지금
계획대로 적용한다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable

from app.modules.ontology import importer, retype
from app.shared.errors import Conflict, code

CHANGED = code("ONTOLOGY", 95)
CHANGED_MESSAGE = (
    "미리 본 뒤 정의나 객체가 바뀌어, 지금 계획이 미리 본 계획과 다릅니다. 아무것도 바꾸지 "
    "않았습니다. 다시 미리 보고 새 계획을 확인한 뒤 적용하십시오."
)

#: 경고 속의 수 — 지문에서는 `#` 로 바꾼다. 경고에 지금 객체 수가 섞여, 쓰기가 잦은 타입은
#: 정의가 그대로여도 매번 「바뀌었다」 로 막힌다. 어떤 경고인지는 그대로 견준다.
_COUNTS = re.compile(r"\d[\d,]*(?:\.\d+)?")
#: 상한을 넘은 수(「20,000건 이상」)의 「이상」 도 뺀다. 안 빼면 수가 상한을 넘기만 해도 계획이
#: 바뀐 것으로 보인다.
_OVER = re.compile(r"(\d[\d,]*(?:\.\d+)?\s*(?:건|개)?)\s*이상")
_N = r"(\d[\d,]*)"
#: 그러나 **잃는 값의 수**는 남긴다. 1개를 비우는 계획을 읽고 고른 「적용」 이 1만 2천 개를
#: 비우는 계획에도 그대로 통하면 안 된다. 잃는 값의 경고는 셋이다: 종류 변경의 「N개 비움」
#: (`importer._plan_retypes`), 「…하는 값 N개」(`retype._LOSSY`), 「필수 속성인데 값을 비우는
#: 객체가 N개」(`retype.plan`). 이 문구를 바꾸면 여기도 바꾼다(시험이 본다).
_LOSSES = (
    re.compile(_N + r"개 비움"),
    re.compile(r"값을 비우는 객체가 " + _N + r"개"),
    re.compile(
        "(?:" + "|".join(re.escape(one) for one in retype._LOSSY.values()) + ") " + _N + "개"
    ),
)


def without_counts(text: str) -> str:
    """지문에 넣을 글 — 수를 `#` 로, 상한을 넘었다는 「이상」 은 지운다."""
    return _COUNTS.sub("#", _OVER.sub(r"\1", text))


def losses(warning: str) -> list[int]:
    """경고 한 줄에서 **잃는 값의 수** — 0 은 뺀다(잃는 것이 없는 종류 변경의 지문은 그대로).
    없으면 빈 목록."""
    counts = (
        int(found.replace(",", ""))
        for pattern in _LOSSES
        for found in pattern.findall(warning)
    )
    return [one for one in counts if one]


def losses_in(warnings: list[str]) -> list[list[int]]:
    """경고들에서 잃는 값의 수 — 잃는 것이 있는 줄만 차례대로(묶음의 지문이 쓴다)."""
    return [found for one in warnings if (found := losses(one))]


def fingerprint(prepared: importer.Plan) -> str:
    """계획의 지문 — 바뀌는 것(종류 · 이름 · 어떻게 · 칸 · 까닭) · 경고 · 오류. 경고의 수는
    지우되 **잃는 값의 수만은 견준다**(`losses`)."""
    body: dict[str, object] = {
        "changes": [
            [c.kind, c.owner_kind, c.slug, c.action, sorted(c.fields), c.via]
            for c in prepared.changes
        ],
        "warnings": [without_counts(one) for one in prepared.warnings],
        "errors": prepared.errors,
    }
    lost = [
        [index, found] for index, one in enumerate(prepared.warnings) if (found := losses(one))
    ]
    if lost:
        body["losses"] = lost
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def require_fingerprint(expected: str | None, actual: str) -> None:
    """적용 직전 — 미리 본 지문을 받았으면 지금 계획의 지문과 같아야 한다."""
    if expected and expected != actual:
        raise Conflict(CHANGED, CHANGED_MESSAGE, details={"expected_fingerprint": expected})


def guard(expected: str | None) -> Callable[[importer.Plan], None]:
    """`importer.apply(before_apply=…)` — 쓰기 전에 센 계획이 미리 본 것과 같아야 한다."""

    def check(prepared: importer.Plan) -> None:
        require_fingerprint(expected, fingerprint(prepared))

    return check
