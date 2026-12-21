"""관계를 맺을 수 있는가 — **DB 가 못 잡는 것들.**

엣지 표에는 유니크 하나뿐이다. 나머지 셋은 관계 **종류**가 정하는 규칙이라
데이터에 있고, 그래서 여기서 본다:

    허용 타입    「공급사를 시험함」 같은 말이 안 되는 관계를 막는다. 끝에는 인터페이스도
                 적힌다 — 그 인터페이스를 구현한 타입이면 된다(ADR 0006)
    개수 제약    「한 부품의 공급사는 하나」 를 지킨다
    순환 가드    자기 조상을 자식으로 넣으면 트리가 무한히 돈다

**한 곳에 모으는 이유**는 이 틀의 다른 판정과 같다 — 흩뿌리면 「화면에서는
되는데 저장이 안 되는」 경우가 생기고, 그때 어느 쪽이 맞는지 알 방법이 없다.

## 함께 맺을 때 — 제한 쪽 끝을 잠근다

개수 제약은 「이미 선이 있나」 를 읽어 본 뒤 넣는다. DB 유일 제약은 출발 · 도착 · 관계가 모두
같은 선만 막으므로, 같은 부품에 A사와 B사를 **같은 순간에** 맺으면(AI 의 나란한 도구 호출,
사람과 동기화가 겹침) 둘 다 커밋 전의 「없음」 을 보고 둘 다 넣었다 — 하나만 둘 수 있는
공급사가 둘이 됐다(SP ADR 0123 G11). 그래서 세기 전에 **제한 쪽 끝**(하나만 둘 수 있는 쪽)의
객체 줄을 잠근다(`FOR NO KEY UPDATE` — 같은 끝을 세는 둘째는 첫째의 커밋을 기다렸다가 그 선을
보고 거절된다). 그 끝을 가리키는 다른 선 · 참조를 넣는 일(외래 키의 `KEY SHARE`)은 막지
않는다. 끝이 객체 줄이 아니면(원 표 — 부서 · 계정) (관계, 끝)의 자문 잠금으로 같은 일을 한다.

잠그는 차례는 늘 **id 차례**다(`hold_ends`). 관계 파일 적용은 파일 전체의 제한 쪽 끝을 계획
앞에서 한 번에 잠근다(`bulk._hold_file_ends`) — 줄마다 파일 차례로 잡으면 같은 끝들을 반대
차례로 적은 두 적용이 서로 기다리다 한쪽이 교착으로 통째로 실패하고, 줄마다 문장이 둘씩 늘어
적용이 느려진다.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable

from sqlalchemy import select, text, true
from sqlalchemy.orm import Session

from app.modules.objects.models import ObjectInstance, ObjectLink, ObjectRelation
from app.modules.ontology import interfaces
from app.modules.ontology.models import ObjectType, RelationType
from app.shared.batches import chunks
from app.shared.errors import Conflict, NotFound, code


def relation_type(db: Session, slug: str) -> RelationType:
    row = db.scalar(select(RelationType).where(RelationType.slug == slug))
    if row is None:
        raise NotFound(code("OBJECTS", 20), f"관계 종류를 찾을 수 없습니다: {slug}")
    if not row.is_active:
        raise Conflict(code("OBJECTS", 21), f"{row.label}은 지금 쓰지 않는 관계 종류입니다.")
    return row


def require_endpoints_allowed(
    db: Session, kind: RelationType, src: ObjectInstance, dst: ObjectInstance
) -> None:
    """양끝이 이 관계가 허용한 타입인가.

    **안 막으면 말이 안 되는 관계가 데이터에 남고, 그 뒤로 그 데이터로는
    아무것도 못 믿는다.**
    """
    types = {row.id: row for row in db.scalars(select(ObjectType))}
    src_type = types.get(src.type_id)
    dst_type = types.get(dst.type_id)
    require_end_types_allowed(
        db, kind, src_type.slug if src_type else "", dst_type.slug if dst_type else ""
    )


def require_end_types_allowed(
    db: Session,
    kind: RelationType,
    src_slug: str,
    dst_slug: str,
    ends: interfaces.Ends | None = None,
) -> None:
    """타입 slug 로 보는 같은 검사 — 한쪽 끝이 system 객체(행이 없는 것)여도 된다.

    `ends` 는 **이미 읽어 둔** 정의(`interfaces.load_ends`). 일괄 가져오기가 줄마다 부르므로,
    안 주면 파일 한 장에 타입 표를 오천 번 읽는다.
    """
    if not kind.src_type_slugs and not kind.dst_type_slugs:
        return
    #: 이름 — **오류에 slug 를 그대로 쓰면 아무도 못 읽는다.** 화면에는 「부품」 이라고 적혀
    #: 있는데 메시지는 `part_87b8` 라고 말한다.
    known = ends if ends is not None else interfaces.load_ends(db)

    def check(slug: str, allowed: list[str] | None, what: str) -> None:
        if known.allows(allowed, slug):
            return
        raise Conflict(
            code("OBJECTS", 22),
            f"{kind.label}의 {what}은 {known.describe(allowed or [])} 만 됩니다. "
            f"{known.labels.get(slug, '알 수 없는 타입')}은 안 됩니다.",
        )

    check(src_slug, kind.src_type_slugs, "출발")
    check(dst_slug, kind.dst_type_slugs, "도착")


#: 끝 여럿의 자문 잠금 — 배열 차례(번호 차례로 넘긴다)대로 하나씩.
_LOCK_EACH = text(
    "SELECT count(pg_advisory_xact_lock(k)) FROM unnest(CAST(:ks AS bigint[])) AS k"
)


def _end_number(kind: RelationType, end_id: uuid.UUID) -> int:
    """객체 줄이 없는 끝의 잠금 번호 — 64비트(부호 있는), (관계, 끝)마다."""
    token = f"objects:cardinality:{kind.slug}:{end_id}"
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def limited_ends(kind: RelationType, src_id: uuid.UUID, dst_id: uuid.UUID) -> list[uuid.UUID]:
    """**제한 쪽 끝** — 하나만 둘 수 있는 쪽. `one_to_one` · `many_to_one` 이면 출발,
    `one_to_one` · `one_to_many` 면 도착이다(`many_to_many` 는 없다)."""
    ends: list[uuid.UUID] = []
    if kind.cardinality in ("one_to_one", "many_to_one"):
        ends.append(src_id)
    if kind.cardinality in ("one_to_one", "one_to_many") and dst_id not in ends:
        ends.append(dst_id)
    return ends


def hold_ends(
    db: Session,
    ends: Iterable[tuple[RelationType, uuid.UUID]],
    *,
    also: Iterable[uuid.UUID] = (),
) -> None:
    """(관계 종류, 제한 쪽 끝)들을 **한 차례로** 트랜잭션 끝까지 잠근다(모듈 설명의 「함께 맺을
    때」) — 선 하나(`_hold_limited_ends`)든 관계 파일 전체(`bulk._hold_file_ends`)든 묶음
    되돌리기든 같은 차례다.

    객체 줄은 **id 차례로** 덩어리마다 한 문장에 잠근다 — 같은 끝들을 서로 다른 차례로 잡는
    둘(반대 차례의 관계 파일 둘, `one_to_one` 의 양끝)이 서로 기다리다 교착하지 않게. 일괄
    수정 · 병합의 줄 잠금(`lifecycle._lock_for_rewrite`)도 id 차례다. 줄이 없는 끝(원 표 —
    부서 · 계정)만 (관계, 끝)의 자문 잠금을 **번호 차례로** 잡는다. 객체 줄을 먼저, 자문
    잠금을 뒤에 — 차례가 늘 같다.

    `also` 는 부르는 쪽이 어차피 같은 잠금(`FOR NO KEY UPDATE`)으로 쥘 다른 객체 줄이다 — 끝과
    **한 id 차례로** 함께 잡는다(묶음 되돌리기가 이 판이 만들거나 고친 객체를 넘긴다). 두
    문장으로 나눠 잡으면 앞에서 쥔 큰 id 를 든 채 작은 id 를 기다리게 되어, 둘 다 쥐려는 id
    차례의 다른 쓰기와 서로 기다린다."""
    pairs = list(ends)
    extra = set(also)
    if not pairs and not extra:
        return
    locked: set[uuid.UUID] = set()
    for part in chunks(sorted({end for _, end in pairs} | extra)):
        locked.update(
            db.scalars(
                select(ObjectInstance.id)
                .where(ObjectInstance.id.in_(part))
                .order_by(ObjectInstance.id)
                .with_for_update(key_share=True)
            )
        )
    rest = sorted({_end_number(kind, end) for kind, end in pairs if end not in locked})
    for part_numbers in chunks(rest):
        db.execute(_LOCK_EACH, {"ks": part_numbers})


def require_cardinality(
    db: Session,
    kind: RelationType,
    src_id: uuid.UUID,
    dst_id: uuid.UUID,
    *,
    skip: uuid.UUID | None = None,
    skip_link: uuid.UUID | None = None,
    lock: bool = True,
) -> None:
    """개수 제약을 지키는가.

    **없으면 「한 부품의 공급사는 하나」 가 조용히 여럿이 된다.** 그 상태는
    화면에서 「왜 둘이 뜨지」 로만 드러나고, 그때는 어느 쪽이 맞는지 모른다.

    `skip` 은 옮기는 관계(`object_relations`) 자신, `skip_link` 는 옮기는 원 표 선
    (`object_links`) 자신이다 — 병합이 진 쪽의 선을 이긴 쪽으로 옮길 때, 그 선은 아직 진 쪽에
    걸려 있어 바뀌지 않는 끝(상대 객체 · 부서 · 계정)에서 세어졌다. 안 빼던 때는 그 끝이
    하나만인 종류의 선을 다른 선이 없는데도 「하나만」 에 걸린 것으로 보고 버렸다(SP ADR 0123
    N4).

    세기 전에 제한 쪽 끝을 잠근다(`hold_ends`, SP ADR 0123 G11) — 잠금은 트랜잭션이 끝날 때
    풀리므로, 이 검사 뒤에 넣는 선도 같은 끝을 세는 다른 요청과 겹치지 않는다. `lock=False` 는
    둘에만 준다:

    - **아무것도 쓰지 않는 미리 보기** — 관계 파일의 계획(10만 줄 계획이 그 객체들의 수정을 몇
      분씩 막지 않게). 적용은 다시 세며 잠근다(`bulk.apply_relations`).
    - **부르는 쪽이 그 끝을 이미 쥐었을 때** — 관계 파일 적용은 파일 전체의 제한 쪽 끝을 계획
      앞에서 id 차례로 한 번에 잠근다(`bulk._hold_file_ends`). 병합의 선 옮기기는 개수가 느는
      끝(이긴 쪽)을 `_lock_for_rewrite` 가 이미 쥐었다(`lifecycle.merge_into`).
    """
    mine = ObjectRelation.id != skip if skip is not None else true()
    mine_link = ObjectLink.id != skip_link if skip_link is not None else true()
    src_limited = kind.cardinality in ("one_to_one", "many_to_one")
    dst_limited = kind.cardinality in ("one_to_one", "one_to_many")
    if lock:
        hold_ends(db, [(kind, end) for end in limited_ends(kind, src_id, dst_id)])

    # 선은 두 표에 있다 — 양끝이 객체면 `object_relations`, 한쪽이 system 이면
    # `object_links`. 한쪽만 세면 「공급사는 하나」 가 부서 끝에서 조용히 둘이 된다.
    if src_limited:
        existing = db.scalar(
            select(ObjectRelation.id).where(
                ObjectRelation.relation == kind.slug,
                ObjectRelation.src_object_id == src_id,
                mine,
            )
        ) or db.scalar(
            select(ObjectLink.id).where(
                ObjectLink.relation == kind.slug, ObjectLink.src_id == src_id, mine_link
            )
        )
        if existing is not None:
            raise Conflict(
                code("OBJECTS", 23),
                f"{kind.label}은 하나만 맺을 수 있습니다. 있는 것을 먼저 끊으세요.",
            )

    if dst_limited:
        existing = db.scalar(
            select(ObjectRelation.id).where(
                ObjectRelation.relation == kind.slug,
                ObjectRelation.dst_object_id == dst_id,
                mine,
            )
        ) or db.scalar(
            select(ObjectLink.id).where(
                ObjectLink.relation == kind.slug, ObjectLink.dst_id == dst_id, mine_link
            )
        )
        if existing is not None:
            raise Conflict(
                code("OBJECTS", 24),
                f"{kind.label}의 도착 쪽은 하나만 받을 수 있습니다. 있는 것을 먼저 끊으세요.",
            )


def require_no_cycle(
    db: Session, kind: RelationType, src_id: uuid.UUID, dst_id: uuid.UUID
) -> None:
    """이으면 순환이 생기는가.

    **자기 조상을 자식으로 넣는 순간 트리 렌더가 무한히 돈다** — 그 상태는
    화면이 멈추는 것으로만 드러나고, 어디를 고쳐야 하는지는 아무 데도 안 적힌다.

    재귀 CTE 로 도착점의 조상을 훑는다. `graph.py` 의 트래버설과 같은 모양이지만
    **여기서는 「닿는가」 만** 보므로 깊이를 안 센다.
    """
    if not kind.acyclic:
        return
    if src_id == dst_id:
        raise Conflict(code("OBJECTS", 25), "자기 자신과는 맺을 수 없습니다.")

    # dst 에서 출발해 같은 관계를 따라 올라가다 src 를 만나면 순환이다.
    reachable = db.execute(
        text("""
            WITH RECURSIVE walk(id) AS (
                SELECT dst_object_id FROM object_relations
                 WHERE src_object_id = :dst AND relation = :rel
                UNION
                SELECT r.dst_object_id FROM object_relations r
                  JOIN walk w ON r.src_object_id = w.id
                 WHERE r.relation = :rel
            )
            SELECT 1 FROM walk WHERE id = :src LIMIT 1
        """),
        {"dst": str(dst_id), "src": str(src_id), "rel": kind.slug},
    ).scalar()

    if reachable:
        raise Conflict(
            code("OBJECTS", 26),
            f"이으면 {kind.label}에 순환이 생깁니다. "
            "돌아오는 길이 있으면 트리를 그릴 수 없습니다.",
        )
