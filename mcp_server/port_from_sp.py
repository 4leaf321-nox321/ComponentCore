"""SP 의 MCP 서버와 안내서에서 **기준정보(온톨로지) 도구**를 CompCore 로 옮긴다(ADR 0008).

    git -C ../StandardPlatform show 6e5a773:mcp_server/server.py > /tmp/sp_server.py
    git -C ../StandardPlatform show 6e5a773:mcp_server/guide/GUIDE.md > /tmp/sp_guide.md
    git -C ../StandardPlatform show 6e5a773:mcp_server/tests/test_server.py > /tmp/sp_test.py
    python3 mcp_server/port_from_sp.py /tmp/sp_server.py /tmp/sp_guide.md /tmp/sp_test.py
    cd backend && ruff format ../mcp_server --config pyproject.toml \
      && ruff check ../mcp_server --config pyproject.toml --fix   # 만든 뒤 한 번 — 커밋된 꼴이 된다

`mcp_server/ontology.py` · `mcp_server/guide/ONTOLOGY.md` · `mcp_server/tests/test_ontology_sp.py`
를 **다시 쓴다** — 그 둘은 손으로 고치지
않고 이 스크립트를 고친다. 손으로 줄 번호를 박지 않는다: 최상위 덩어리로 잘라 이름으로 고르므로 SP
가 바뀌어도 같은 방법으로 다시 옮긴다. CompCore 에만 있는 도구는 `ontology_links.py` 에 둔다.
"""

# ruff: noqa: E501 — 안내서 문장을 그대로 품는 생성 스크립트다(줄을 나누면 옮긴 글이 갈린다).
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = Path(sys.argv[1]).read_text(encoding="utf-8")
GUIDE = Path(sys.argv[2]).read_text(encoding="utf-8")
OUT = HERE / "ontology.py"
OUT_GUIDE = HERE / "guide" / "ONTOLOGY.md"
TESTS = Path(sys.argv[3]).read_text(encoding="utf-8")
OUT_TESTS = HERE / "tests" / "test_ontology_sp.py"

lines = SRC.split("\n")

# --- 최상위 덩어리 ----------------------------------------------------------------
START = re.compile(
    r"^(@|def |async def |class |# -{5,}|# --- |#: |if __name__|[A-Za-z_][A-Za-z0-9_]*\s*[:=])"
)
chunks: list[list[str]] = []
for line in lines:
    if START.match(line):
        lead = [one for one in (chunks[-1] if chunks else []) if one.strip()]
        only_lead = bool(lead) and all(one.startswith(("@", "#: ")) for one in lead)
        if chunks and only_lead and not line.startswith(("# ---", "if __name__")):
            chunks[-1].append(line)
            continue
        chunks.append([line])
    else:
        if not chunks:
            chunks.append([])
        chunks[-1].append(line)


def name_of(chunk: list[str]) -> str:
    for one in chunk:
        m = re.match(r"^class (\w+)", one)
        if m:
            return m.group(1)
        m = re.match(r"^(?:async )?def (\w+)\(", one)
        if m:
            return m.group(1)
        m = re.match(r"^(\w+)\s*[:=]", one)
        if m:
            return m.group(1)
        if one.startswith("if __name__"):
            return "__main__"
    return ""


named = [(name_of(chunk), chunk) for chunk in chunks]
index = {name: i for i, (name, _chunk) in enumerate(named) if name}

#: 들이지 않는 것 — 사유는 ontology.py 머리에 적는다.
DROP = {
    # 설치의 자기소개(`/api/server/profile`) — CompCore 에 그 API 가 없다.
    "PROFILE_TTL",
    "PROFILE_PATH",
    "PROFILE_LIVE_PATH",
    "_SYNC_TRANSPORT",
    "_profile_cache",
    "_CACHE_MAX",
    "_CONNECTING_TOKEN",
    "SAME_TOOLS_RULE",
    "_fetch_profile",
    "profile_now",
    "identity",
    "_install_identity",
    "_RememberToken",
    "http_app",
    "platform_profile",
    "platform_profile_update",
    # 확장 모듈 기제 — CompCore 는 넣지 않는다(AGENTS.md).
    "_EXT_NAME",
    "_EXT_METHODS",
    "extensions_schema",
    "extension_call",
    # 서버 껍데기는 CompCore 의 것을 쓴다.
    "API_BASE",
    "_JSON_RESPONSE",
    "BASE_INSTRUCTIONS",
    "mcp",
    "__main__",
}

first = index["_TRACE_PATH"]
body: list[str] = []
for name, chunk in named[first:]:
    if name in DROP:
        continue
    body.extend(chunk)
text = "\n".join(body)

# 「자기소개」 를 읽던 두 자리 — 지운다.
text = text.replace(
    """    # **어느 플랫폼의 안내서인가** — 같은 안내서를 여러 플랫폼이 낸다.
    platform = await _get(ctx, PROFILE_LIVE_PATH)
    return {
        "guide_version": version,
        "topic": "overview",
        "platform": platform
        if isinstance(platform, dict) and "error" not in platform
        else None,
""",
    """    return {
        "guide_version": version,
        "topic": "overview",
""",
)
text = text.replace(
    """    me = await _get(ctx, "/api/auth/me")
    if isinstance(me, dict) and "error" not in me:
        platform = await _get(ctx, PROFILE_LIVE_PATH)
        if isinstance(platform, dict) and "error" not in platform:
            me = {**me, "platform": platform}
    return me""",
    """    return await _get(ctx, "/api/auth/me")""",
)
assert "PROFILE_LIVE_PATH" not in text, "자기소개 자리가 남았다"

# 도구 등록 — SP 는 모듈의 `mcp` 에 곧장 붙인다. 여기서는 모았다가 CompCore 의 서버에 붙인다.
text = text.replace(
    """    def wrap(fn: Any) -> Any:
        return mcp.tool()(_traced(fn))

    return wrap""",
    """    def wrap(fn: Any) -> Any:
        wrapped = _traced(fn)
        _TOOLS.append(wrapped)
        return wrapped

    return wrap""",
)

# 이름 · 경로 — CompCore 에서 겹치는 것(ADR 0008).
renames = [
    ("async def get_guide(", "async def ontology_guide("),
    ("async def search(", "async def object_search("),
    ("async def job_status(", "async def task_status("),
    ("async def job_apply(", "async def task_apply("),
    ("async def jobs_list(", "async def tasks_list("),
    ("async def job_cancel(", "async def task_cancel("),
]
for old, new in renames:
    assert text.count(old) == 1, old
    text = text.replace(old, new)
text = text.replace('"/api/jobs', '"/api/tasks').replace('f"/api/jobs', 'f"/api/tasks')
text = text.replace('"/api/search"', '"/api/object-search"')
for old, new in (
    ("job_status", "task_status"),
    ("job_apply", "task_apply"),
    ("jobs_list", "tasks_list"),
    ("job_cancel", "task_cancel"),
):
    text = re.sub(rf"\b{old}\b", new, text)
text = re.sub(r"`search\(", "`object_search(", text)
text = text.replace("get_guide(topic=", "ontology_guide(topic=")
text = text.replace('"GUIDE.md")', '"ONTOLOGY.md")')
text = text.replace('os.environ.get("MCP_PORT", "8042")', 'os.environ.get("MCP_PORT", "8062")')
text = text.replace(
    "**StandardPlatform 작업을 시작하기 전에 먼저 부른다.**",
    "**기준정보(온톨로지)를 다루기 전에 먼저 부른다.**",
)
text = text.replace(
    "      - `extensions` 이 설치에만 있는 기능(확장) — 무엇을 부를 수 있나\n", ""
)
text = text.replace(
    "      - `platforms` 같은 도구를 가진 플랫폼이 여럿일 때 — 어디에 물을지 · 자기소개\n",
    "      - `platforms` SP 와 함께 붙어 있을 때 — 어디에 물을지(정본은 SP)\n",
)

# 401 은 결과가 아니라 예외로 — HWAX 게이트웨이가 위임 토큰을 다시 받는 신호(SP ADR 0028 결정 12,
# SP 에서는 6e5a773 뒤에 고쳤다). 규칙은 `backend_errors.py` 한 곳에 두고 여기서 부른다. 업로드
# 주소의 앱 포트는 개발(+1)에서 띄우는 쪽이 알려 준다(`PLATFORM_APP_PORT`, 2026-10-25).
for old, new in (
    (
        """def _unwrap(r: httpx.Response) -> Any:
    \"\"\"백엔드 응답 언래핑. 오류 봉투 {error: {code, message, details}} 면 {error,...}.\"\"\"
    if r.status_code < 400 and not r.content:""",
        """def _unwrap(r: httpx.Response) -> Any:
    \"\"\"백엔드 응답 언래핑. 오류 봉투 {error: {code, message, details}} 면 {error,...}.

    **401 만은 예외로 올린다**(`backend_errors.rejected`) — HWAX 게이트웨이가 위임 토큰을 새로
    받아 다시 부르는 신호다(CompCore 가 더함, SP ADR 0028 결정 12).\"\"\"
    if r.status_code == 401:
        raise rejected(r)
    if r.status_code < 400 and not r.content:""",
    ),
    (
        """        response.raise_for_status()
        return response.text""",
        """        if response.status_code == 401:  # 게이트웨이의 다시 받기 신호(`_unwrap` 과 같다)
            raise rejected(response)
        response.raise_for_status()
        return response.text""",
    ),
    (
        """    if port is not None and port == int(os.environ.get("MCP_PORT", "8062")):
        port -= 2""",
        """    if port is not None and port == int(os.environ.get("MCP_PORT", "8062")):
        # 개발은 앱이 +1(8061)이라 -2 규칙이 틀린다 — 띄우는 쪽(`run.py`)이 앱 포트를 알려 준다
        # (CompCore 가 더함).
        port = int(os.environ.get("PLATFORM_APP_PORT") or port - 2)""",
    ),
):
    assert text.count(old) == 1, old[:60]
    text = text.replace(old, new)

# SP 가 `6e5a773` 뒤에 고친 것 가운데 CompCore 백엔드가 그대로 받는 것 — 그 고침의 글을 옮긴다.
for old, new in (
    # 조건은 모두 AND 다 — 「같은 칸 안은 OR」 은 틀린 안내였다(SP `b1cc98d`). SP 의 고침 가운데
    # `ne` 의 자리마다의 뜻 · 제외 묶음(`edge` · `exclude`)은 CompCore 백엔드에 없어 옮기지 않는다.
    (
        """— 칸끼리 AND,
      같은 칸에 여럿이면 그 안은 OR. 연산은 칸의 종류가 정한다:""",
        """— 조건끼리는
      모두 AND(같은 칸에 둘을 걸어도 AND — `gte` + `lte` 가 범위). 한 칸의 「A 또는 B」 는
      `in` 의 `"A|B"`. 연산은 칸의 종류가 정한다:""",
    ),
    # 객체를 고칠 때 **읽은 때**(`base_updated_at`)를 함께 보낼 수 있다 — 그 사이 다른 사람이
    # 고쳤으면 서버가 덮지 않고 409(OBJECTS-0162, SP ADR 0103 §1 — CompCore 백엔드도 받는다).
    (
        """    valid_from_year: int | None = None,
    valid_to_year: int | None = None,
) -> Any:
    \"\"\"객체를 고친다 — **보낸 것만.**""",
        """    valid_from_year: int | None = None,
    valid_to_year: int | None = None,
    base_updated_at: str | None = None,
) -> Any:
    \"\"\"객체를 고친다 — **보낸 것만.**""",
    ),
    (
        """    적는다 — 그 뒤로 찾기·참조·파일이 그 이름으로도 같은 객체를 찾는다. 같은 타입의 다른
    객체가 쓰는 별칭이면 거절된다.\"\"\"
    body: dict[str, Any] = {""",
        """    적는다 — 그 뒤로 찾기·참조·파일이 그 이름으로도 같은 객체를 찾는다. 같은 타입의 다른
    객체가 쓰는 별칭이면 거절된다.

    `base_updated_at` 에는 **읽을 때 받은 `updated_at` 을 글자 그대로** 넣는다(`object_get`
    의 값 — 시각으로 바꿔 다시 쓰면 자릿수가 잘려 늘 거절된다). 그 사이 다른 사람이 고쳤으면
    아무것도 안 바꾸고 409(OBJECTS-0162)다 — 다시 읽고 무엇이 바뀌었는지 본 뒤 고친다. 안
    주면 지금 값 위에 보낸 칸만 병합한다(다른 칸을 함께 고친 것은 둘 다 남는다).\"\"\"
    body: dict[str, Any] = {""",
    ),
    (
        """        if value is not None
    }
    got = await _patch(ctx, f"/api/objects/{type_slug}/{object_id}", body) if body else None""",
        """        if value is not None
    }
    if body and base_updated_at:
        # 바꿀 것이 있을 때만 싣는다 — 이것만으로는 고칠 것이 없다.
        body["base_updated_at"] = base_updated_at
    got = await _patch(ctx, f"/api/objects/{type_slug}/{object_id}", body) if body else None""",
    ),
    # 연도를 **비우는 길**(`clear`, SP ADR 0123 G12)과, 고치기가 거절되면 별칭을 보내지 않고 그
    # 거절을 돌려주는 것(SP ADR 0123 B6) — CompCore 백엔드도 null 로 연도를 비운다.
    (
        """    base_updated_at: str | None = None,
) -> Any:
    \"\"\"객체를 고친다 — **보낸 것만.**""",
        """    base_updated_at: str | None = None,
    clear: list[str] | None = None,
) -> Any:
    \"\"\"객체를 고친다 — **보낸 것만.**""",
    ),
    (
        """    `valid_from_year` · `valid_to_year` 는 유효 연도.
""",
        """    `valid_from_year` · `valid_to_year` 는 유효 연도(끝 연도는 그해까지 유효 — 시작이 끝보다
    늦으면 거절된다). 연도 인자의 `null` 은 「안 보냄」 이라, **연도를 비우려면 `clear` 에 그
    이름을 적는다** — `clear=["valid_to_year"]` 면 끝이 열린다(단종을 취소해 「지금도 유효」),
    `"valid_from_year"` 면 「처음부터」. 같은 연도를 값으로 주면서 비울 수는 없다.
""",
    ),
    (
        """    객체가 쓰는 별칭이면 거절된다.

    `base_updated_at` 에는""",
        """    객체가 쓰는 별칭이면 거절된다. 다른 칸과 함께 주면 **다른 칸을 저장한 뒤에** 따로
    저장한다 — 다른 칸이 거절되면 별칭도 보내지 않고 그 거절을 돌려준다(아무것도 안 바뀐다).
    다른 칸은 저장됐는데 별칭만 거절되면 답은 그 거절(`error`)에 **`saved`**(이미 저장된
    객체)를 함께 싣는다 — 사람에게 「다른 칸은 저장됐고 별칭만 거절됐다」 고 전하고, 별칭은
    까닭을 고쳐 `aliases` 만 다시 보낸다.

    `base_updated_at` 에는""",
    ),
    (
        """    if body and base_updated_at:
        # 바꿀 것이 있을 때만 싣는다 — 이것만으로는 고칠 것이 없다.
        body["base_updated_at"] = base_updated_at
    got = await _patch(ctx, f"/api/objects/{type_slug}/{object_id}", body) if body else None
    if aliases is not None:
        async with _client(60) as client:
            got = _unwrap(
                await client.put(
                    f"/api/objects/{type_slug}/{object_id}/aliases",
                    json={"aliases": aliases},
                    headers=_forward_headers(ctx),
                )
            )
    return got if got is not None else {"ok": True, "message": "바꿀 것이 없었습니다"}""",
        """    # 「안 보냄」 과 「비움」 을 가른다 — 비울 연도는 이름으로 받아 null 로 싣는다(서버가 그쪽
    # 끝을 연다). 연도 인자의 None 은 「안 보냄」 이라, 이것이 없던 때는 AI 가 연도를 비울 길이
    # 없었다.
    clearable = ("valid_from_year", "valid_to_year")
    for name in clear or []:
        if name not in clearable:
            return {"error": f"clear 에는 {' · '.join(clearable)} 만 적는다: {name!r}"}
        if body.get(name) is not None:
            return {"error": f"{name} 을(를) 값으로 주면서 비울 수 없다 — 하나만 적는다."}
        body[name] = None
    if body and base_updated_at:
        # 바꿀 것이 있을 때만 싣는다 — 이것만으로는 고칠 것이 없다.
        body["base_updated_at"] = base_updated_at
    path = f"/api/objects/{type_slug}/{object_id}"
    patched = await _patch(ctx, path, body) if body else None
    if patched is None and aliases is None:
        return {"ok": True, "message": "바꿀 것이 없었습니다"}
    if aliases is None or (isinstance(patched, dict) and "error" in patched):
        # 고치기가 거절됐으면(OBJECTS-0162 · 422) 별칭도 보내지 않는다 — 보내면 별칭만
        # 저장되고, 그 답(옛 값이 든 객체)이 거절을 덮어 AI 는 「고쳤다」 고 말했다.
        return patched
    got = await _put(ctx, f"{path}/aliases", {"aliases": aliases})
    if isinstance(patched, dict) and isinstance(got, dict) and "error" in got:
        # 앞의 고치기는 이미 저장됐다 — 별칭의 거절만 돌려주면 저장된 변경이 가려진다.
        got = {
            **got,
            "saved": patched,
            "note": (
                "별칭 말고 보낸 칸은 저장됐다(`saved`) — 별칭만 거절돼 그대로다. 사람에게 "
                "둘을 함께 전하고, 별칭은 까닭을 고쳐 `aliases` 만 다시 보낸다(저장된 칸을 "
                "다시 보내지 않는다)."
            ),
        }
    return got""",
    ),
    # 지표를 주면 **서버가 그 지표의 발생만** 센다(`metric=`, SP ADR 0102 §7). 전에는 내 모든 경보의
    # 최근 `limit` 개를 받아 여기서 걸러, 다른 지표가 자주 울리면 이 지표의 발생이 0건이 됐다.
    (
        """    events = await _get(
        ctx,
        "/api/metrics/alerts/events",
        params=[("limit", str(max(1, min(limit, 200))))],
    )
    if not isinstance(events, list):
        return events
    if slug is None:
        return {"events": events}
    alerts = await _get(ctx, f"/api/metrics/{slug}/alerts")
    if not isinstance(alerts, list):
        return alerts
    return {
        "alerts": alerts,
        "events": [one for one in events if one.get("metric") == slug],
    }""",
        """    # 지표를 주면 **서버가 그 지표의 발생만** 센다(`metric=`). 전에는 내 모든 경보의 최근
    # `limit` 개를 받아 여기서 걸렀다 — 다른 지표가 자주 울리면 이 지표의 발생은 그 뒤로 밀려
    # 0건이 됐다(「안 울렸다」 로 읽힌다, SP ADR 0102 §7 — CompCore 가 옮김).
    asked: list[tuple[str, Any]] = [("limit", str(max(1, min(limit, 200))))]
    if slug is not None:
        asked.append(("metric", slug))
    events = await _get(ctx, "/api/metrics/alerts/events", params=asked)
    if not isinstance(events, list):
        return events
    if slug is None:
        return {"events": events}
    alerts = await _get(ctx, f"/api/metrics/{slug}/alerts")
    if not isinstance(alerts, list):
        return alerts
    return {"alerts": alerts, "events": events}""",
    ),
    # 정의 가져오기 · 스냅샷 복원은 **미리 본 그 계획만** 적용한다 — 계획의 `fingerprint` 를
    # `expected_fingerprint` 로 돌려보내면 그 사이 계획이 바뀌었을 때 409(ONTOLOGY-0095, SP ADR
    # 0103 §3 — CompCore 백엔드도 받는다).
    (
        """    schema: dict[str, Any],
    apply: bool = False,
) -> Any:
    \"\"\"정의를 통째로 **한 트랜잭션으로** 적용한다.""",
        """    schema: dict[str, Any],
    apply: bool = False,
    expected_fingerprint: str | None = None,
) -> Any:
    \"\"\"정의를 통째로 **한 트랜잭션으로** 적용한다.""",
    ),
    (
        """    함께 말한다(대체 값은 사람이 화면의 「종류 변경」 에서 정한다).
    자세한 것은 `get_guide("schema")`.\"\"\"
    return await _post(
        ctx,
        "/api/ontology/import",
        schema,
        params={"dry_run": "false" if apply else "true"},
    )""",
        """    함께 말한다(대체 값은 사람이 화면의 「종류 변경」 에서 정한다).
    자세한 것은 `get_guide("schema")`.

    적용(`apply=True`)할 때는 **사람에게 보인 계획의 `fingerprint` 를 `expected_fingerprint`
    로** 넘긴다. 그 사이 다른 가져오기 · 화면 수정이 계획을 바꿨으면 아무것도 안 바꾸고
    409(ONTOLOGY-0095)다 — 다시 미리 보고 새 계획을 사람에게 보인 뒤 적용한다.\"\"\"
    params = {"dry_run": "false" if apply else "true"}
    if apply and expected_fingerprint:
        params["expected_fingerprint"] = expected_fingerprint
    return await _post(ctx, "/api/ontology/import", schema, params=params)""",
    ),
    (
        """async def ontology_restore(
    ctx: Context, snapshot_id: str | None = None, apply: bool = False
) -> Any:""",
        """async def ontology_restore(
    ctx: Context,
    snapshot_id: str | None = None,
    apply: bool = False,
    expected_fingerprint: str | None = None,
) -> Any:""",
    ),
    (
        """    직전도 스냅샷으로 남는다. 객체는 스냅샷에 없다.\"\"\"""",
        """    직전도 스냅샷으로 남는다. 객체는 스냅샷에 없다. 적용할 때는 미리 본 계획의
    `fingerprint` 를 `expected_fingerprint` 로 넘긴다(다르면 409 ONTOLOGY-0095).\"\"\"""",
    ),
    (
        """        None,
        params={"dry_run": "false" if apply else "true"},
    )""",
        """        None,
        params={"dry_run": "false" if apply else "true"}
        | (
            {"expected_fingerprint": expected_fingerprint}
            if apply and expected_fingerprint
            else {}
        ),
    )""",
    ),
    # 원천 칸 변화(SP ADR 0061 `8207d65`, CompCore `datasources/drift.py`)도 실행 기록에 온다.
    (
        """    끝점을 못 찾아 **다음 동기화로 미룬 관계**는 `relations_waiting`. 시스템 관리자만.\"\"\"""",
        """    끝점을 못 찾아 **다음 동기화로 미룬 관계**는 `relations_waiting`. **원천 칸 변화**(대응에
    쓴 칸이 받은 행에 없음 · 원천에 새 칸)도 `errors` 에 한 줄씩 온다 — 거울 소스는 그때 적용을
    멈춘다. 시스템 관리자만.\"\"\"""",
    ),
    # 묶음 되돌리기가 남겨 두는 줄과 되돌릴 수 없는 판(SP ADR 0123 E1 · E2 · E3 · E6 — CompCore
    # 백엔드도 그대로 한다).
    (
        """    없다 — 이미 되돌렸거나 보관 기간(30일)이 지나 기록을 지웠다.\"\"\"""",
        """    없다 — 이미 되돌렸거나, 보관 기간(30일)이 지나 기록을 지웠거나, 병합만 한 판이다.\"\"\"""",
    ),
    (
        """    되돌리지 않는 줄은 `unchanged` 로 이유가 적혀 온다: 그 사이 남이 고친 줄, 밖에서
    가리키는 것이 생긴 객체, 합치기(참조를 옮긴 것이라 손으로 되돌린다). 그 목록도 함께
    사람에게 보여 준다 — 「되돌렸다」 만 말하면 남은 것을 아무도 모른다.\"\"\"""",
        """    되돌리지 않는 줄은 `unchanged` 로 이유가 적혀 온다: 그 사이 남이 고친 객체 · 관계, 밖에서
    가리키는 것이 생긴 객체, 다른 객체가 병합된 객체, 되살리면 식별자 · 유일 값이 다른 객체와
    겹치거나 사라진 객체를 가리키게 되는 줄, 합치기(참조를 옮긴 것이라 손으로 되돌린다). 그
    목록도 함께 사람에게 보여 준다 — 「되돌렸다」 만 말하면 남은 것을 아무도 모른다.\"\"\"""",
    ),
    # 코호트 행렬이 펴는 칸에도 상한이 있다(SP ADR 0123 C1, CompCore `metrics/query.py`).
    (
        """      짝지어졌을 때 — 판매 대수).
""",
        """      짝지어졌을 때 — 판매 대수). 칸(코호트 x 경과)이 상한을 넘으면 **최근 코호트 · 앞쪽
      경과만** 싣고 `truncated` 와 `trimmed`(`cohorts_total` x `ages_total` — 자르기 전의
      칸, `dropped_count` — 싣지 않은 칸의 기록 수)를 준다. 앞선 코호트는 `cohort_to`(실은
      첫 코호트) · `cohort_from` 으로 좁혀 다시 묻고, 빈 칸 없이 셀만 보려면
      `shape="table", by=["cohort", "age"]`.
""",
    ),
    (
        """      비었거나 못 읽어 기간이 없는 기록 수, `truncated` 는 상한에서 잘렸다는 뜻 — 좁혀서 다시.
""",
        """      비었거나 못 읽어 기간이 없는 기록 수, `truncated` 는 상한에서 잘렸다는 뜻 — 좁혀서 다시.
      코호트에 `trimmed` 가 있으면 「최근 코호트 N개 · 경과 M칸만」 이라고 밝히고,
      `dropped_count` 가 몇 건뿐이면 판매일 같은 코호트 날짜를 잘못 넣은 기록일 수 있다고
      함께 말한다.
""",
    ),
    # 객체 이력은 쪽으로 읽는다(SP ADR 0123 L3, CompCore `GET .../history/page`).
    (
        """async def object_history(ctx: Context, type_slug: str, object_id: str) -> Any:
    \"\"\"객체의 **변경 이력** — 최근 것이 앞. 언제·누가·어느 칸을 전→후, 관계를 맺고 끊은 것.
""",
        """async def object_history(
    ctx: Context,
    type_slug: str,
    object_id: str,
    limit: int = 50,
    before: str | None = None,
    kind: str = "all",
) -> Any:
    \"\"\"객체의 **변경 이력** — 최근 것이 앞. 언제·누가·어느 칸을 전→후, 관계를 맺고 끊은 것.

    **쪽으로 온다**: `{items, total, counts, limit, next_before}`. `items` 는 최근 것부터
    `limit`(기본 50, 200 까지)건이고, `next_before` 가 있으면 더 오래된 기록이 있다 —
    `before=<next_before>` 로 다시 부른다. 끝까지 안 읽었으면 「처음부터 그 값이었다」 고
    답하지 않는다. `counts` 는 값 기록(`object`) · 관계 기록(`relation`) 수다 — 많이 이어진
    객체(공통 부품 · 공급사)는 관계 기록이 수만 건이라, 「작년엔 무슨 값이었나」 는
    `kind="object"`(값 기록만)로, 「언제 무엇과 이어졌나」 는 `kind="relation"` 으로 넘긴다.
""",
    ),
    (
        """    return await _get(ctx, f"/api/objects/{type_slug}/{object_id}/history")""",
        """    params: list[tuple[str, Any]] = [("limit", limit)]
    if before:
        params.append(("before", before))
    if kind and kind != "all":
        params.append(("kind", kind))
    return await _get(
        ctx, f"/api/objects/{type_slug}/{object_id}/history/page", params=params
    )""",
    ),
    # 고를 값 이름 변경 · 코드표 승격도 값이 많으면 계획 작업이 된다(SP ADR 0123 G3 — CompCore 는
    # ONTOLOGY-0096). 적용은 `task_apply`.
    (
        """        "ontology_retype",
        "filestore_gc",""",
        """        "ontology_retype",
        "ontology_codebook",
        "filestore_gc",""",
    ),
    (
        """    `apply=False`(기본)면 몇 개가 함께 바뀌는지(`objects_with_value`)만 말한다.\"\"\"
    base = _property_owner(owner)
    if base is None:
        return {"error": f"owner 는 type · interface 중 하나입니다: {owner}"}
    return await _post(
        ctx,
        f"/api/ontology/{base}/{slug}/properties/{key}/rename-option",
        {"from": from_value, "to": to_value, "apply": apply},
    )""",
        """    `apply=False`(기본)면 몇 개가 함께 바뀌는지(`objects_with_value`)만 말한다.

    값이 있는 객체가 2만 건을 넘으면(또는 객체가 100만 건을 넘는 타입이면) **작업이 된다**
    (`apply` 와 상관없이 계획 작업) — 돌아온 `result` 가 계획이다. 사용자에게 보여 주고 판단을
    받은 뒤 `task_apply(job_id)` 로 적용한다.\"\"\"
    base = _property_owner(owner)
    if base is None:
        return {"error": f"owner 는 type · interface 중 하나입니다: {owner}"}
    path = f"/api/ontology/{base}/{slug}/properties/{key}/rename-option"
    body = {"from": from_value, "to": to_value, "apply": apply}
    return await _codebook_or_job(ctx, path, body)


async def _codebook_or_job(ctx: Context, path: str, body: dict[str, Any]) -> Any:
    \"\"\"고를 값 이름 변경 · 승격 — 값이 많아 요청 안에서 안 끝나면(ONTOLOGY-0096) 같은 내용의
    계획 작업을 세워 끝까지 기다린다. 작업은 늘 계획부터다(적용은 `task_apply`).\"\"\"
    got = await _post(ctx, path, body)
    if isinstance(got, dict) and "ONTOLOGY-0096" in str(got.get("error", "")):
        job = await _post(ctx, f"{path}/job", {**body, "apply": False})
        return await _wait_job(ctx, job, JOB_WAIT_MAX)
    return got""",
    ),
    (
        """    사람의 판단을 받은 뒤에만 `apply=True`.\"\"\"
    return await _post(
        ctx,
        f"/api/ontology/types/{slug}/properties/{key}/promote",""",
        """    사람의 판단을 받은 뒤에만 `apply=True`. 옮길 값이 2만 건을 넘으면 `ontology_rename_option`
    처럼 **계획 작업이 된다** — 적용은 `task_apply(job_id)`.\"\"\"
    return await _codebook_or_job(
        ctx,
        f"/api/ontology/types/{slug}/properties/{key}/promote",""",
    ),
):
    assert text.count(old) == 1, old[:60]
    text = text.replace(old, new)

# 두 울타리(`guards.py`) — SP 는 `6e5a773` 뒤에 더했다(경로 지키기 SP ADR 0102 §5 `bb5bc71`,
# 위험 도구는 시스템 관리자만 SP ADR 0030 `b5e7c9b`). 모든 요청이 지나는 클라이언트를 바꾸고,
# 주소에 넣는 식은 모두 마디 하나로 인용한다. 관리자 확인은 붙는 자리(`server._GuardedMCP`)가 한다.
old = """def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=API_BASE, timeout=timeout, transport=_TRANSPORT)"""
new = """def _client(timeout: float) -> httpx.AsyncClient:
    \"\"\"모든 요청이 지나는 클라이언트 — 보내기 전에 경로를 본다(`guards.GuardedClient`,
    CompCore 가 더함).\"\"\"
    return GuardedClient(base_url=API_BASE, timeout=timeout, transport=_TRANSPORT)"""
assert text.count(old) == 1, "_client"
text = text.replace(old, new)


def _quoted(found: re.Match[str]) -> str:
    def one(expr: re.Match[str]) -> str:
        inner = expr.group(1)
        return (
            expr.group(0) if inner.startswith(("_seg(", "quote(")) else "{_seg(" + inner + ")}"
        )

    return 'f"' + re.sub(r"\{([^{}]*)\}", one, found.group(1)) + '"'


text = re.sub(r'\bf"(/api/[^"\n]*)"', _quoted, text)
assert not re.search(r"f'/api/", text), "작은따옴표 주소 — _quoted 를 넓힌다"

HEADER = '''"""CompCore MCP 의 **기준정보(온톨로지) 도구** — StandardPlatform `6e5a773` 의
`mcp_server/server.py` 에서 옮겼다(ADR 0008). 도구 이름 · 설명 · 규칙은 SP 와 같고, 다른 것은
아래뿐이다:

- **이름이 겹치는 것** — CompCore 에 이미 있는 이름 · 뜻과 겹쳐 바꿨다: `search` →
  `object_search`(작업 · 부품 찾기 `search` 가 따로 있다), `job_*` → `task_*`(데이터 작업 —
  형상 작업 `get_job` · `cancel_job` 과 다르다, 경로도 `/api/tasks`), `get_guide` →
  `ontology_guide`(안내서는 `guide/ONTOLOGY.md`).
- **들이지 않은 것** — 설치의 자기소개(`platform_profile` · `platform_profile_update` ·
  접속마다 붙는 소개 — CompCore 에 `/api/server/profile` 이 없다), 확장 모듈
  (`extensions_schema` · `extension_call` — CompCore 는 그 기제를 넣지 않는다, AGENTS.md).
- **등록** — SP 는 모듈의 `mcp` 에 곧장 붙인다. 여기서는 모았다가 `register(mcp)` 가 CompCore
  의 서버에 붙인다(`server.py` 의 끝, `mcp.run()` 앞).
- **401** — 백엔드가 토큰을 거절하면 결과가 아니라 예외로 올린다
  (`backend_errors.rejected`) — HWAX 게이트웨이의 다시 받기 신호다. SP 는 `6e5a773` 뒤에 같은
  것을 고쳤다(SP ADR 0028 결정 12).
- **두 울타리**(`guards.py`) — 주소에 넣는 인자는 마디 하나로 인용하고(`_seg`), 모든 요청이
  지나는 클라이언트가 보내기 전에 경로를 본다(`GuardedClient`). 위험 도구는 MCP 로는 시스템
  관리자만 — 붙는 자리(`server._GuardedMCP`)가 감싼다. SP 는 `6e5a773` 뒤에 같은 것을 더했다
  (SP ADR 0102 §5 · ADR 0030).
- **SP 의 그 뒤 고침 셋** — `metric_alerts` 는 서버가 지표로 거른다(`metric=`, SP ADR 0102
  §7), `objects_list` 의 조건은 모두 AND 라고 바로 적는다(SP `b1cc98d` — `ne` 의 자리마다의
  뜻 · 제외 묶음은 CompCore 백엔드에 없어 옮기지 않았다), `object_update` 는 읽은 때
  (`base_updated_at`)를 받는다(SP ADR 0103 §1).

이 파일은 `port_from_sp.py` 가 SP 의 파일에서 다시 만든다 — 손으로 고치지 말고 그 스크립트를
고친다. CompCore 에만 있는 것(부품 · 지그의 「기준정보」 칸)은 `ontology_links.py`
에 따로 둔다.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import re
import shlex
import time
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from backend_errors import BackendUnauthorized as BackendUnauthorized  # 시험이 여기서 본다
from backend_errors import rejected
from guards import GuardedClient
from guards import seg as _seg
from mcp.server.fastmcp import Context, FastMCP

API_BASE = os.environ.get("PLATFORM_API_BASE", "http://127.0.0.1:8060").rstrip("/")

#: 시험이 갈아 끼우는 자리 — 진짜 앱(ASGI)이나 가짜 응답을 여기로 붙인다. 운영에서는 None.
_TRANSPORT: httpx.AsyncBaseTransport | None = None

#: `@tool()` 이 모은 도구 — `register(mcp)` 가 서버에 붙인다.
_TOOLS: list[Any] = []

#: 서버 안내문에 덧붙는 몫(SP 의 `BASE_INSTRUCTIONS` 를 줄인 것) — `server.py` 가 붙인다.
INSTRUCTIONS = (
    "**기준정보(온톨로지)** — SP 에서 받은 기준정보와 이 플랫폼의 부품 · 지그를 잇는 정의 · "
    "객체 · 관계를 읽고 쓴다. **`ontology_guide` 와 `ontology_schema` 를 먼저 부른다.** "
    "지켜야 할 셋: (1) 이름은 `object_resolve` 로 해소하고 쓴다 — `candidates` 가 오면 "
    "고르지 말고 사람에게 묻는다. (2) 0건은 「없다」 가 아니다 — 응답의 `diagnosis` 를 "
    "읽는다. (3) 바꾸거나 지울 때는 미리 보기(apply=false) 먼저 — 계획을 사람에게 보이고 "
    "판단을 받은 뒤 적용한다(`task_apply`). 부품 · 지그에 기준정보를 잇는 것은 "
    "`ontology_links` → `ontology_link`."
)


def register(mcp: FastMCP) -> None:
    """모은 도구를 서버에 붙인다 — **`mcp.run()` 보다 앞에서** 불러야 한다(그 뒤는 안
    붙는다). 붙는 자리(`server._GuardedMCP.add_tool`)가 두 울타리를 두른다."""
    for fn in _TOOLS:
        mcp.tool()(fn)


'''

OUT.write_text(HEADER + text.rstrip() + "\n", encoding="utf-8")
print("tools:", len(re.findall(r"^@tool\(\)", text, re.M)))

# --- 안내서 ---------------------------------------------------------------------
guide = GUIDE
head_end = guide.index("GUIDE_VERSION:")
guide = """<!-- CompCore MCP 의 기준정보(온톨로지) 안내서 — `ontology_guide(topic)` 이 읽는다.

StandardPlatform `6e5a773` 의 `mcp_server/guide/GUIDE.md` 에서 `port_from_sp.py` 가 옮긴다 —
손으로 고치지 말고 그 스크립트를 고친다. 다른 것: 도구 이름(`object_search` · `task_*` ·
`ontology_guide`), 확장 · 자기소개 장을 뺐다, 「여러 플랫폼」 은 「SP 와 함께」 로, 정제 도구
키트(SP 의 것)는 쓰지 않는다.

주제 구분자: `<!--@ 주제이름 -->`. 순서는 상관없다. -->
""" + guide[head_end:]


def drop_section(text: str, name: str) -> str:
    start = text.index(f"<!--@ {name} -->")
    nxt = text.find("<!--@ ", start + 5)
    return text[:start] + (text[nxt:] if nxt != -1 else "")


def replace_section(text: str, name: str, body: str) -> str:
    start = text.index(f"<!--@ {name} -->")
    nxt = text.find("<!--@ ", start + 5)
    return (
        text[:start]
        + f"<!--@ {name} -->\n"
        + body.strip()
        + "\n\n"
        + (text[nxt:] if nxt != -1 else "")
    )


guide = drop_section(guide, "extensions")
guide = replace_section(
    guide,
    "platforms",
    """## SP 와 함께 붙어 있을 때 — 어디에 물을까

CompCore 의 기준정보는 **SP 에서 받은 사본**이다(데이터 소스 `sp_core` — 관리 › 데이터 소스).
SP 의 MCP 와 이 MCP 가 함께 붙어 있으면 **도구 이름이 같다**(`ontology_schema` · `objects_list`
…) — 클라이언트는 서버 이름으로 가르지만, 어디에 물을지는 네가 고른다.

- **정본은 SP 다.** 받은 타입(SP 의 기본 모델 · 부품 · 판매 모델 …)의 값을 고칠 일이면 SP 에서
  고친다 — 여기서 고친 값은 다음 동기화가 덮는다. 받는 시점만큼 늦으니 최신이 필요하면 SP 에 묻는다.
- **CompCore 에만 있는 것**은 여기에: 부품 · 지그(원 표 `cc_part` · `cc_jig`)와 그것을 기준정보에
  잇는 선(`ontology_links` · `ontology_link`). 「이 모델에 들어가는 설계 부품」 은 여기 묻는다.
- **0건은 「이 플랫폼에는 없다」** 다 — SP 에 있을 수 있다. 어디서 찾았는지 답에 함께 말한다.
- **쓰기는 어느 플랫폼인지 사람에게 말한다** — 미리 보기에 플랫폼 이름을 함께 보인다.
""",
)
guide = "\n".join(
    line
    for line in guide.split("\n")
    if "platform_profile" not in line and "extensions_schema" not in line
)
bulk_start = guide.index("**한꺼번에 많이(백필)**")
bulk_end = guide.index("### 넣은 판을 되돌린다")
guide = (
    guide[:bulk_start]
    + """**한꺼번에 많이(백필)** — `bundle_import` 에 백필 칸 넷: `preview: "plan"` · `events: "summary"` ·
`audit: "summary"` · `missing_refs: "blank"`. **행이 호출에 실리므로** 모델이 한 번에 쓸 수 있는 만큼
(수백 ~ 천 줄)이 한계다. 칸 넷은 **사용자가 백필이라고 정했을 때만** 쓴다 — 넷 다 「전부 아니면 무 ·
줄마다 기록」 을 느슨하게 한다.

수만 줄의 원천은 **여기서 넣지 않는다** — SP 에서 정제 · 적재하고(SP 의 정제 도구 키트), CompCore 는
데이터 소스(`sp_core`)로 받는다. CompCore 에는 그 키트가 없다.

"""
    + guide[bulk_end:]
)
guide = guide.replace(
    "원천을 곧바로 넣지 않는다 — `pipeline/AGENTS.md`", "원천을 곧바로 넣지 않는다"
)
guide = guide.replace(
    "<!--@ modeling -->\n",
    "<!--@ modeling -->\n> 이 장은 SP 의 모델링 규약 그대로다 — `pipeline/…` 경로는 SP 저장소의 것이다. "
    "CompCore 에서 새로 정할 것은 주로 **부품 · 지그에 잇는 관계와 그 분류**다(`ontology_links`).\n\n",
)
whoami_row = next(line for line in guide.split("\n") if line.startswith("| 내가 누구고"))
guide = guide.replace(
    whoami_row,
    whoami_row
    + "\n| **부품 · 지그에 기준정보 잇기** | `ontology_links(kind, id)` → 사람 확인 → "
    "`ontology_link(kind, id, relation, object_id)` | 줄은 관계 종류마다 선다(「적용 모델」 · "
    "「서비스 부품」). 추천은 이름의 낱말뿐 — **사람에게 보이고 잇는다.** 그 부품을 고칠 수 있는 "
    "사람만 |",
)
for old, new in (
    ("job_status", "task_status"),
    ("job_apply", "task_apply"),
    ("jobs_list", "tasks_list"),
    ("job_cancel", "task_cancel"),
    ("get_guide", "ontology_guide"),
):
    guide = re.sub(rf"\b{old}\b", new, guide)
# 조건은 모두 AND — 「같은 칸 안은 OR」 은 틀린 안내였다(SP `b1cc98d`, 도구 설명과 같은 고침). 판을
# 올린다 — `ontology_guide` 가 판을 싣고, 읽은 AI 는 판으로 새것인지 안다.
for old, new in (
    (
        "- `conditions` 는 화면의 조건 줄과 같다 — **칸끼리 AND, 같은 칸 안은 OR**:",
        "- `conditions` 는 화면의 조건 줄과 같다 — **조건끼리는 모두 AND**(같은 칸에 둘을 걸어도 AND —\n"
        "  `gte 10` + `lte 20` 이 범위다). 한 칸의 「A 또는 B」 는 `in` 의 값 `A|B` 로 쓴다:",
    ),
    # 객체 이력은 쪽으로 온다(SP ADR 0123 L3, 도구 설명과 같은 고침).
    (
        "| 언제 누가 무엇을 바꿨나 — 이 객체 | `object_history` | 되돌리기는 `object_restore(entry_id)` — **시점은 사람이 정한다** |",
        '| 언제 누가 무엇을 바꿨나 — 이 객체 | `object_history` | **쪽으로 온다** — `next_before` 로 이어 읽고, 관계 기록이 많으면 `kind="object"`. 되돌리기는 `object_restore(entry_id)` — **시점은 사람이 정한다** |',
    ),
    (
        "`object_history(type_slug, object_id)` — 언제·누가·어느 칸을 전→후. 값 기록의\n"
        "`snapshot` 이 그 시점의 값 전체다. 되돌리기는 `object_restore(entry_id)` — 그 `snapshot` 을\n"
        "사람에게 보이고 그가 고른 시점으로만.\n",
        "`object_history(type_slug, object_id, limit=, before=, kind=)` — 언제·누가·어느 칸을 전→후.\n"
        "**쪽으로 온다** — 최근 것부터 `limit`(200 까지)건, `next_before` 가 있으면 `before=` 로 이어\n"
        "읽는다. 끝까지 안 읽었으면 「처음부터 그 값이었다」 고 답하지 않는다. 관계 기록이 수만 건인\n"
        '객체는 `counts` 를 먼저 보고 `kind="object"`(값 기록만) · `kind="relation"`(관계 기록만)으로\n'
        "넘긴다. 값 기록의 `snapshot` 이 그 시점의 값 전체다. 되돌리기는 `object_restore(entry_id)` —\n"
        "그 `snapshot` 을 사람에게 보이고 그가 고른 시점으로만.\n",
    ),
    ("GUIDE_VERSION: 2026-10-10b", "GUIDE_VERSION: 2026-12-25a"),
):
    assert guide.count(old) == 1, old[:60]
    guide = guide.replace(old, new)
guide = re.sub(r"`search\(", "`object_search(", guide)
guide = guide.replace("`search`", "`object_search`")
OUT_GUIDE.write_text(guide.rstrip() + "\n", encoding="utf-8")
print("guide topics:", re.findall(r"<!--@ (\w+) -->", guide))

# --- 시험 -----------------------------------------------------------------------
#: 들이지 않은 시험 — 들이지 않은 도구(자기소개 · 확장)와 SP 의 기동 순서(CompCore 는
#: `test_ontology.py` 가 본다).
DROP_TESTS = {
    "test_확장_호출은_그_확장_뿌리로만_간다",
    "test_본문은_본문_있는_메서드에만_실린다",  # extension_call 의 본문 규칙
    "test_파일을_주는_자리는_바이트를_안_흘린다",  # extension_call 의 파일 응답
    "test_기동_블록_뒤에_도구가_없다",
    "test_안내문_첫머리는_사람의_소개_지금_담긴_것_낡음을_함께_싣는다",
    "test_접속하는_사람의_토큰으로_지금_담긴_것을_세어_안내문에_싣는다",
    "test_토큰마다_짧게_붙들고_백엔드가_안_닿으면_붙들던_것으로",
    "test_whoami_와_안내서는_지금의_플랫폼을_싣는다",
    "test_자기소개_고치기는_미리_보기가_먼저고_안_보낸_칸은_그대로다",
}
DROP_TOOLS = {
    "platform_profile",
    "platform_profile_update",
    "extensions_schema",
    "extension_call",
}
TOOL_RENAMES = {
    "get_guide": "ontology_guide",
    "search": "object_search",
    "job_status": "task_status",
    "job_apply": "task_apply",
    "jobs_list": "tasks_list",
    "job_cancel": "task_cancel",
}

tlines = TESTS.split("\n")
tchunks: list[list[str]] = []
for line in tlines:
    if START.match(line):
        lead = [one for one in (tchunks[-1] if tchunks else []) if one.strip()]
        only_lead = bool(lead) and all(one.startswith(("@", "#: ")) for one in lead)
        if tchunks and only_lead:
            tchunks[-1].append(line)
            continue
        tchunks.append([line])
    else:
        if not tchunks:
            tchunks.append([])
        tchunks[-1].append(line)
kept: list[str] = []
for chunk in tchunks:
    name = name_of(chunk)
    if name in DROP_TESTS:
        continue
    kept.extend(chunk)
tests = "\n".join(kept)

# 도구 이름 목록 — 들이지 않은 것을 빼고 바꾼 이름으로.
start = tests.index("TOOLS = {")
end = tests.index("}", start)
names = re.findall(r'"([a-z_]+)"', tests[start:end])
names = [TOOL_RENAMES.get(one, one) for one in names if one not in DROP_TOOLS]
listing = "TOOLS = {\n" + "".join(f'    "{one}",\n' for one in names) + "}"
tests = tests[:start] + listing + tests[end + 1 :]

tests = tests.replace(
    "import server\n",
    "import ontology as server  # SP 의 `server` 자리 — 옮긴 도구는 여기 있다\n"
    "import server as cc_server  # CompCore 의 서버 — 거기 붙었는지 본다\n"
    "from mcp.server.fastmcp import FastMCP\n",
    1,
)
tests = tests.replace(
    """    listed = asyncio.run(server.mcp.list_tools())
    assert {one.name for one in listed} == TOOLS""",
    """    listed = asyncio.run(cc_server.mcp.list_tools())
    assert TOOLS <= {one.name for one in listed}""",
)
tests = tests.replace(
    """    listed = asyncio.run(traced.mcp.list_tools())""",
    """    fresh = FastMCP("traced")
    traced.register(fresh)
    listed = asyncio.run(fresh.list_tools())""",
)
tests = tests.replace('"/api/jobs', '"/api/tasks').replace('f"/api/jobs', 'f"/api/tasks')
tests = tests.replace('"/api/search"', '"/api/object-search"')
# 401 은 예외 — 위의 `_unwrap` 패치와 짝. SP 지금 판의 같은 시험과 같다(SP ADR 0028 결정 12).
_old_401 = """    asyncio.run(server.ontology_schema(_ctx(None)))
    assert "authorization" not in seen[0].headers"""
assert tests.count(_old_401) == 1, "토큰 시험의 401 자리가 바뀌었다"
tests = tests.replace(
    _old_401,
    """    with pytest.raises(server.BackendUnauthorized):
        asyncio.run(server.ontology_schema(_ctx(None)))
    assert "authorization" not in seen[0].headers""",
)
# 경보는 서버가 지표로 거른다(`metric=`) — 위의 `metric_alerts` 고침과 짝. SP 지금 판의 같은
# 시험이다(SP ADR 0102 §7).
_old_alerts = 'def test_경보는_내_발생을_읽고_지표를_주면_그_지표만() -> None:\n    """만들기는 화면에서 — 이 도구는 읽기만 한다. 지표를 주면 그 지표의 경보와 발생만."""\n    events = [{"metric": "m1", "title": "a"}, {"metric": "m2", "title": "b"}]\n\n    def respond(request: httpx.Request) -> httpx.Response:\n        if request.url.path == "/api/metrics/alerts/events":\n            return httpx.Response(200, json=events)\n        return httpx.Response(200, json=[{"id": "x", "name": "경보"}])\n\n    seen = _serve(respond)\n    got = asyncio.run(server.metric_alerts(_ctx("Bearer t"), limit=999))\n    assert got == {"events": events}\n    assert seen[0].url.params["limit"] == "200" and seen[0].method == "GET"\n    seen = _serve(respond)\n    one = asyncio.run(server.metric_alerts(_ctx("Bearer t"), "m1"))\n    assert one == {"alerts": [{"id": "x", "name": "경보"}], "events": [events[0]]}\n    assert [request.url.path for request in seen] == [\n        "/api/metrics/alerts/events",\n        "/api/metrics/m1/alerts",\n    ]'
_new_alerts = 'def test_경보는_내_발생을_읽고_지표를_주면_그_지표만() -> None:\n    """만들기는 화면에서 — 이 도구는 읽기만 한다. 지표를 주면 그 지표의 경보와 발생만.\n\n    **지표로 거르는 것은 서버다**(`metric=`). 전에는 내 모든 경보의 최근 `limit` 개를 받아\n    여기서 걸러, 다른 지표가 자주 울리면 이 지표의 발생이 밀려나 0건이 됐다 — 아래 가짜\n    백엔드는 서버처럼 「거른 뒤 `limit` 개」 를 준다."""\n    # 새것부터: m2 가 셋 울린 뒤에 m1 이 하나 — 거르기 전 최근 2개에는 m1 이 없다.\n    events = [\n        {"metric": "m2", "title": "b1"},\n        {"metric": "m2", "title": "b2"},\n        {"metric": "m2", "title": "b3"},\n        {"metric": "m1", "title": "a"},\n    ]\n\n    def respond(request: httpx.Request) -> httpx.Response:\n        if request.url.path == "/api/metrics/alerts/events":\n            metric = request.url.params.get("metric")\n            mine = [one for one in events if metric is None or one["metric"] == metric]\n            return httpx.Response(200, json=mine[: int(request.url.params["limit"])])\n        return httpx.Response(200, json=[{"id": "x", "name": "경보"}])\n\n    seen = _serve(respond)\n    got = asyncio.run(server.metric_alerts(_ctx("Bearer t"), limit=999))\n    assert got == {"events": events}\n    assert seen[0].url.params["limit"] == "200" and seen[0].method == "GET"\n    assert "metric" not in seen[0].url.params\n    seen = _serve(respond)\n    one = asyncio.run(server.metric_alerts(_ctx("Bearer t"), "m1", limit=2))\n    assert one == {"alerts": [{"id": "x", "name": "경보"}], "events": [events[3]]}\n    assert [request.url.path for request in seen] == [\n        "/api/metrics/alerts/events",\n        "/api/metrics/m1/alerts",\n    ]\n    assert seen[0].url.params["metric"] == "m1"'
assert tests.count(_old_alerts) == 1, "경보 시험이 바뀌었다"
tests = tests.replace(_old_alerts, _new_alerts)
if "\nimport pytest\n" not in tests:
    tests = tests.replace("import httpx\n", "import httpx\nimport pytest\n", 1)
for old, new in TOOL_RENAMES.items():
    if old == "search":
        tests = tests.replace("server.search(", "server.object_search(")
        continue
    tests = re.sub(rf"\b{old}\b", new, tests)
head_end = tests.index("from __future__ import annotations")
tests = '''"""SP 의 MCP 시험을 옮긴 것 — `port_from_sp.py` 가 SP `mcp_server/tests/test_server.py`
에서 만든다(손으로 고치지 말고 그 스크립트를 고친다). 도구는 `ontology.py` 에, 등록은
CompCore 의 `server.py` 에 있다. CompCore 에만 있는 것(부품 · 지그의 기준정보 칸 · 기동
순서)은 `test_ontology.py` 가 본다.

    cd mcp_server && ./venv/bin/python -m pytest tests
"""

# ruff: noqa: E501 — SP 의 문장을 이름만 바꿔 옮긴다(바뀐 이름이 줄을 늘린다).
''' + tests[head_end:]
OUT_TESTS.write_text(tests.rstrip() + "\n", encoding="utf-8")
print("tests:", len(re.findall(r"^def test_", tests, re.M)))
