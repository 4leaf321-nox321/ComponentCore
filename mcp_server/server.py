"""CompCore MCP 서버 — AI 가 **내 작업**에서 부품을 그리고 지그를 만들게 하는 도구.

플랫폼이 AI 를 부르지 않는다. AI(Claude Code · Claude Desktop · 다른 클라이언트)가 이 서버를
도구로 물고, 사용자의 **개인 토큰(PAT)** 으로 백엔드에 붙는다 — 검증도 권한도 백엔드가 한다.
여기에 규칙을 두면 「MCP 로는 되는데 화면에서는 안 되는」 상태가 생기고, 그때 어느 쪽이 맞는지
알 방법이 없다. **좁히는 것은 둘** — 위험 도구(`DESTRUCTIVE_TOOLS`)는 MCP 로는 시스템 관리자만,
도구 인자가 주소를 바꾸면(`..` · `?` · `#` · `/`) 요청을 보내지 않는다(`guards.py`, 붙이는 한
자리 `_GuardedMCP`).

## 도구가 몇 개뿐인 이유

도구 목록이 길수록 모델은 엉뚱한 것을 고른다. 도구는 「작업 흐름」 단위로 고정하고, **무엇을
만들 수 있는가**(피처 종류 · 칸)는 `recipe_schema` 와 `get_guide` 가 말한다 — 동적인 것은
도구가 아니라 스키마다.

## AI 의 자기 수정 루프

`recipe_check` 가 레시피를 **실제로 만들어 본다.** 실패하면 어느 피처가 왜인지가 돌아오고,
AI 는 그것을 읽고 고쳐 다시 부른다. 통과한 레시피만 `save_version` 으로 저장한다 — 저장은 늘
**내 작업의 새 버전**(출처 "ai")이고, 사람이 화면에서 보고 승격한다.

실행:
    PLATFORM_API_BASE=http://127.0.0.1:8061 ./venv/bin/python server.py
    # streamable-http, 기본 127.0.0.1:8062/mcp

Claude Code 등록(사용자별 토큰 — 화면의 「내 정보」 에서 발급):
    claude mcp add --transport http compcore http://127.0.0.1:8062/mcp \\
      --header "Authorization: Bearer compcore_pat_…"
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shlex
import time
from datetime import UTC, datetime
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlencode

import guards
import httpx
import ontology  # 기준정보(온톨로지) 도구 — SP 에서 옮긴 것(옆 파일)
import ontology_links  # noqa: F401  (부품 · 지그의 「기준정보」 칸 — 불러야 모인다)
from backend_errors import rejected
from guards import seg as _seg
from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import CallToolResult, TextContent, ToolAnnotations

API_BASE = os.environ.get("PLATFORM_API_BASE", "http://127.0.0.1:8060").rstrip("/")

# SSE 를 버퍼링하는 프록시 뒤에서는 단발 JSON 응답으로(StandardPlatform 에서 실측한 함정).
_JSON_RESPONSE = os.environ.get("MCP_JSON_RESPONSE") == "1"

#: **지우거나 되돌려 되살릴 수 없는 도구** — HWAX 게이트웨이의 범용 실행기(`invoke_tool`)가
#: 막을 목록으로 포털 요청서에 적는다(SP ADR 0028 결정 13). 게이트웨이는 이름이 `delete_` ·
#: `remove_` · `cancel_` 로 **시작**할 때만 스스로 막는다 — `objects_delete` · `doe_cancel`
#: 꼴은 여기 있어야 막힌다. 위 열여섯은 SP 의 목록에서 CompCore 에 옮겨 온 도구(이름은
#: `task_*`), 아래는 CompCore 의 것. 새 지우기 도구를 더하면 여기에도 —
#: `tests/test_server.py` 가 이름으로 견준다.
DESTRUCTIVE_TOOLS = frozenset(
    {
        "objects_delete",  # 객체 삭제(여럿)
        "object_merge",  # 둘을 하나로 — 하나가 지워진다
        "object_restore",  # 지금 값을 이력의 그 값으로 덮는다
        "attachment_remove",  # 첨부 삭제
        "relation_remove",  # 관계 삭제
        "ontology_delete",  # 정의(타입 · 속성 · 관계 종류) 삭제
        "ontology_restore",  # 정의 전체를 그때로 되돌린다
        "ontology_retype",  # 속성 종류 변경 — 모든 객체의 값을 바꾼다
        "ontology_rename_option",  # 고를 값 이름 변경 — 모든 객체의 값을 바꾼다
        "bulk_edit",  # 여러 객체의 한 칸을 한 값으로
        "bulk_edit_undo",
        "bundle_undo",  # 묶음으로 넣은 것을 걷어낸다
        "task_apply",  # 계획(수천 줄)을 반영한다
        "task_cancel",
        "filestore_gc",  # 가리키는 곳 없는 파일을 지운다
        "review_decide",  # 검토함 결정을 객체에 반영한다
        # --- CompCore
        "delete_work",  # 작업 삭제
        "cancel_job",  # 형상 작업 멈추기
        "doe_cancel",  # DOE 생성 멈추기
        "delete_test_preset",  # 시험 프리셋 삭제
        "ontology_unlink",  # 부품 · 지그에 이은 기준정보 끊기
        "tag_remove",  # 작업 · 부품 · 지그에서 태그 떼기
        "tag_merge",  # 태그 여럿을 하나로 — 나머지가 지워진다
        "voc_delete",  # VOC 글 삭제
    }
)


class _GuardedMCP(FastMCP):
    """도구를 붙이는 **한 자리** — `@mcp.tool()` 도 `ontology.register` 도 여기를 지난다.

    붙이면서 두 울타리(`guards.py`)를 두른다: 인자가 주소를 바꾸면 요청 없이 보통 오류로
    (`paths_guarded`), 위험 도구는 MCP 로는 시스템 관리자만(`admin_only`) — 설명 끝에도 그것을
    적는다. 도구마다 감싸면 새 도구를 넣은 사람이 그 한 줄을 잊는다."""

    def add_tool(self, fn: Any, *args: Any, **kwargs: Any) -> None:
        if fn.__name__ in DESTRUCTIVE_TOOLS and not kwargs.get("description"):
            kwargs["description"] = (fn.__doc__ or "").rstrip() + guards.ADMIN_ONLY_NOTE
        guarded = guards.paths_guarded(
            guards.admin_only(fn, DESTRUCTIVE_TOOLS, lambda ctx: _get(ctx, "/api/auth/me"))
        )
        super().add_tool(guarded, *args, **kwargs)


mcp = _GuardedMCP(
    os.environ.get("APP_SLUG", "compcore"),
    json_response=_JSON_RESPONSE,
    instructions=(
        "부품을 레시피(연산 트리 JSON)로 그리고 지그를 만드는 플랫폼. "
        "**`get_guide` 를 먼저 부른다** — 레시피의 규칙과 작업 순서가 거기 있다. "
        "레시피는 `recipe_check` 로 만들어 본 뒤에만 `save_version` 으로 저장한다. "
        "저장은 사용자의 내 작업에 새 버전으로 들어가고, 등록(부품 · 지그 카탈로그)은 "
        "사람이 판단할 일이니 `promote_*` 는 사용자가 시킬 때만. "
        "결과에 `url` 이 있으면 사용자에게 「화면에서 열기」 링크로 함께 보여 준다. "
        "태그는 온톨로지의 객체다 — 같은 말이 있으면 `tag_candidates` 에서 고른다. "
        "파일(STEP)은 도구 인자에 싣지 않는다 — `step_upload_prepare` 의 curl 로 올린다.\n\n"
        + ontology.INSTRUCTIONS
    ),
)

#: 시험이 갈아 끼우는 자리 — 진짜 앱(ASGI)을 여기로 붙인다. 운영에서는 None(실제 네트워크).
_TRANSPORT: httpx.AsyncBaseTransport | None = None

#: 작업(평가 · 지그 생성)이 끝나기를 기다리는 최대 시간(초).
_WAIT_SECONDS = float(os.environ.get("MCP_JOB_WAIT", "90"))

#: 사람이 여는 화면 주소(예: 포털 뒤 `https://<포털>/compcore`). 비우면 백엔드 `/api/health` 의
#: `public_url`(서버의 `APP_PUBLIC_URL`)을 쓴다 — 둘 다 비면 결과에 링크를 붙이지 않는다.
_PUBLIC_URL = os.environ.get("PLATFORM_PUBLIC_URL", "").rstrip("/")
_public_seen: tuple[float, str] | None = None


def _forward_headers(ctx: Context) -> dict[str, str]:
    """들어온 MCP HTTP 요청의 인증 헤더를 백엔드로 — **사용자의 토큰으로** 동작한다."""
    headers: dict[str, str] = {}
    req = getattr(getattr(ctx, "request_context", None), "request", None)
    if req is not None:
        value = req.headers.get("authorization")
        if value:
            headers["Authorization"] = value
    return headers


def _unwrap(response: httpx.Response) -> Any:
    """백엔드 응답 언래핑. 오류 봉투는 {error, details} 로 — **서버의 말을 그대로 전한다.**

    **401 만은 예외로 올린다**(`backend_errors.rejected`) — HWAX 게이트웨이가 위임 토큰을 새로
    받아 다시 부르는 신호다. 401 밖은 결과로 둔다(다시 부르면 쓰기가 두 번 돈다)."""
    if response.status_code == 401:
        raise rejected(response)
    if response.status_code < 400 and not response.content:
        return {"ok": True, "message": "완료"}
    try:
        body = response.json()
    except ValueError:
        return {
            "error": f"HTTP {response.status_code} (non-JSON)",
            "status": response.status_code,
        }
    if response.status_code >= 400:
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return {"error": f"HTTP {response.status_code}", "status": response.status_code}
        label = error.get("code") or response.status_code
        out: dict[str, Any] = {"error": f"[{label}] {error.get('message') or ''}"}
        if error.get("details"):
            out["details"] = error["details"]
        return out
    return body


def _client(timeout: float) -> httpx.AsyncClient:
    """모든 요청이 지나는 클라이언트 — 보내기 전에 경로를 본다(`guards.GuardedClient`)."""
    return guards.GuardedClient(base_url=API_BASE, timeout=timeout, transport=_TRANSPORT)


def _unreachable(path: str, failure: httpx.HTTPError) -> dict[str, Any]:
    """백엔드에 닿지 못했거나 기다리다 끊겼다 — **예외를 그대로 던지지 않고** 오류 봉투로.

    끊긴 것은 「실패」 가 아니다: 서버는 하던 일을 계속한다(DOE 는 뒤에서 돈다). AI 가 그것을
    실패로 읽고 같은 일을 새로 걸지 않게, 무엇을 하면 되는지 함께 말한다."""
    timed_out = isinstance(failure, httpx.TimeoutException)
    return {
        "error": (
            f"[MCP-TIMEOUT] {path} — 기다리다 끊겼습니다. 서버는 하던 일을 계속합니다 — "
            "같은 요청을 새로 걸지 말고 상태를 물으세요(DOE 면 doe_status · doe_wait)."
            if timed_out
            else f"[MCP-UNREACHABLE] {path} — 백엔드에 닿지 못했습니다: {failure}"
        ),
        "retryable": True,
    }


async def _public_url() -> str:
    """화면 주소 — 환경변수가 먼저, 없으면 백엔드에 묻는다(5분 기억, 실패는 기억 안 함)."""
    global _public_seen
    if _PUBLIC_URL:
        return _PUBLIC_URL
    now = time.monotonic()
    if _public_seen is not None and now - _public_seen[0] < 300:
        return _public_seen[1]
    try:
        async with _client(5) as client:
            body = (await client.get("/api/health")).json()
        value = str(body.get("public_url") or "").rstrip("/")
    except (httpx.HTTPError, ValueError, AttributeError):
        return ""
    _public_seen = (now, value)
    return value


async def _linked(body: Any, page: str, ident: Any = None) -> Any:
    """결과에 **「화면에서 열기」 링크**(`url`)를 붙인다 — 채팅에서 사람에게 그대로 건넨다.
    포털 안이면 그 링크로 바로 로그인돼 열린다(포털 SSO). 오류이거나 주소를 모르면 그대로."""
    if not isinstance(body, dict) or "error" in body:
        return body
    ident = ident or body.get("id")
    base = await _public_url()
    if not base or not ident:
        return body
    return {**body, "url": f"{base}/{page}/{ident}"}


async def _get(ctx: Context, path: str, params: dict[str, Any] | None = None) -> Any:
    try:
        async with _client(60) as client:
            response = await client.get(path, params=params, headers=_forward_headers(ctx))
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    return _unwrap(response)


async def _post(
    ctx: Context,
    path: str,
    json_body: Any = None,
    *,
    timeout: float = 120,
    params: dict[str, Any] | None = None,
) -> Any:
    """`timeout` — 서버가 오래 붙잡는 요청(`/doe/run` · `/doe/{id}/wait`)은 그 시간보다 길게.
    짧으면 서버가 기다리는 도중에 우리가 먼저 끊는다(120 초에 끊어 300 초짜리 기다림을 못
    받던 적이 있다)."""
    try:
        async with _client(timeout) as client:
            response = await client.post(
                path, json=json_body, params=params, headers=_forward_headers(ctx)
            )
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    return _unwrap(response)


async def _post_bytes(
    ctx: Context, path: str, json_body: Any = None, *, params: dict[str, Any] | None = None
) -> bytes | dict[str, Any]:
    """파일로 오는 답(PNG 등) — 성공이면 바이트, 실패면 `_unwrap` 과 같은 오류 봉투."""
    try:
        async with _client(120) as client:
            response = await client.post(
                path, json=json_body, params=params, headers=_forward_headers(ctx)
            )
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    if response.status_code >= 400:
        return _unwrap(response)  # type: ignore[no-any-return]
    return response.content


async def _put(ctx: Context, path: str, json_body: Any = None) -> Any:
    try:
        async with _client(60) as client:
            response = await client.put(path, json=json_body, headers=_forward_headers(ctx))
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    return _unwrap(response)


async def _patch(ctx: Context, path: str, json_body: Any = None) -> Any:
    try:
        async with _client(60) as client:
            response = await client.patch(path, json=json_body, headers=_forward_headers(ctx))
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    return _unwrap(response)


async def _delete(ctx: Context, path: str) -> Any:
    try:
        async with _client(60) as client:
            response = await client.delete(path, headers=_forward_headers(ctx))
    except httpx.HTTPError as failure:
        return _unreachable(path, failure)
    return _unwrap(response)


async def _wait_job(ctx: Context, job: Any) -> Any:
    """작업(Job)이 끝날 때까지 폴링한다. 도구 하나가 「걸고 결과까지」 를 돌려줘야 AI 가 한
    번에 읽는다 — 작업 id 만 주면 다음 도구 호출을 또 낸다."""
    if not isinstance(job, dict) or "id" not in job:
        return job
    deadline = asyncio.get_event_loop().time() + _WAIT_SECONDS
    current = job
    while current.get("status") in ("queued", "running"):
        if asyncio.get_event_loop().time() > deadline:
            current["note"] = (
                f"{_WAIT_SECONDS:.0f}초 안에 안 끝났습니다 — get_job 으로 다시 보세요."
            )
            return current
        await asyncio.sleep(1.0)
        current = await _get(ctx, f"/api/jobs/{_seg(job['id'])}")
        # 오류 봉투는 {"error": "..."} 뿐이고 작업 응답은 `"error": null` 칸을 **늘** 든다 —
        # `"error" in current` 로 가르면 running 인 작업을 오류로 잘못 읽는다(실측).
        if not isinstance(current, dict) or "kind" not in current:
            return current
    return current


def _slim_job(job: Any) -> Any:
    """작업 응답에서 AI 가 읽을 것만 — 요약 · 오류 · 작업물 종류. 삼각형 같은 큰 것은 없다."""
    if not isinstance(job, dict) or "status" not in job:
        return job
    return {
        "job_id": job.get("id"),
        "kind": job.get("kind"),
        "status": job.get("status"),
        "error": job.get("error"),
        "summary": job.get("summary"),
        "artifacts": [
            {"kind": a.get("kind"), "id": a.get("id"), "filename": a.get("filename")}
            for a in job.get("artifacts", [])
        ],
        "note": job.get("note"),
    }


def _material_snapshot(conditions: Any) -> dict[str, Any] | None:
    """조건에 실린 재료가 **그날 받은 사본**이라는 것을 말한다.

    `materials[].payload` 는 재료를 고른 날(`ref.fetched_at`)의 값을 그대로 둔
    것이다 — MatNexus 가 값을 고친 뒤에도 그 설계점의 뜻이 바뀌지 않게
    (docs/해석-조건-설계.md 6장). 그런데 AI 가 이 값을 「그 재료의 물성」 으로
    옮기면 어제의 값을 오늘 것으로 말하게 된다. 여러 앱의 도구가 한 목록에
    섞이는 HWAX 에서는 더 그렇다(ADR 0009)."""
    items = conditions.get("materials") if isinstance(conditions, dict) else None
    if not isinstance(items, list):
        return None
    rows = [
        {
            "code": ref.get("code"),
            "name": ref.get("name"),
            "source": ref.get("source"),
            "fetched_at": ref.get("fetched_at"),
        }
        for ref in (one.get("ref") for one in items if isinstance(one, dict))
        if isinstance(ref, dict)
    ]
    if not rows:
        return None
    return {
        "note": (
            "조건의 materials[].payload 는 그 재료를 고른 날(fetched_at)의 "
            "값 사본이다 — 이 설계점의 뜻을 지키려고 그대로 둔다. 재료의 지금 "
            "값 · 출처는 MatNexus(물성 정본)의 get_material 로 본다."
        ),
        "items": rows,
    }


def _slim_version(version: Any) -> Any:
    if not isinstance(version, dict) or "recipe" not in version:
        return version
    conditions = version.get("conditions") or {}
    slim = {
        "number": version.get("number"),
        "source": version.get("source"),
        "note": version.get("note"),
        "recipe": version.get("recipe"),
        # 저장된 해석 조건 — 없으면 AI 가 사람이 만든 조건을 못 보고 `set_conditions` 로
        # 통째로 덮는다.
        "conditions": conditions,
        "evaluation": _slim_job(version.get("job")),
        "promoted_part_id": version.get("promoted_part_id"),
        "promoted_part_version": version.get("promoted_part_version"),
    }
    snapshot = _material_snapshot(conditions)
    if snapshot:
        slim["materials_snapshot"] = snapshot
    return slim


# --------------------------------------------------------------------------- #
# 가이드 — 서버가 쥔다. 로컬에 본문을 두면 사람마다 복사 시점이 달라 낡는다.
# --------------------------------------------------------------------------- #
_GUIDE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guide", "GUIDE.md")


def _guide_sections() -> tuple[str, dict[str, str]]:
    try:
        with open(_GUIDE_PATH, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return "", {}
    version = ""
    found = re.search(r"^<!--\s*version:\s*(\S+)\s*-->", text, re.M)
    if found:
        version = found.group(1)
    out: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        match = re.match(r"^##\s+(\S+)", line)
        if match:
            current = match.group(1).strip().lower()
            out[current] = []
        elif current:
            out[current].append(line)
    return version, {key: "\n".join(lines).strip() for key, lines in out.items()}


@mcp.tool()
async def get_guide(ctx: Context, topic: str | None = None) -> dict[str, Any]:
    """**시작하기 전에 먼저 부른다.** 레시피가 무엇이고 어떤 순서로 도구를 쓰는지가 여기 있다.

    `topic` 없이 부르면 overview. 세부가 필요하면 그때 주제를 지정한다:
      - `recipe`   피처 종류 · 좌표계 · 자주 하는 실수
      - `workflow` 그리기 → 검증 → 저장 → 지그 → 등록의 순서
      - `jig`      지그 생성 옵션과 결과 읽는 법"""
    del ctx
    version, sections = _guide_sections()
    if not sections:
        return {
            "error": "가이드를 읽을 수 없습니다(서버 설치 문제). 도구 설명만으로 진행하세요."
        }
    if topic:
        key = topic.strip().lower()
        if key not in sections:
            return {"error": f"그런 주제가 없습니다: {topic}", "topics": sorted(sections)}
        return {"guide_version": version, "topic": key, "content": sections[key]}
    return {
        "guide_version": version,
        "topic": "overview",
        "content": sections.get("overview", ""),
        "more_topics": [t for t in sections if t != "overview"],
    }


# --------------------------------------------------------------------------- #
# 레시피
# --------------------------------------------------------------------------- #
@mcp.tool()
async def recipe_schema(ctx: Context) -> Any:
    """레시피의 **피처 종류와 칸**(JSON Schema), 내장 템플릿 넷(상자 · 원기둥 · 구멍판 · L
    브래킷), 그리고 사람이 저장해 둔 템플릿 목록(`saved_templates` — 내 것과 공용).
    새로 그릴 때는 템플릿에서 시작해 고치는 것이 빠르다.

    저장 템플릿의 **레시피 본문은 여기 없다**(목록이 무거워진다) — `template_recipe(id)` 로
    받는다."""
    schema = await _get(ctx, "/api/cad/recipe/schema")
    saved = await _get(ctx, "/api/templates", {"limit": 50})
    if isinstance(schema, dict) and isinstance(saved, dict):
        schema["saved_templates"] = [
            {
                "id": t["id"],
                "name": t["name"],
                "description": t["description"],
                "where": "내 것" if t["mine"] else f"공용 · {t['owner_name']}",
                "folder": t.get("folder", ""),
                "node_count": t["node_count"],
            }
            for t in saved.get("items", [])
        ]
    return schema


@mcp.tool()
async def template_recipe(ctx: Context, template_id: str) -> Any:
    """저장된 템플릿의 **레시피 본문**. `recipe_schema` 의 `saved_templates` 에서 고른 id 로
    받아서, 치수를 고쳐 `create_work` · `save_version` 에 넣는다."""
    return await _get(ctx, f"/api/templates/{_seg(template_id)}")


@mcp.tool()
async def save_template(
    ctx: Context,
    name: str,
    recipe: dict[str, Any],
    description: str = "",
    shared: bool = False,
    folder: str = "",
    tags: list[str] | None = None,
) -> Any:
    """지금 레시피를 **템플릿으로 저장**한다 — 다음에 그릴 때의 출발점. `shared` 를 켜면 공용
    자리에 놓여 누구나 고른다(고치는 것은 작성자뿐). `folder` 는 템플릿 공간의 폴더
    경로(`판금/브래킷` — 비우면 맨 위). 있는 폴더는 `recipe_schema` 의 `saved_templates` 에
    보인다.

    한 번 쓰고 말 것은 저장하지 않는다. 치수만 바꿔 되풀이해 쓸 모양일 때만."""
    return await _post(
        ctx,
        "/api/templates",
        {
            "name": name,
            "description": description,
            "recipe": recipe,
            "is_shared": shared,
            "folder": folder,
            "tags": tags or [],
        },
    )


@mcp.tool()
async def recipe_check(ctx: Context, recipe: dict[str, Any]) -> Any:
    """레시피를 **실제로 만들어 본다.** 통과하면 크기 · 부피 · 면 수 · 노드별 요약이, 실패하면
    어느 피처가 왜인지가 돌아온다. **저장 전에 반드시 이것을 통과시킨다** — 실패 메시지를 읽고
    고쳐 다시 부른다(필렛이 크다 · 앞에 없는 노드 · 스케치가 결과 등)."""
    problems = await _post(ctx, "/api/cad/recipe/check", {"recipe": recipe})
    if isinstance(problems, dict) and problems.get("problems"):
        return {"ok": False, "problems": problems["problems"]}
    info = await _post(ctx, "/api/cad/recipe/info", {"recipe": recipe})
    if isinstance(info, dict) and "error" in info:
        return {"ok": False, **info}
    return {"ok": True, "summary": info.get("summary") if isinstance(info, dict) else info}


@mcp.tool()
async def recipe_geometry(
    ctx: Context, recipe: dict[str, Any], material: str | None = None
) -> Any:
    """만든 형상의 **치수표** — 크기 · 평면(법선 · 넓이) · 원통 · **구멍(지름 · 중심 · 깊이)**.

    사람은 3D 를 보고 자를 대지만 너는 못 본다. 그러니 **그린 뒤에는 이것으로 확인한다**:
    구멍이 뜻한 자리에 뚫렸나, 바닥이 평평한가, 두께가 맞나. 제품을 기준으로 지그를 그릴 때도
    먼저 제품의 치수표를 본다(`part_geometry` · `work_geometry`).

    `material`(steel · aluminum · abs …)을 주면 **질량 · 무게중심 · 관성 모멘트**까지 낸다 —
    무게 중심을 잡거나 진동을 볼 때 쓴다."""
    return await _post(
        ctx, "/api/cad/recipe/geometry", {"recipe": recipe, "material": material}
    )


@mcp.tool()
async def recipe_views(
    ctx: Context,
    recipe: dict[str, Any],
    views: list[str] | None = None,
    width: int = 640,
) -> Any:
    """도면을 **그림으로 본다** — iso · front · top · right 의 은선 투영(보이는 선 실선, 가려진
    선 점선). 네가 그린 것이 뜻대로인지 눈으로 확인하는 유일한 길이다. `recipe_check` 통과 뒤,
    저장 전에 본다. 답은 이미지들과 한 줄 설명."""
    got = await _post(
        ctx,
        "/api/cad/recipe/views",
        {"recipe": recipe, "views": views or ["iso", "front", "top", "right"], "width": width},
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    out: list[Any] = []
    for name, one in got["views"].items():
        out.append(f"[{name}]")
        out.append(Image(data=base64.b64decode(one["png_base64"]), format="png"))
    return out


@mcp.tool()
async def recipe_find(ctx: Context, recipe: dict[str, Any], query: dict[str, Any]) -> Any:
    """말로 고른 **엣지 · 면의 좌표** — 좌표를 짐작하지 않는다. query 예:
    - 윗면 테두리 엣지: `{"what":"edges","of_face_role":"top","kind":"line"}`
    - 지름 8 구멍의 위 원: `{"kind":"circle","radius":4,"near":[20,10,12]}`
    - 옆면들: `{"what":"faces","role":"side"}`
    - 조립에서 블록의 아랫면: `{"what":"faces","body":"블록","normal":[0,0,-1]}`
    칸: what(edges|faces|vertices) · kind · role(top|bottom|side|step|underside) ·
    of_face_role · of_face(면 질의 — 그 면들의 테두리 엣지 · 꼭짓점) · axis(x|y|z) · normal ·
    radius · min_length · max_length · body · near · limit. 이 질의를 그대로 fillet · chamfer
    의 `edges: {"query": …}` 에 쓰면 DOE 가 치수를 바꿔도 같은 엣지를 찾는다. **`near` 는 그
    점에서 가장 가까운 하나**다 — 여럿을 가까운 순으로 보려면 `limit` 을 함께 준다.
    `body` 는 `recipe_bodies` 의 이름(조립의 구성품, 단품은 「전체」) — 틀리면 답의
    `bodies` 에 있는 이름이 온다. 답의 `midpoint`(엣지) · `center`(면)를 fillet/chamfer 의
    `near`, 스케치의 `plane` 에 그대로 쓴다. 이 질의를 선택 그룹의 `select` 로 쓰면 **여기서
    본 것과 같은 것**을 집는다(그룹은 `near` 가 없으면 맞는 것 전부)."""
    return await _post(ctx, "/api/cad/recipe/find", {"recipe": recipe, "query": query})


@mcp.tool()
async def recipe_cutlist(ctx: Context, recipe: dict[str, Any], node_id: str) -> Any:
    """구조 프레임(`frame`)의 **절단 목록** — 부재마다 자를 길이(가장 긴 데, mm) · 시작 · 끝의
    자르는 각(도, 0 = 직각 · 45 = 45° 마이터) · 부피(mm³), 그리고 합계. 질량은 재료 밀도 x
    부피(알루미늄 2.7 · 강 7.85 g/cm³). 지그를 실제로 만들 때 재단 · 주문 목록으로 쓴다."""
    return await _post(ctx, "/api/cad/recipe/cutlist", {"recipe": recipe, "node": node_id})


@mcp.tool()
async def recipe_unfold(
    ctx: Context,
    recipe: dict[str, Any],
    k_factor: float = 0.5,
    flip: bool = False,
    node_id: str | None = None,
) -> Any:
    """굽힌 판(판금)의 **전개도** 요약 — 펼친 크기 · 넓이 · 두께, 굽힘마다 선(전개도 좌표) ·
    각 · 안쪽 반지름 · 방향(up/down — 기준면이 위를 보게 펼쳤을 때 플랜지가 올라오나) · 굽힘
    여유.

    레시피로 굽힌 판(`bend` · `sheet_metal`)도, 가져온 판금 STEP(`import_step`)도 편다.
    `k_factor` 는 굽힐 때와 같게(기본 0.5 — 재질 · 공법마다 0.3~0.5). `flip` 은 반대쪽 겉면을
    기준으로. 레시피 안에서 펼친 판이 필요하면 노드 `{"op": "unfold", "target": …}`.
    레이저용 DXF(외곽 · 굽힘선 층 · 「UP 90° R3」 글씨)는 사람이 화면의 「파일」 탭
    「전개도」 로 받는다. `notes` 에 「전개하면 플랜지끼리 겹칩니다」 가 있으면 코너 릴리프가
    필요하다."""
    return await _post(
        ctx,
        "/api/cad/recipe/unfold",
        {"recipe": recipe, "k_factor": k_factor, "flip": flip, "node": node_id},
    )


@mcp.tool()
async def recipe_drawing(
    ctx: Context,
    recipe: dict[str, Any],
    title: str = "",
    sheet: str = "A3",
    material: str = "",
    note: str = "",
    node_id: str | None = None,
) -> Any:
    """**도면**(2D) — 3각법 세 뷰(정면 · 평면 · 우측면) · 전체 치수 · 구멍 기호와 구멍표
    (지름 · 관통/깊이 · 카운터보어 · 위치) · 표제란(이름 · 재료 · 축척 · 메모). 답은 요약
    (축척 · 구멍표 · 치수 값)과 도면 그림 한 장.

    `sheet` 는 A3 · A4. 축척은 표준 축척(5:1 … 1:100) 중 들어가는 가장 큰 것을 서버가
    고른다. 구멍 위치(x, y)는 그 구멍이 원으로 보이는 뷰의 **왼쪽 아래 모서리**에서 잰다.
    `node_id` 를 주면 그 피처까지의 형상. 가공처에 보낼 PDF · 고칠 수 있는 DXF(진짜 치수
    객체)는 사람이 화면의 「파일」 탭 「도면」 으로 받는다."""
    body = {
        "recipe": recipe,
        "title": title,
        "sheet": sheet,
        "material": material,
        "note": note,
        "node": node_id,
    }
    summary = await _post(ctx, "/api/cad/recipe/drawing", body, params={"format": "json"})
    if not isinstance(summary, dict) or "error" in summary:
        return summary
    picture = await _post_bytes(ctx, "/api/cad/recipe/drawing", body, params={"format": "png"})
    if isinstance(picture, dict):
        return [summary, picture]
    return [summary, Image(data=picture, format="png")]


@mcp.tool()
async def sketch_solve(
    ctx: Context, shape: dict[str, Any], params: dict[str, Any] | None = None
) -> Any:
    """**구속 윤곽**(`{"type": "constrained", points, segments, constraints}`)을 풀어 본다 —
    점마다 푼 자리와 남은 움직임(`free`, 0 이면 다 정해졌다). 맞지 않는 구속은 몇째인지 말한다.
    `params` 는 치수 칸의 `=변수` 를 풀 도면 변수. 스케치에 넣기 전에 여기서 확인한다."""
    return await _post(
        ctx, "/api/cad/recipe/sketch-solve", {"shape": shape, "params": params or {}}
    )


@mcp.tool()
async def recipe_midsurface(
    ctx: Context, recipe: dict[str, Any], node_id: str | None = None
) -> Any:
    """얇은 판의 **중간면** — 두께 가운데의 면(셸 요소 해석용) 요약: 판마다 두께 · 넓이 ·
    면 수, 그리고 알림(두께가 곳곳에 다르면 그 자리가 빠졌을 수 있다).

    판금 · 굽힌 판 · 쉘 상자 · 가져온 판금 STEP. 판이 아니면(두께가 윗면 폭보다 크다) 까닭과
    함께 거절한다. STEP 은 사람이 화면의 「파일」 탭 「중간면」 으로 받고, DOE 는
    `doe_create(..., outputs=["midsurface"])` 로 점마다 함께 낸다."""
    return await _post(ctx, "/api/cad/recipe/midsurface", {"recipe": recipe, "node": node_id})


@mcp.tool()
async def recipe_selectors(ctx: Context, recipe: dict[str, Any], pick: dict[str, Any]) -> Any:
    """찍은 자리를 **말로 되돌려 받는다** — 「bottom 면」 · 「반지름 4.25 원통면」(4개).

    `pick` 은 `{"what": "faces"|"edges"|"vertices", "point": [x, y, z]}`. 답의 후보마다
    `select`(셀렉터)와 `matches`(지금 몇 개에 맞나)가 있다.

    **좌표를 그대로 조건에 박지 마라.** 실험계획이 치수를 바꾸면 그 자리에 아무것도 없다.
    이 셀렉터를 선택 그룹(named_selections)에 쓰면 설계점마다 다시 풀린다."""
    return await _post(ctx, "/api/cad/recipe/selectors", {"recipe": recipe, "pick": pick})


@mcp.tool()
async def recipe_measure(
    ctx: Context, recipe: dict[str, Any], a: dict[str, Any], b: dict[str, Any]
) -> Any:
    """둘 사이를 **잰다** — 거리(축별 차) · 평면끼리 각도 · 평행이면 간격 · 점과 평면의 수직
    거리. 선택자: `{"point":[x,y,z]}` · `{"hole_near":[…]}`(구멍 중심 · 지름) ·
    `{"face_near":[…]}` · `{"edge_near":[…]}`. 예: 두께 = 윗면과 바닥면의 gap,
    구멍 간 거리 = 두 hole_near."""
    return await _post(ctx, "/api/cad/recipe/measure", {"recipe": recipe, "a": a, "b": b})


@mcp.tool()
async def patch_work(
    ctx: Context, work_id: str, ops: list[dict[str, Any]], note: str = ""
) -> Any:
    """작업의 현재 도면을 **연산 몇 개로 고쳐 새 버전**으로 — 레시피 전체를 되보내지 않는다.
    연산: `set_param{name,value}` · `remove_param{name}` · `add_node{node,before?}` ·
    `set_field{id,field,value}`(value null 이면 칸 지움) ·
    `remove_node{id}`(가리키는 것이 있으면 거절) · `move_node{id,before?}` ·
    `rename_node{id,new_id}`(가리키는 곳도 따라감).
    고친 도면이 틀리면 저장하지 않고 문제와 고친 레시피를 돌려준다. 끝나면 평가 요약.

    **지그 작업이면 제품과의 간섭(`jig_interference`)도 붙는다** — 받침을 옮기거나 높이를
    바꾼 뒤 따로 `jig_check` 를 부르지 않아도 된다. `ok` 가 거짓이면 `hits` 의 요소를 다시
    옮긴다. 조립 작업에 그린 노드를 섞었으면 `warning` 이 붙는다(`create_work` 참고)."""
    version = await _post(
        ctx,
        f"/api/works/{_seg(work_id)}/patch",
        {"ops": ops, "note": note or "AI 가 부분 수정"},
    )
    if not isinstance(version, dict) or "error" in version:
        return version
    evaluation = await _wait_job(ctx, version.get("job"))
    out: dict[str, Any] = {
        "work_id": work_id,
        "version": version.get("number"),
        "recipe": version.get("recipe"),
        "evaluation": _slim_job(evaluation),
    }
    checked = _slim_jig_check(await _post(ctx, f"/api/works/{_seg(work_id)}/jig-check", {}))
    if checked is not None:
        out["jig_interference"] = checked
    warning = await _assembly_note(ctx, work_id, version.get("recipe"))
    if warning:
        out["warning"] = warning
    return out


def _slim_jig_check(report: Any) -> dict[str, Any] | None:
    """지그 간섭 검사의 요지 — 걸린 쌍만. 지그가 아니거나 제품 자리를 모르면 None."""
    if not isinstance(report, dict) or "error" in report or not report.get("available"):
        return None
    hits = [
        {"a": one["a"], "b": one["b"], "volume": one["volume"]}
        for one in report.get("items", [])
        if not one.get("ok")
    ]
    return {"ok": bool(report.get("ok")), "hits": hits, "parts": report.get("parts", [])}


@mcp.tool()
async def jig_check(ctx: Context, work_id: str, recipe: dict[str, Any] | None = None) -> Any:
    """지그의 요소(받침_1 · 위치_핀_1 · 클램프_1 …)마다 **제품 · 서로와 겹치는가.** 제품은
    지그를 만들 때의 것을 생성기 좌표계로 놓는다(높이는 레시피의 `받침_높이`). `recipe` 를
    주면 저장하지 않고 그것을 본다 — 고치기 전에 미리 확인할 때. 아무것도 저장하지 않는다.
    제품 자리를 모르면(손으로 그린 지그 · 낙하 지그) `available: false` 와 까닭."""
    report = await _post(ctx, f"/api/works/{_seg(work_id)}/jig-check", {"recipe": recipe})
    if not isinstance(report, dict) or "error" in report or not report.get("available"):
        return report
    return _slim_jig_check(report)


@mcp.tool()
async def place_on(
    ctx: Context,
    work_id: str,
    mover: str,
    onto: str,
    face: str = "top",
    offset: float = 0.0,
    align: str = "center",
    note: str = "",
) -> Any:
    """조립에서 구성품 `mover` 를 `onto` 의 면에 **얹는다** — 「지그 윗면에 부품 바닥을」.
    `face` 는 top|bottom|+x|-x|+y|-y, `offset` 은 띄우는 거리, `align` 은 나머지 두 축(center|
    min|max). 경계 상자로 맞추므로 닿는 면이 평면일 때 정확하다. translate 를 계산해
    새 버전으로 저장하고 값을 돌려준다. 부품 + 생성된 지그는 `assemble_jig_on_part` 가
    더 정확하다."""
    got = await _get(ctx, f"/api/works/{_seg(work_id)}")
    if not isinstance(got, dict) or "error" in got:
        return got
    current = got.get("current") or {}
    placed = await _post(
        ctx,
        "/api/cad/recipe/place",
        {
            "recipe": current.get("recipe"),
            "mover": mover,
            "onto": onto,
            "face": face,
            "offset": offset,
            "align": align,
        },
    )
    if not isinstance(placed, dict) or "error" in placed:
        return placed
    if placed["problems"]:
        return {"error": "놓은 뒤 도면이 틀립니다", "problems": placed["problems"]}
    saved = await save_version(
        ctx, work_id, placed["recipe"], note or f"{mover} 를 {onto} 의 {face} 에 얹음"
    )
    return {**saved, "translate": placed["translate"]}


@mcp.tool()
async def recipe_interference(
    ctx: Context, recipe: dict[str, Any], tolerance: float | None = None
) -> Any:
    """조립(group)의 **구성품끼리 겹치는가** — 모든 쌍의 겹침 부피(mm³). `ok` 가 False 면
    `items` 에 어느 것과 어느 것이 얼마나 겹치는지 있다. 허용치(기본 0.5 mm³) 이하는 닿은 것.

    조립을 저장하기 전, 그리고 지그를 고친 뒤(받침을 옮기거나 튜닝부를 붙인 뒤) 부른다 — 서버는
    겹친 채로도 저장해 주므로 네가 봐야 한다. DOE 설계점에는 서버가 점마다 붙여 준다
    (`doe_points` 의 `interference`)."""
    return await _post(
        ctx, "/api/cad/recipe/interference", {"recipe": recipe, "tolerance": tolerance}
    )


@mcp.tool()
async def sweep_parameter(
    ctx: Context,
    recipe: dict[str, Any],
    param: str,
    values: list[float],
    material: str | None = None,
) -> Any:
    """치수 하나를 값마다 바꿔 만들어 보고 **치수표를 나란히** 받는다(한 번에 40개까지).

    「연결부는 그대로 두고 두께만 바꿔 가며 고른다」 가 이 한 번으로 된다 — 질량 · 관성 ·
    크기가 어떻게 달라지는지 보고 고른다. 연결부를 이루는 칸에는 그 치수를 **쓰지 않아야**
    안 변한다."""
    return await _post(
        ctx,
        "/api/cad/recipe/sweep",
        {"recipe": recipe, "param": param, "values": values, "material": material},
    )


@mcp.tool()
async def beam_frequency(
    ctx: Context,
    length_mm: float,
    width_mm: float,
    thickness_mm: float | None = None,
    target_hz: float | None = None,
    material: str = "aluminum",
    support: str = "cantilever",
    added_mass_g: float = 0,
) -> Any:
    """납작한 보의 1차 굽힘 공진 **가늠값**, 또는 목표 주파수를 내는 **두께**.

    지그를 세트의 공진에 맞출 때 쓴다: 붙는 부품 무게를 `added_mass_g` 로 주고 목표 Hz 를 주면
    두께가 나온다 → 그 두께로 레시피를 그려 `sweep_parameter` 로 질량을 확인한다.

    **해석이 아니다.** 균일 직사각형 보 · 완전 고정 가정의 닫힌 식이라 ±10% 는 흔하고, 물림이
    무르면 실제는 더 낮다. 응답의 `accuracy` · `warnings` 를 사용자에게 그대로 전한다."""
    return await _post(
        ctx,
        "/api/cad/beam-frequency",
        {
            "length_mm": length_mm,
            "width_mm": width_mm,
            "thickness_mm": thickness_mm,
            "target_hz": target_hz,
            "material": material,
            "support": support,
            "added_mass_g": added_mass_g,
        },
    )


@mcp.tool()
async def conditions_schema(ctx: Context) -> Any:
    """해석 조건에 **어떤 칸이 있는가** — 구속 · 하중 · 접촉 · 초기조건 · 국부 메시 · 해석
    설정의 종류와 칸 목록, 그리고 파트별 설정(`body_settings` — 거동 · 표현 · 해석 제외 ·
    메시)의 칸. 조건을 쓰기 전에 이것을 읽어라(레시피 전에 `recipe_schema` 를 읽는 것과
    같다).

    읽을 곳: 종류의 한글 이름(`fields.type.labels`) · 한 줄 설명(`notes`) · 칸의 제목 · 단위
    · 설명 · 쓰는 종류(`only_for`), **종류마다 받는 선택 그룹**(`accepts` — 면 · 원통면 ·
    바디 …), 입력 단위계(`input_system`, mm · N · t). 자세한 규칙은
    `get_guide("conditions")`."""
    return await _get(ctx, "/api/cad/conditions/schema")


@mcp.tool()
async def set_conditions(
    ctx: Context, work_id: str, conditions: dict[str, Any], number: int | None = None
) -> Any:
    """작업 버전에 **해석 조건**을 붙인다 — 경계 · 하중 · 접촉 · 초기조건 · 해석 설정 · 물성 ·
    파트별 설정(`body_settings`: 파트마다 강체 · 쉘 · 해석 제외 · 요소 크기 — 기본값인 파트는
    적지 않는다).

    **값은 늘 mm · N · MPa · tonne 으로 적는다** — `units.system` 은 내보내기 단위계다(SI 를
    골라도 적는 값은 mm · MPa). **종류마다 받는 선택 그룹이 정해져 있다** — 사양표의
    `accepts`: 접촉 · 압력은 면, 원통 지지 · 베어링은 원통면(선택 규칙에
    `"kind": "cylinder"` 필요 — `recipe_find` 로 찾은 셀렉터를 쓴다), 힘은 면 · 엣지 · 점.
    어기면 거절되고 메시지가 고칠 곳을 말한다. 해석 설정도 종류마다 필요한 칸이 다르다(모달
    `modes`, 명시적 `end_time` …).

    **조건은 면을 직접 가리키지 않는다.** `named_selections` 에 선택 그룹을 만들고(셀렉터는
    `recipe_selectors` 로 받는다) 조건은 그 이름만 가리킨다. 좌표를 박으면 실험계획이 치수를
    바꾸는 순간 그 자리에 아무것도 없다. 여러 자리를 한 그룹으로 묶으려면
    `select` 를 `{"any": [셀렉터, …]}` 로 준다(한 종류끼리 — 면이면 면만).
    구속의 `cs` 는 좌표계 이름이다 — 기본 `global`(전역). 이름 붙인 좌표계는 레시피의
    `coordinate_systems`(원점 · 회전, 식 가능) 또는 조건의 `coordinate_systems`(같은 모양, 또는
    `on` 으로 선택 그룹의 면에 붙인다)에 둔다. 없는 이름을 가리키면 거절된다.
    셀렉터의 `near` 는 **지금 형상에서의 자리**다 — DOE 로 내보낼 때 변수를 따라 옮겨
    찾는다. 가능하면 종류 · 방향으로 먼저 거른 후보(「+X 방향 평면 중 이 면」)를 쓴다.

    숫자 칸에는 레시피와 **같은 식**을 쓸 수 있다(`"=압력"`) — 변수는 레시피의 `params` 다.
    그 변수를 실험계획으로 훑으면 형상과 하중이 함께 움직인다.

    물성은 `materials[].apply_to` 에 **바디 이름 목록**을 준다(`/api/cad/recipe/bodies` 의
    `name` — 단품이면 `["전체"]`). **바디 하나에 물성 하나**다 — 둘이 한 바디를 가리키면
    거절된다. 빈 목록은 「담아만 둔 재료」 라 내보낼 때 덱을 안 뽑는다.

    새 버전을 만들지 않는다 — 도면이 안 바뀌었으니까. `number` 를 안 주면 현재 버전."""
    if number is None:
        got = await _get(ctx, f"/api/works/{_seg(work_id)}")
        if not isinstance(got, dict) or "error" in got:
            return got
        number = got["current_version"]
    return await _put(
        ctx,
        f"/api/works/{_seg(work_id)}/versions/{_seg(number)}/conditions",
        {"conditions": conditions},
    )


@mcp.tool()
async def recipe_bodies(ctx: Context, recipe: dict[str, Any]) -> Any:
    """이 도면의 **바디 이름들** — 물성의 `apply_to` 와 재료 인자의 `bodies` 에 쓴다.

    이름은 서버가 정한다(내보낼 때 쓰는 것과 같다). 단품이면 「전체」 하나, 조립이면 구성품마다
    하나(`group` 의 대상 id). 부피 · 무게중심도 함께 온다."""
    return await _post(ctx, "/api/cad/recipe/bodies", {"recipe": recipe})


@mcp.tool()
async def conditions_contacts(
    ctx: Context, recipe: dict[str, Any], conditions: dict[str, Any]
) -> Any:
    """조립의 **인접 바디와 정의된 접촉**을 견준다 — 화면의 「접촉 검사」 와 같다.

    - `touching`: 인접 바디 쌍(접촉 면적 mm² · 위치). 모서리만 닿은 것은 빠진다.
    - `missing`: **접촉 미정의** 인접 바디 쌍. 접촉을 하나라도 건 모델에서는 이 쌍이 떨어진
      채로 풀려 부품이 뜬다(CalculiX 실측: 모드 여섯이 모두 0 Hz). 그대로 두지 않는다.
    - `proposal`: 그 쌍을 **본딩으로 채울 것** — `named_selections`(양쪽 면 그룹, 셀렉터는
      `recipe_selectors` 의 기본 후보와 같다)와 `contacts`. 조건에 그대로 더해
      `set_conditions`.
    - `notes`: 모달 · 조화 응답 · 랜덤 진동에서 접촉이 풀리는 법 — 마찰 · 거친 접촉은 붙은
      것으로, 마찰 없음 · 분리 없음은 미끄러지는 것으로. 미끄럼으로만 이어진 바디는 0 Hz 모드가
      생긴다.

    조립에 조건을 다 걸었으면 저장 전에 한 번 부른다."""
    return await _post(
        ctx, "/api/cad/conditions/contacts", {"recipe": recipe, "conditions": conditions}
    )


def _condition_item(row: dict[str, Any]) -> dict[str, Any]:
    """재료 한 줄 → 해석 조건의 `materials[]` 항목 — **화면이 싣는 모양 그대로**(payload
    통째로). 어디에 붙일지(`apply_to`)는 비워 둔다 — 바디 이름을 넣거나, 재료 인자의 후보로
    담아 둘 때는 빈 채로."""
    source = str(row.get("source") or "")
    kind = {"catalog": "matnexus-catalog", "literature": "matnexus-literature"}.get(
        source, "matnexus"
    )
    return {
        "apply_to": [],
        "ref": {
            "source": kind,
            "material_id": row.get("id"),
            "code": row.get("code"),
            "name": row.get("name"),
            "fetched_at": datetime.now(UTC).isoformat(),
        },
        "payload": row.get("payload") or {},
    }


_MATERIAL_USE = (
    "해석 조건(materials)에 넣을 재료를 고르는 결과다. 재료의 물성 값 · 출처 · "
    "최신 여부를 묻는 질문의 답으로 옮기지 않는다 — 그것은 MatNexus(물성 정본)의 "
    "search_materials · get_material 이다."
)


def _material_origin(
    *, sources: set[str], fallback: bool = False, detail: str = ""
) -> dict[str, Any]:
    """재료 결과가 **어디서 왔고 무엇에 쓰는 것인지** — 재료 도구의 결과마다 싣는다.

    물성의 정본은 MatNexus 다. 이 서버는 그것을 **설치의 MatNexus 계정 하나**로
    중계한다(`backend/app/shared/clients/matnexus.py` — 「경계는 이 토큰이 누구냐
    하나」). 그래서 여기서 보이는 재료는 부르는 사람의 MatNexus 권한이 아니라 그
    계정이 보는 것이고, MatNexus 에 못 닿으면 이 서버에 올려 둔 카탈로그(사본)에서
    온다. 그 사실이 결과에 안 실리면 HWAX 처럼 MatNexus 의 도구와 이 도구가 한
    목록에 섞이는 곳에서 이 결과가 물성의 답으로 옮겨진다(ADR 0009)."""
    copy = fallback or "catalog" in sources
    origin: dict[str, Any] = {
        "canonical": "MatNexus",
        "via": "CompCore 설치의 MatNexus 계정 — 부르는 사람의 MatNexus 권한이 아니다",
        "copy": copy,
        "use_for": _MATERIAL_USE,
    }
    if copy:
        origin["copy_note"] = (
            "MatNexus 에 닿지 못해 이 서버에 올려 둔 카탈로그(사본)에서 왔다 — "
            "지금 값과 다를 수 있다."
        )
    if detail:
        origin["detail"] = detail
    return origin


@mcp.tool()
async def condition_material_search(
    ctx: Context,
    query: str = "",
    source: str = "registered",
    family: str = "",
    category: str = "",
    limit: int = 20,
) -> Any:
    """**해석 조건에 붙일 재료 고르기** — 재료의 물성을 묻는 질문의 답이 아니다.

    재료는 MatNexus(물성 정본)에서 오지만, 이 도구는 **CompCore 설치의 MatNexus
    계정**으로 묻는다 — 부르는 사람의 MatNexus 권한이 아니다. 「SECC 탄성계수가
    얼마냐」 「이 값이 실측이냐」 같은 물음은 MatNexus 의 `search_materials` ·
    `get_material` 로 답한다. 여기서는 조건의 `materials` 에 넣을 재료를 이름 ·
    별칭 · 번호로 찾는다.

    `source`: `registered`(기본 — 조직이 시험 · 등록한 재료) 또는 `literature`(문헌
    카탈로그, 수천 건. 목록에는 값이 없다 — 고른 뒤 `condition_material_get` 으로
    받는다). 줄마다 번호(`code`) · 이름 · 밀도 · 푸아송비가 온다. 결과의 `origin` 이
    어디서 왔는지 말한다 — `copy` 가 참이면 MatNexus 에 못 닿아 올려 둔
    카탈로그(사본)에서 찾은 것이다. **물성 값을 지어내지 마라** — 여기서 찾은 것만
    싣는다."""
    got = await _get(
        ctx,
        "/api/materials",
        {
            "q": query,
            "source": source,
            "family": family,
            "category": category,
            "limit": max(1, min(int(limit), 100)),
        },
    )
    if isinstance(got, dict) and isinstance(got.get("items"), list):
        items = got["items"]
        # 목록에서는 payload 를 뺀다 — 한 줄에 수 KB 라 스무 줄이면 대화가 그것으로 찬다.
        got = {
            **got,
            "items": [
                {key: value for key, value in row.items() if key != "payload"} for row in items
            ],
            "origin": _material_origin(
                sources={str(row.get("source") or "") for row in items},
                fallback=bool(got.get("fallback")),
                detail=str(got.get("detail") or ""),
            ),
        }
    return got


@mcp.tool()
async def condition_material_get(
    ctx: Context, code_or_id: str, source: str = "registered"
) -> Any:
    """**해석 조건에 넣을 재료 항목**(`condition_item`) — 물성을 묻는 질문의 답이 아니다.

    값은 지금 MatNexus(물성 정본)에서 **CompCore 설치의 계정으로** 받아 온 것이고,
    조건에 넣으면 그날의 사본으로 남는다(`condition_item.ref.fetched_at`). 재료의 지금
    값 · 출처 · 최신 여부를 묻는 물음은 MatNexus 의 `get_material` 로 답한다. 결과의
    `origin` 이 어디서 왔는지 말한다.

    `condition_item` 을 조건의 `materials` 에 넣고 `apply_to` 에 바디 이름(`recipe_bodies`,
    단품이면 `["전체"]`)을 적는다. **바디 하나에 물성 하나**다. 실험계획에서 재료를 훑을
    후보라면 `apply_to: []`(담아만 둔다)로 넣고 재료 인자의 `values` 에 그 이름 · 번호를
    쓴다."""
    row = await _get(ctx, f"/api/materials/{_seg(code_or_id)}", {"source": source})
    if not isinstance(row, dict) or "error" in row:
        return row
    return {
        "material": {key: value for key, value in row.items() if key != "payload"},
        "condition_item": _condition_item(row),
        "origin": _material_origin(sources={str(row.get("source") or "")}),
    }


@mcp.tool()
async def condition_material_status(ctx: Context) -> Any:
    """재료를 **어디서** 가져오나 — MatNexus 에 닿나, 올려 둔 사본(카탈로그)은 몇 건이고 언제
    받은 것인가. `condition_material_search` 가 사본(`copy: true`)으로만 오거나 비면 이것으로
    까닭을 본다(주소 · 토큰이 비었나, 막혔나)."""
    return await _get(ctx, "/api/materials/status")


@mcp.tool()
async def condition_material_decks(
    ctx: Context, material_id: str, source: str = "registered"
) -> Any:
    """이 재료로 낼 수 있는 **솔버 덱 형식**(`ansys` · `nastran` · `dyna_elastic` …)과 못 내는
    까닭. `set_conditions` 의 `materials[].deck_formats` 에 담을 값을 여기서 고른다 — 기본은
    안 담는다(덱은 솔버를 고르는 일이라 사람이 정한다). `material_id` 는 조건의
    `ref.material_id`, `source` 는 registered · literature."""
    return await _get(ctx, f"/api/materials/{_seg(material_id)}/decks", {"source": source})


@mcp.tool()
async def doe_preview(
    ctx: Context,
    factors: list[dict[str, Any]],
    method: str = "factorial",
    samples: int = 20,
    seed: int = 1,
    constraints: list[str] | None = None,
    recipe: dict[str, Any] | None = None,
    table: list[dict[str, Any]] | None = None,
) -> Any:
    """**만들기 전에** 설계점이 몇 개인지 센다. 격자는 곱으로 늘어난다 —
    인자 넷에 5단계면 625개.

    인자 하나는 `{"name": "두께", "mode": "range", "start": 4, "end": 12, "steps": 5}` 또는
    `{"mode": "list", "values": [4, 8, 12]}` 또는 `{"mode": "fixed", "value": 6}`.

    `constraints` — 변수끼리의 조건(`["구멍_간격 > 2 * 구멍_지름", "두께 <= 높이 / 2"]`).
    어긴 조합은 만들지 않는다. 식이 인자 아닌 치수를 부르면 `recipe` 도 준다. 답의
    `rejected` · `hits`(제약마다 걸린 수) · `shortfall`(LHS 가 못 채운 수)로 제약이 얼마나
    좁은지 본다. 표는 앞 20줄만 준다."""
    got = await _post(
        ctx,
        "/api/doe/preview",
        {
            "factors": factors,
            "method": method,
            "samples": samples,
            "seed": seed,
            "constraints": constraints or [],
            **({"recipe": recipe} if recipe is not None else {}),
            **({"table": table} if table is not None else {}),
        },
    )
    if isinstance(got, dict) and isinstance(got.get("points"), list):
        got["points"] = got["points"][:20]
        got.pop("rejected_points", None)
    return got


@mcp.tool()
async def doe_probe(
    ctx: Context,
    recipe: dict[str, Any],
    factors: list[dict[str, Any]],
    constraints: list[str] | None = None,
    work_id: str | None = None,
    conditions: dict[str, Any] | None = None,
    checks: dict[str, Any] | None = None,
    method: str = "factorial",
    table: list[dict[str, Any]] | None = None,
    measures: list[dict[str, Any]] | None = None,
) -> Any:
    """**만들기 전에 끝 점 몇 개만 먼저 만들어 본다** — 중심, 전체 최소 · 전체 최대, 변수마다
    혼자 최소 · 최대. 파일은 안 쓴다.

    `doe_create` 로 200점을 다 돌린 뒤에 「절반이 깨졌다」 를 알지 말고, 범위를 정했으면 이것을
    먼저 불러라. 점마다 `status`(ok · failed · skipped) · `error` · `unresolved`(못 찾은 선택
    그룹) · `drift`(예측 자리에서 벗어난 그룹 — 딴 면을 집었을 수 있다) · `interference` ·
    `solids` · `ms`. `mean_ms` 에 설계점 수를 곱하면 대략의 전체 시간이다.

    조건은 `work_id` 작업의 현재 것(만들 때와 같다) — 대상 작업이 없으면 `conditions` 로 준다.
    `constraints` 를 어긴 끝 점은 만들지 않고 건너뛴다(실제 DOE 에도 없다).
    점마다 `quality` — 형상 점검(최소 벽 두께 · 짧은 모서리 · 좁은 면 · 바디 수)과 기준보다
    작은 것의 `warnings`. 기준은 `checks`(`doe_create` 와 같다)."""
    return await _post(
        ctx,
        "/api/doe/probe",
        {
            "recipe": recipe,
            "factors": factors,
            "constraints": constraints or [],
            "checks": checks,
            "method": method,
            **({"table": table} if table is not None else {}),
            "measures": measures or [],
            "work_id": work_id,
            **({"conditions": conditions} if conditions is not None else {}),
        },
        timeout=180,
    )


@mcp.tool()
async def doe_create(
    ctx: Context,
    name: str,
    recipe: dict[str, Any],
    factors: list[dict[str, Any]],
    description: str = "",
    method: str = "factorial",
    samples: int = 20,
    seed: int = 1,
    work_id: str | None = None,
    idempotency_key: str = "",
    on_behalf_of: str = "",
    conditions: dict[str, Any] | None = None,
    constraints: list[str] | None = None,
    checks: dict[str, Any] | None = None,
    table: list[dict[str, Any]] | None = None,
    measures: list[dict[str, Any]] | None = None,
    outputs: list[str] | None = None,
) -> Any:
    """치수를 훑어 **형상 여러 벌**을 만든다 — 점마다 STEP 을 서버 보관 폴더에 쓴다.

    **걸고 바로 돌아온다.** 끝까지 기다렸다가 공유 폴더로 내보내는 것까지 한 번에
    하려면 `doe_run` 을 써라 — 네가 폴링 루프를 만들 이유가 없다.

    `idempotency_key` 를 주면 **두 번 불러도 한 벌**이다. 재시도할 생각이면 늘 줘라 — 망이
    끊겨 답을 못 받았을 뿐인데 다시 걸면 스터디 둘 · 폴더 둘이 생기고, 해석 쪽은 어느 것이
    진짜인지 모른다.

    **`on_behalf_of` 를 꼭 줘라**(그 사람의 계정 · 이메일). 네 토큰은 서비스 계정이라, 안
    주면 이 DOE 가 서비스 계정 것으로만 남아 **정작 사람이 제 활동에서 못 찾는다.** 소유자는
    그 사람이 되고 네가 돌렸다는 사실은 따로 남는다.

    인자로 쓴 치수만 바뀐다. **연결부처럼 고정돼야 하는 자리는 그 치수를 쓰지 않으면 된다.**
    인자마다 `resolution`(가공 단위, 기본 0.1 mm)으로 값을 맞춘다 —
    0.333 같은 치수는 안 나온다.
    LHS 는 `seed` 를 적어 두면 같은 표를 다시 만든다 — 해석 결과와 형상을 잇는 열쇠다.
    `method` 는 `factorial`(격자) · `lhs` · `sobol`(수열 — 나중에 `doe_extend` 로 이어 뽑으면
    빈 곳을 메운다, 표본 수는 2의 거듭제곱이 고르다) · `oat`(하나씩 바꾸기 — 중요한 변수
    고르기) · `ccd`(중심 합성, 면 중심 — 응답면) · `bbd`(Box-Behnken, 수 변수 셋 이상 — 모두
    끝인 모서리를 안 만든다) · `table`(직접 준 표).
    먼저 `doe_preview` 로 개수를 확인하고 부른다(한 번에 만드는 상한은 관리자가 서버 설정
    화면에서 정한다, 기본 200 — preview 의 `max`). 표에는 바꾼 변수와 파일 이름만 적힌다 —
    질량 · 크기는 계산하지 않는다(필요하면 `recipe_geometry` 로 따로).
    **해석 조건** — `conditions` 를 **안 주면 `work_id` 작업의 현재 버전 조건**이 실린다
    (`set_conditions` 로 저장한 그것). 조건 없이 형상만 훑으려면 `{}` 를 준다.

    **재료도 훑는다** — 인자에 `{"name": "블록 재료", "mode": "material", "bodies": ["블록"],
    "values": ["SECC", "AL5052"]}`. 후보는 조건의 `materials` 에 **먼저 담아 둔 것**(이름 ·
    번호 M-…)이어야 하고(`condition_material_get` 의 `condition_item` 을 `apply_to: []` 로
    담는다),
    바디는 `recipe_bodies` 의 이름(단품이면 「전체」). 형상은 그대로라 한 벌을 나눠 쓴다.
    **조건의 고르는 칸**: `{"mode": "choice", "target": {"group": "contacts",
    "item": "블록-판", "field": "type"}, "values": ["bonded", "frictional"]}` — 종류 · 선택
    그룹 · 켬끔 · 자유(null) ↔ 고정(0) · 하중의 축(`"field": "direction"`, `["x", "y", "z"]` —
    점마다 한 축으로 가진) 등. **물성 배율**: `{"mode": "scale", "bodies":
    ["블록"], "property": "탄성계수", "values": [0.9, 1.1]}`. 숫자 칸(하중 크기 …)은 도면
    변수를 조건에 `=변수` 로 적어 훑는다.
    **제약식** `constraints`(`["구멍_간격 > 2 * 구멍_지름"]`) — 어긴 조합은 만들지 않는다.
    `doe_preview` 에 같은 것을 주고 몇 개가 걸리는지 먼저 본다.
    **형상 점검** — 점마다 최소 벽 두께 · 짧은 모서리 · 좁은 면 · 바디 수 · 바디끼리 겹침과
    작은 틈(그 자리)을 재서 기준보다 작으면 표의 `warnings` 에 적는다(메시가 막힐 점). 기준은
    `checks`(mm, 바꿀 것만: `{"min_wall": 0.3}`; 기본은 핸드폰 부품 규모 — min_wall 0.1 ·
    short_edge 0.01 · narrow_face 0.01 · contact_gap 0.001, `{"enabled": false}` 면 끈다).
    범위를 정했으면 먼저 `doe_probe` 로 끝 점을 만들어 본다.
    **표를 직접 준다** — `method="table"`, `table=[{"두께": 4, "길이": 80}, …]`. 해석 쪽
    최적화기가 고른 점 · 사람이 짠 표를 **값 그대로**(가공 단위로 안 맞춘다) 줄 순서대로
    만든다(설계점 번호 = 줄 번호). 표에 있는 변수는 `factors` 에 없어도 된다 — 재료 · 고르기 ·
    배율 인자만 `factors` 로 후보를 정의하고 표에 그 값을 적는다.
    **측정값** `measures` — 점마다 형상에서 바로 나오는 값을 표의 열로(해석 쪽이 목표 ·
    제약으로 쓴다): `{"name": "부피", "kind": "volume"}` · `area` · `{"kind": "size",
    "axis": "z"}`(`body` 로 바디 하나만) · `{"kind": "region_area", "region": "고정면"}` ·
    `{"kind": "distance", "a": "구멍1", "b": "구멍2"}` · `{"kind": "expr", "expr":
    "부피 * 7.85e-6"}`(도면 변수와 앞의 측정값). 질량은 식으로 — 밀도를 우리가 곱하지
    않는다.
    **더 내보낼 것** `outputs` — `["midsurface"]` 면 점마다 중간면 STEP(`<형상>_mid.step`,
    셸 요소 해석용)도. 표의 `mid_file` · 점 파일의 `midsurface`(판마다 두께)가 가리킨다. 판이
    아닌 점은 실패가 아니라 `warnings` 에 까닭."""
    made = await _post(
        ctx,
        "/api/doe",
        {
            "name": name,
            "description": description,
            "recipe": recipe,
            "factors": factors,
            "method": method,
            "samples": samples,
            "seed": seed,
            "work_id": work_id,
            "idempotency_key": idempotency_key,
            "on_behalf_of": on_behalf_of,
            "constraints": constraints or [],
            "checks": checks,
            **({"table": table} if table is not None else {}),
            "measures": measures or [],
            "outputs": outputs or [],
            # 안 주면 **보내지 않는다** — 서버가 작업의 현재 조건을 싣는다(`{}` 와 다르다).
            **({"conditions": conditions} if conditions is not None else {}),
        },
    )
    return await _linked(made, "doe")


@mcp.tool()
async def doe_run(
    ctx: Context,
    name: str,
    recipe: dict[str, Any],
    factors: list[dict[str, Any]],
    idempotency_key: str,
    description: str = "",
    method: str = "factorial",
    samples: int = 20,
    seed: int = 1,
    work_id: str | None = None,
    on_behalf_of: str = "",
    export: bool = True,
    wait_seconds: int = 300,
    conditions: dict[str, Any] | None = None,
    constraints: list[str] | None = None,
    checks: dict[str, Any] | None = None,
    table: list[dict[str, Any]] | None = None,
    measures: list[dict[str, Any]] | None = None,
    outputs: list[str] | None = None,
) -> Any:
    """**한 번 부르면 폴더까지** — 만들고 · 기다리고 · 공유 폴더로 내보낸다.

    지휘하는 쪽(오케스트레이터)이 쓸 자리다. 이것 하나로 다음 단계(해석 걸기)로 갈 수 있다 —
    `doe_create` 는 걸고 바로 돌아오므로 네가 폴링 루프를 만들어야 한다.

    **`idempotency_key` 는 필수다.** 이 도구는 오래 기다리므로 중간에 끊길 수 있고, 그때
    다시 부르는 것이 정상이다. 열쇠가 같으면 이미 만든 것을 이어서 본다 — 없으면 끊길
    때마다 스터디가 하나씩 는다.

    답: `folder`(해석이 여는 경로 — 아직 못 내보냈으면 None) · `points` · `done` ·
    `failed` · `job`. **안 끝나도 답은 온다**(`wait_seconds` 가 다 되면 그때 상태로). 그
    경우 내보내지 않으니 — 만들다 만 폴더를 해석이 읽으면 안 된다 — `doe_status` 로 끝을 보고
    `doe_export` 를 부른다.

    **`on_behalf_of` 를 꼭 줘라**(그 사람의 계정 · 이메일) — 안 주면 사람이 제 활동에서 이
    DOE 를 못 찾는다. `export=false` 면 만들기만 한다(조건만 바꿔 가며 쌓아 둘 때).
    **해석 조건** — `conditions` 를 **안 주면 `work_id` 작업의 현재 버전 조건**이 실린다
    (`set_conditions` 로 저장한 그것). 조건 없이 형상만 훑으려면 `{}` 를 준다.

    **재료도 훑는다** — 인자에 `{"name": "블록 재료", "mode": "material", "bodies": ["블록"],
    "values": ["SECC", "AL5052"]}`. 후보는 조건의 `materials` 에 **먼저 담아 둔 것**(이름 ·
    번호 M-…)이어야 하고(`condition_material_get` 의 `condition_item` 을 `apply_to: []` 로
    담는다),
    바디는 `recipe_bodies` 의 이름(단품이면 「전체」). 형상은 그대로라 한 벌을 나눠 쓴다.
    **조건의 고르는 칸**: `{"mode": "choice", "target": {"group": "contacts",
    "item": "블록-판", "field": "type"}, "values": ["bonded", "frictional"]}` — 종류 · 선택
    그룹 · 켬끔 · 자유(null) ↔ 고정(0) · 하중의 축(`"field": "direction"`, `["x", "y", "z"]` —
    점마다 한 축으로 가진) 등. **물성 배율**: `{"mode": "scale", "bodies":
    ["블록"], "property": "탄성계수", "values": [0.9, 1.1]}`. 숫자 칸(하중 크기 …)은 도면
    변수를 조건에 `=변수` 로 적어 훑는다.
    **제약식** `constraints` — 어긴 조합은 만들지 않는다(`doe_create` 와 같다).
    **중간면** `outputs=["midsurface"]` — 셸 요소로 풀 판이면 점마다 중간면 STEP 도.
    """
    got = await _post(
        ctx,
        "/api/doe/run",
        {
            "name": name,
            "description": description,
            "recipe": recipe,
            "factors": factors,
            "method": method,
            "samples": samples,
            "seed": seed,
            "work_id": work_id,
            "idempotency_key": idempotency_key,
            "on_behalf_of": on_behalf_of,
            "constraints": constraints or [],
            "checks": checks,
            **({"table": table} if table is not None else {}),
            "measures": measures or [],
            "outputs": outputs or [],
            # 안 주면 **보내지 않는다** — 서버가 작업의 현재 조건을 싣는다(`{}` 와 다르다).
            **({"conditions": conditions} if conditions is not None else {}),
        },
        # 서버가 `wait_seconds` 동안 붙잡는다 — 그보다 먼저 끊으면 답을 못 받는다.
        timeout=wait_seconds + 60,
        params={"wait_seconds": wait_seconds, "export": "true" if export else "false"},
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    return await _linked(
        {
            "study_id": got["id"],
            "name": got["name"],
            "owner": got.get("owner_name"),
            "folder": got["export_dir_windows"] or None,
            "files_ready": got.get("local_ready", True),
            "points": got["point_count"],
            "done": got["done"],
            "failed": got["failed"],
            "job": _slim_job(got.get("job")),
            **_bare_parts(got.get("points")),
        },
        "doe",
        got["id"],
    )


#: 재료가 빈 파트를 사람에게 말할 때 — 해석 쪽은 그 점을 걸지 않는다.
_BARE_HINT = (
    "해석 제외가 아닌데 재료가 없는 파트가 있습니다 — 해석 쪽(SimEngBay)은 이 점을 걸지 "
    "않습니다. set_conditions 로 재료를 붙이거나(지그는 기본 강재가 붙어 있었다면 그 줄을 "
    "지우지 말 것) 그 파트를 해석에서 빼고 다시 내보내십시오."
)


def _bare_parts(points: Any) -> dict[str, Any]:
    """점들의 「재료가 없는 파트」 를 모은다 — 있으면 이름과 할 일을, 없으면 아무것도."""
    bare = sorted({name for one in points or [] for name in (one.get("unmaterialed") or [])})
    return {"unmaterialed": bare, "unmaterialed_hint": _BARE_HINT} if bare else {}


@mcp.tool()
async def doe_status(ctx: Context, study_id: str) -> Any:
    """**진행만** — 끝났나 · 몇 점 됐나 · 폴더는 어디인가. 설계점 표는 안 준다.

    `doe_points` 는 설계점 200줄을 통째로 준다. 「끝났나」 만 보려고 그것을 되풀이해 받지
    마라 — 여기는 세는 것만 한다.

    `files_ready` 가 거짓이면 보관 기한이 지나 파일이 치워진 것이다(`doe_rerun` — 재생성으로
    복원한다). `export_stale` 이 참이면 내보낸 뒤에 점을 더한 것이다(`doe_extend`) — 다
    만들어지면 `doe_export` 를 다시 불러야 해석이 새 점을 본다. `unmaterialed` 가 비어 있지
    않으면 해석 제외가 아닌데 재료가 없는 파트다 — 해석 쪽이 그 폴더를 걸지 않는다.
    """
    got = await _get(ctx, f"/api/doe/{_seg(study_id)}/status")
    if isinstance(got, dict) and got.get("unmaterialed"):
        got = {**got, "unmaterialed_hint": _BARE_HINT}
    return await _linked(got, "doe", study_id)


@mcp.tool()
async def doe_wait(ctx: Context, study_id: str, seconds: int = 30) -> Any:
    """끝날 때까지 **기다려 준다**(한 번에 최대 2분). 끝났든 시간이 다 됐든 지금 상태를 준다.

    `doe_run` 을 썼는데 시간 안에 안 끝났을 때 이어서 기다리는 자리다. `waited_out` 이 참이면
    아직 도는 중이니 다시 부르면 된다 — 1초마다 `doe_status` 를 두드리지 마라.
    """
    waited = await _post(
        ctx,
        f"/api/doe/{_seg(study_id)}/wait",
        None,
        timeout=seconds + 60,
        params={"seconds": seconds},
    )
    return await _linked(waited, "doe", study_id)


@mcp.tool()
async def doe_points(ctx: Context, study_id: str) -> Any:
    """만들어진 설계점 표 — 바꾼 변수 값 · STEP · **점 파일**(영역 · 풀린 조건) · 실패 사유,
    **공유 폴더 경로**(`folder`, 아직 안 내보냈으면 None — `doe_export` 로 내보낸다).

    해석 **결과는 여기 없다** — 이 플랫폼은 형상 · 영역 · 조건 · 설계점을 만들어 넘기고,
    결과와 설계점 고르기는 해석 플랫폼이 한다."""
    got = await _get(ctx, f"/api/doe/{_seg(study_id)}")
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "study_id": got["id"],
        "name": got["name"],
        "folder": got["export_dir_windows"] or None,
        "exported_at": got.get("exported_at"),
        # 보낸 뒤에 점을 더했다 — `doe_export` 를 다시 불러야 해석이 새 점을 본다.
        "export_stale": got.get("export_stale", False),
        # 만든 뒤 더한 묶음(방식 · 시드 · 번호 구간). 첫 묶음은 `method` · `seed` 가 말한다.
        "batches": [
            {k: one.get(k) for k in ("number", "method", "seed", "from", "to", "added")}
            for one in got.get("batches") or []
        ],
        # 서버 보관 폴더에 파일이 남아 있나. False 면 보관 기한이 지나 치워진 것이라
        # `doe_export` 가 막힌다 — `doe_rerun` 으로 먼저 되살린다.
        "files_ready": got.get("local_ready", True),
        "method": got["method"],
        "seed": got["seed"],
        "points_total": got["point_count"],
        "done": got["done"],
        "failed": got["failed"],
        "job": _slim_job(got.get("job")),
        **_bare_parts(got.get("points")),
        "points": [
            {
                "number": one["number"],
                "params": one["params"],
                "status": one["status"],
                "interference": one.get("interference"),
                "step_file": one["step_file"],
                "point_file": one.get("point_file"),
                # 형상 점검 경고 — 메시가 막힐 점(얇은 벽 · 짧은 모서리 · 좁은 면 · 바디 수) —
                # 와 재료가 빈 파트(해석 쪽이 이 점을 걸지 않는다).
                "warnings": [
                    *((one.get("quality") or {}).get("warnings") or []),
                    *(
                        [f"재료가 없는 파트: {', '.join(one['unmaterialed'])}"]
                        if one.get("unmaterialed")
                        else []
                    ),
                ],
                # 측정값 — 스터디가 정한 것(못 잰 것은 None).
                "measures": one.get("measures"),
                "error": one["error"],
            }
            for one in got.get("points", [])
        ],
    }


@mcp.tool()
async def doe_rerun(ctx: Context, study_id: str, only: str = "all") -> Any:
    """**재생성** — 스냅샷으로 설계점 파일(STEP · 점 파일)을 복원한다. 같은 스터디다.

    언제 부르나:

    - `doe_points` 의 `files_ready` 가 False 일 때. 보관 기한이 지나 파일이 치워진 것이고,
      그 상태로는 `doe_export` 가 막힌다. 이것을 먼저 부르고 끝나면 내보낸다.
    - 실패한 점을 한 번 더 해 볼 때 — `only="failed"`.

    **같은 재료로 같은 것이 나온다**(레시피 · 인자 · 시드 · 조건이 스냅샷으로 박혀 있다).
    범위를 고쳐 다시 돌리는 것은 이것이 아니다 — 그건 `doe_create` 로 새 스터디다.
    자동 파이프라인이 건 DOE 는 받지 않는다(409, DOE-32) — 이어 하려면 `doe_clone`.

    작업을 걸고 **바로** 돌아온다. 끝났는지는 `doe_points` 의 `job` 으로 본다."""
    if only not in ("all", "failed"):
        return {"error": "only 는 all 또는 failed 입니다."}
    got = await _post(ctx, f"/api/doe/{_seg(study_id)}/rerun", None, params={"only": only})
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "study_id": got["id"],
        "name": got["name"],
        "only": only,
        "points_total": got["point_count"],
        "job": _slim_job(got.get("job")),
    }


@mcp.tool()
async def doe_extend(
    ctx: Context,
    study_id: str,
    method: str = "lhs",
    samples: int = 10,
    seed: int | None = None,
    factors: list[dict[str, Any]] | None = None,
    table: list[dict[str, Any]] | None = None,
    idempotency_key: str = "",
    dry_run: bool = False,
) -> Any:
    """이미 만든 DOE 에 **설계점을 더한다** — 번호를 이어서, 같은 폴더에.

    첫 결과를 보고 관심 구간을 좁혀 더 뽑을 때. 새 DOE(`doe_create`)로 만들면 폴더 · 표가 둘로
    갈라진다. `factors` 에는 **범위를 바꿀 변수만**(`{"name": "두께", "mode": "range",
    "start": 6, "end": 8, "steps": 3}`) — 나머지는 첫 묶음 그대로이고, 없는 변수는 더할 수
    없다. 해석 쪽 최적화기가 고른 다음 점들이면 `method="table"`, `table=[{…}, …]`.
    `method="sobol"` 은 시드를 안 주면 **같은 수열을 이어** 뽑는다(앞의 점들과 함께 고르게).

    스터디의 제약식이 그대로 걸리고, 이미 있는 점과 값이 같은 줄은 뺀다(`skipped`). 재시도할
    생각이면 `idempotency_key` 를 줘라 — 같은 열쇠의 묶음이 있으면 더하지 않는다. `dry_run`
    이면 세기만 한다. 공유 폴더로 이미 내보냈으면 끝난 뒤 `doe_export` 를 다시 불러야 해석이
    새 점을 본다. 자동 파이프라인이 건 DOE 는 받지 않는다(409, DOE-32) — `doe_clone` 으로
    내 것을 만들어 더한다."""
    got = await _post(
        ctx,
        f"/api/doe/{_seg(study_id)}/extend",
        {
            "method": method,
            "samples": samples,
            "seed": seed,
            "factors": factors or [],
            **({"table": table} if table is not None else {}),
            "idempotency_key": idempotency_key,
        },
        params={"dry_run": "true"} if dry_run else None,
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    study = got.get("study") or {}
    return {
        "batch": got.get("batch"),
        "points_total": study.get("point_count"),
        "job": _slim_job(study.get("job")),
    }


@mcp.tool()
async def doe_export(ctx: Context, study_id: str) -> Any:
    """만들어진 설계점(STEP · manifest.csv)을 **공유 폴더로 내보낸다** — 해석은 그때부터
    읽는다.

    만들기는 서버 보관 폴더에 먼저 하고, 다 끝난 뒤 내보낸다(반쪽짜리 표를 해석이 읽지 않게).
    다시 부르면 같은 폴더에 덮어쓴다. 답의 `folder` 가 해석 쪽이 여는 경로(F:\\…)다."""
    got = await _post(ctx, f"/api/doe/{_seg(study_id)}/export", None)
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "study_id": got["id"],
        "folder": got["export_dir_windows"],
        "exported_at": got["exported_at"],
    }


@mcp.tool()
async def doe_release(ctx: Context, study_id: str) -> Any:
    """해석이 **다 읽었다** — 공유 폴더를 먼저 치워도 된다고 알린다.

    「성공했다」 가 아니라 **「더 안 읽는다」** 는 뜻이다. 실패해서 다시 돌릴 생각이면 부르지
    마라 — 알린 폴더는 보관 기한을 기다리지 않고 치워진다.

    치워지는 것은 **공유 폴더의 사본뿐**이다. 레시피 · 설계점 · 조건은 남아서 `doe_export` 를
    다시 부르면 같은 폴더가 다시 선다.

    **SimEngBay 로 풀면 그쪽이 `jobs_create` 로 가져간 뒤에 부른다** — 가져올 때 STEP 을 자기
    작업 폴더로 복사하므로 그 뒤로는 공유 폴더가 필요 없다. 그 전에 부르면 SimEngBay 의
    `folder_find` 가 그 폴더를 못 찾는다(치워졌으면 `doe_export` 를 다시)."""
    return await _post(ctx, f"/api/doe/{_seg(study_id)}/release", None)


@mcp.tool()
async def doe_clone(ctx: Context, study_id: str, name: str | None = None) -> Any:
    """**다른 사람의 DOE 를 이어서 할 때** — 같은 설계점 · 해석 조건으로 **내 소유의 새 DOE**
    를 만든다(원본은 그대로). 형상은 다시 짓고, 끝나면 `doe_export` 로 내 이름으로 보낸다.

    남의 DOE 는 보기만 된다 — `doe_export` · `doe_extend` · `doe_rerun` 은 소유자만 한다.
    공개된 것은 `doe_studies(scope="all")` 로 찾는다. 점은 다시 뽑지 않고 값을 옮기므로, 나중에
    더한 묶음까지 번호와 값이 원본과 같다 — 두 결과를 점끼리 견줄 수 있다. 원본의 대상 작업이
    남의 것이면 잇지 않는다(스냅샷만)."""
    made = await _post(ctx, f"/api/doe/{_seg(study_id)}/clone", {"name": name})
    if not isinstance(made, dict) or "error" in made:
        return made
    return await _linked(
        {
            "study_id": made["id"],
            "name": made["name"],
            "cloned_from": made.get("cloned_from_id"),
            "points": made["point_count"],
            "job": _slim_job(made.get("job")),
        },
        "doe",
        made["id"],
    )


@mcp.tool()
async def doe_keep(ctx: Context, study_id: str, keep: bool = True) -> Any:
    """**영구보관** — 보관 기한이 지나도 **두 폴더를 다 남긴다.**

    공유 폴더(기본 30일)와 서버 보관 폴더(기본 180일) 모두에 걸린다 — 한쪽만 켜게 하면
    나머지가 조용히 사라지는 날이 온다. 기한은 기본값이고 이것이 예외다.

    「이건 남겨야 한다」 를 아는 사람(또는 너)이 켠다. 안 켜도 잃는 것은 파일뿐이고
    `doe_rerun`(재생성)이 복원하지만, 수천 점이면 그 시간이 아깝다."""
    flag = "true" if keep else "false"
    return await _post(ctx, f"/api/doe/{_seg(study_id)}/keep", None, params={"keep": flag})


@mcp.tool()
async def doe_visibility(ctx: Context, study_id: str, private: bool) -> Any:
    """**누가 보나** — 기본은 모두(`private=False`), `private=True` 면 나와 관리자만. DOE 는
    조직의 설계 이력이라 기본이 공개다(옆 사람이 같은 훑기를 다시 돌지 않게). 고치는 일
    (보내기 · 영구보관 · 지우기)은 공개와 무관하게 소유자 · 관리자뿐이다."""
    value = "private" if private else "read"
    got = await _post(
        ctx, f"/api/doe/{_seg(study_id)}/visibility", None, params={"value": value}
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    return {"study_id": got["id"], "name": got["name"], "visibility": got.get("visibility")}


@mcp.tool()
async def doe_studies(
    ctx: Context,
    work_id: str | None = None,
    limit: int = 20,
    scope: str = "mine",
    query: str = "",
    tag: str = "",
    tag_id: str | None = None,
) -> Any:
    """실험계획 목록 — 무엇을 언제 훑었나.

    `scope="mine"`(기본) 은 네 토큰의 계정 것, `"all"` 은 **공개된 것까지**. 다른 사용자가 이미
    같은 훑기를 돌았는지 보려면 `all` 로 찾아라 — 같은 것을 다시 도는 것이 가장 큰 낭비다.
    `query` 는 이름 · 설명 · **대상 작업 이름** · 작성자(낱말마다 AND), `tag` 는 대상 작업의
    태그 — 「브래킷 EMC 에 건 DOE 가 있나」 를 목록을 넘기지 않고 묻는다. `tag_id` 는 태그
    **객체**로 — 이름이 같은 다른 타입의 태그(고객사 A · 프로젝트 A)를 가른다
    (`list_tags(space="doe", typed=True)` 의 `object_id`)."""
    params: dict[str, Any] = {"limit": limit, "scope": scope}
    if work_id:
        params["work_id"] = work_id
    if query:
        params["q"] = query
    if tag:
        params["tag"] = tag
    if tag_id:
        params["tag_id"] = tag_id
    page = await _get(ctx, "/api/doe", params)
    if isinstance(page, dict) and "items" in page:
        return {"total": page["total"], "studies": page["items"]}
    return page


@mcp.tool()
async def work_geometry(ctx: Context, work_id: str, number: int | None = None) -> Any:
    """내 작업(제품)의 치수표와 레시피, 그리고 **STEP 작업물 id**.

    그 id 를 `{"op": "import_step", "file": "<id>"}` 에 넣으면 **제품 형상 자체를 지그 레시피
    안에 불러올 수 있다** — 제품을 여유만큼 키워(`offset`) 블록에서 빼면 곧 포켓이다."""
    base = f"/api/works/{_seg(work_id)}"
    path = base if number is None else f"{base}/versions/{number}"
    got = await _get(ctx, path)
    if not isinstance(got, dict) or "error" in got:
        return got
    version = got if number is not None else got.get("current")
    return await _with_geometry(ctx, version, {"work_id": work_id})


@mcp.tool()
async def part_geometry(ctx: Context, part_id: str, number: int | None = None) -> Any:
    """부품 카탈로그의 제품 — 치수표 · 레시피 · **STEP 작업물 id**.

    **지그 설계는 보통 여기서 시작한다**: 부품을 고르고 치수표를 읽어 받침 · 핀 · 클램프 자리를
    정한다. 자동 설계는 `copy_part_to_work` → `run_jig`, 손으로 그리려면 STEP 을 불러와
    (`import_step`) 빼고 더한다."""
    path = (
        f"/api/parts/{_seg(part_id)}"
        if number is None
        else f"/api/parts/{_seg(part_id)}/versions"
    )
    got = await _get(ctx, path)
    if not isinstance(got, dict) or "error" in got:
        return got
    version = got.get("current")
    if number is not None and isinstance(got, list):  # pragma: no cover - 방어
        version = next((v for v in got if v.get("number") == number), None)
    return await _with_geometry(ctx, version, {"part_id": part_id, "name": got.get("name")})


async def _with_geometry(ctx: Context, version: Any, head: dict[str, Any]) -> Any:
    """버전 하나를 레시피 · 치수표 · STEP id 로 묶는다."""
    if not isinstance(version, dict) or "recipe" not in version:
        return {**head, "error": "평가된 버전이 없습니다 — 먼저 저장하고 평가를 기다리세요."}
    geometry = await _post(ctx, "/api/cad/recipe/geometry", {"recipe": version["recipe"]})
    job = _slim_job(version.get("job"))
    artifacts = job.get("artifacts", []) if isinstance(job, dict) else []
    step = next((a["id"] for a in artifacts if a.get("kind") == "model_step"), None)
    return {
        **head,
        "number": version.get("number"),
        "recipe": version["recipe"],
        "geometry": geometry,
        "step_artifact_id": step,
        "how_to_use_step": (
            '{"op": "import_step", "file": "<step_artifact_id>"} 로 이 형상을 다른 레시피에서 '
            "불러온다 — 제품을 지그 안에 두고 빼는 방식."
        ),
    }


# --------------------------------------------------------------------------- #
# 내 작업
# --------------------------------------------------------------------------- #
@mcp.tool()
async def list_works(
    ctx: Context,
    limit: int = 50,
    folder: str | None = None,
    year: int | None = None,
    query: str = "",
    tag: str = "",
    kind: str = "",
    trashed: bool = False,
    owner: str = "",
    tag_id: str | None = None,
) -> Any:
    """사용자의 내 작업 목록(이름 · 종류 · 폴더 · 태그 · 현재 버전 · 지그 생성 횟수 ·
    등록 여부). `folder`(`고객A/2026` 같은 경로 — 그 아래까지, `""` 이면 폴더 없는 것만) ·
    `year`(생성 연도) · `query`(이름 · 설명 · 작성자) · `tag` · `kind`(part · jig ·
    assembly)로 거른다 — `tag_id` 는 태그 **객체**(`list_tags(typed=True)` · `tags_get` 의
    `object_id`)로, 이름이 같은 다른 타입의 태그를 가른다. `trashed` 면 휴지통. **시스템
    관리자만**: `owner="all"` 이면 모두의 작업, 사용자 id 면 그 사용자의 것(답에 `owner` 가
    붙는다) — 아니면 거절된다."""
    params: dict[str, Any] = {"limit": limit}
    if owner:
        params["owner"] = owner
    if folder is not None:
        params["folder"] = folder
        if folder == "":
            params["subfolders"] = "false"
    if year is not None:
        params["year"] = year
    for key, value in (("q", query), ("tag", tag), ("kind", kind), ("tag_id", tag_id)):
        if value:
            params[key] = value
    if trashed:
        params["trashed"] = "true"
    page = await _get(ctx, "/api/works", params)
    if isinstance(page, dict) and "items" in page:
        return {
            "total": page["total"],
            "works": [
                {
                    "work_id": w["id"],
                    "name": w["name"],
                    "kind": w.get("kind"),
                    "folder": w.get("folder", ""),
                    "tags": w.get("tags", []),
                    "description": w["description"],
                    "current_version": w["current_version"],
                    "jig_runs": w["jig_run_count"],
                    "promoted_part_id": w["promoted_part_id"],
                    "promoted_jig_id": w["promoted_jig_id"],
                    **({"owner": w.get("owner_name")} if owner else {}),
                }
                for w in page["items"]
            ],
        }
    return page


@mcp.tool()
async def search(ctx: Context, query: str, limit: int = 10) -> Any:
    """이름 · 설명 · **태그 · 작성자**로 **한꺼번에 검색한다** — 내 작업(부품 · 지그 ·
    조립) · 공용 부품 · 공용 지그 · 템플릿. 낱말마다 AND(「알루미늄 브래킷」 은 둘 다 든 것).
    사용자가 「센서 브래킷」 「진동」 처럼 말하면 목록을 다 훑지 말고 이것부터. 답의 id 를
    `work:<id>` · `part:<id>` · `jig:<id>` 로 다른 도구에 넘긴다. 형상으로 찾으려면
    `find_by_shape`, DOE 는 `doe_studies(query=…)`."""
    works, parts, jigs, templates = await asyncio.gather(
        _get(ctx, "/api/works", {"q": query, "limit": limit}),
        _get(ctx, "/api/parts", {"q": query, "limit": limit}),
        _get(ctx, "/api/jigs", {"q": query, "limit": limit}),
        _get(ctx, "/api/templates", {"q": query, "limit": limit}),
    )

    def rows(page: Any, kind: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
        if not isinstance(page, dict) or "items" not in page:
            return []
        return [{"kind": kind, **{f: one.get(f) for f in fields}} for one in page["items"]]

    return {
        "query": query,
        "works": rows(works, "work", ("id", "name", "kind", "current_version", "tags")),
        "parts": rows(parts, "part", ("id", "name", "current_version")),
        "jigs": rows(jigs, "jig", ("id", "name", "current_version", "part_name")),
        "templates": rows(templates, "template", ("id", "name", "mine")),
    }


@mcp.tool()
async def get_work(ctx: Context, work_id: str) -> Any:
    """작업 하나 — 현재 버전의 레시피와 평가 요약, 지그 옵션. 고칠 때는 이 레시피를 받아
    바꾼다."""
    work = await _get(ctx, f"/api/works/{_seg(work_id)}")
    if not isinstance(work, dict) or "error" in work:
        return work
    return await _linked(
        {
            "work_id": work["id"],
            "name": work["name"],
            "kind": work.get("kind"),
            "folder": work.get("folder", ""),
            "tags": work.get("tags", []),
            "description": work["description"],
            "current_version": work["current_version"],
            "current": _slim_version(work.get("current")),
            "jig_options": work.get("jig_options"),
            "jig_runs": work.get("jig_run_count"),
            "promoted_part_id": work.get("promoted_part_id"),
            "promoted_jig_id": work.get("promoted_jig_id"),
        },
        "works",
        work["id"],
    )


@mcp.tool()
async def list_versions(ctx: Context, work_id: str) -> Any:
    """작업의 버전 이력(번호 · 출처 · 메모 · 평가 상태). 레시피 본문은 `get_version` 으로."""
    versions = await _get(ctx, f"/api/works/{_seg(work_id)}/versions")
    if isinstance(versions, list):
        # **리스트를 그대로 돌려주지 않는다.** FastMCP 는 리스트를 항목마다 다른 content 로
        # 쪼개 클라이언트가 첫 항목만 JSON 으로 읽게 된다(실측). 늘 dict 하나로 감싼다.
        return {
            "versions": [
                {
                    "number": v["number"],
                    "source": v["source"],
                    "note": v["note"],
                    "status": (v.get("job") or {}).get("status"),
                    "promoted_part_version": v.get("promoted_part_version"),
                }
                for v in versions
            ]
        }
    return versions


@mcp.tool()
async def get_version(ctx: Context, work_id: str, number: int) -> Any:
    """특정 버전의 레시피와 평가 요약."""
    return _slim_version(
        await _get(ctx, f"/api/works/{_seg(work_id)}/versions/{_seg(number)}")
    )


@mcp.tool()
async def step_upload_prepare(
    ctx: Context, local_path: str, work_id: str | None = None, name: str | None = None
) -> Any:
    """STEP 파일로 **작업을 만들거나 새 버전을 올릴 curl 명령** — 파일 바이트는 모델을 거치지
    않는다.

    ⚠️ 파일을 읽어 base64 로 옮기거나 내용을 도구 인자에 넣지 않는다 — 1MB 가 수십만 토큰이다.
    이 도구는 한 번 쓰는 업로드 표(5분)를 받아 명령을 돌려줄 뿐이고, **파일은 당신의 셸이
    `curl` 로 직접** 올린다. 셸이 없는 클라이언트면 사람에게 화면(새 작업 › STEP 가져오기)에서
    올려 달라고 한다.

    - `local_path`: 셸에서 보이는 그 파일의 경로(.step · .stp) — 이 서버는 그 파일을 열지
      않는다.
    - `work_id` 를 비우면 **새 작업**(첫 버전이 `import_step`, 이름은 `name` 또는 파일 이름),
      주면 내 작업의 **새 버전**(주인 · 관리자). 그 위에 구멍 하나 더 같은 편집은 레시피로
      쌓인다(`patch_work`).
    - 돌아온 `curl` 을 그대로 한 번 실행한다. 응답은 작업(`id` · `current_version`)이고, 형상
      평가가 끝나면 `work_geometry` 로 치수를 본다. 실패하면 `{"error": ...}` 봉투가 온다.
    """
    filename = PureWindowsPath(local_path).name or "import.step"
    issued = await _post(
        ctx, "/api/works/step-tickets", {"filename": filename, "work_id": work_id}
    )
    if not isinstance(issued, dict) or "error" in issued:
        return issued
    url = issued.get("upload_url")
    if not url:
        origin = ontology._public_origin(ctx)
        if origin is None:
            return {
                "error": "이 MCP 에 들어온 주소를 알 수 없어 업로드 주소를 못 만듭니다 — "
                "운영자에게 `.env` 의 MCP_PUBLIC_URL 을 적어 달라고 하세요.",
            }
        url = f"{origin}{issued['upload_path']}"
    query = urlencode({"filename": filename, **({"name": name} if name else {})})
    command = (
        f"curl -sS -T {shlex.quote(local_path)} "
        f"-H 'X-Upload-Ticket: {issued['ticket']}' "
        f"'{url}?{query}'"
    )
    return {
        "curl": command,
        "work_id": work_id,
        "max_bytes": issued.get("max_bytes"),
        "expires_in_seconds": issued.get("expires_in_seconds"),
        "next": "셸에서 curl 을 그대로 한 번 실행합니다(5분 안). 응답 JSON 의 id 로 작업이 "
        "생겼는지(또는 새 버전이 붙었는지) 확인하고 사용자에게 알립니다. Windows PowerShell "
        "이면 curl.exe 로 부릅니다.",
    }


#: 조립(`kind="assembly"`)이 담는 노드 — 가져와 놓는 것, 묶음, 구속이 가리키는 기준.
_ASSEMBLY_OPS = frozenset({"component", "group", "datum_axis", "datum_plane"})


def _drawn_in_assembly(recipe: Any) -> list[str]:
    """레시피에서 **조립에 둘 것이 아닌** 노드의 id — 조립 안에서 바로 그린 형상."""
    nodes = recipe.get("nodes") if isinstance(recipe, dict) else None
    return [
        str(one.get("id"))
        for one in nodes or []
        if isinstance(one, dict) and one.get("op") not in _ASSEMBLY_OPS
    ]


def _assembly_warning(drawn: list[str]) -> str:
    """조립 안에 그린 것이 있으면 **막지 않고 말한다** — 저장은 이미 됐다.

    AI 가 로봇의 바퀴 · 덮개 · 상체를 조립 레시피 안에 바로 그린 일이 있었다. 화면의
    「구성」 은 가져온 것 하나만 보였고(시뮬레이션 조건은 파트 열), 그린 것은 화면에서
    옮기지도 고치지도 못한다."""
    shown = ", ".join(drawn[:6]) + (" …" if len(drawn) > 6 else "")
    return (
        f"조립 안에 직접 그린 노드가 {len(drawn)}개 있습니다({shown}). "
        "조립은 놓는 것입니다 — "
        '형상은 `create_work(kind="part")` 로 따로 그리고 `component`'
        '(`"source": "work:<id>"`)로 가져옵니다. 조립 안에 그린 것은 화면에서 옮기거나 '
        "고칠 수 없고, 원본이 없어 카탈로그에도 등록되지 않습니다. 사용자가 그대로 두기를 "
        "원하면 두고, 이 사실을 사용자에게 알립니다."
    )


async def _assembly_note(ctx: Context, work_id: str, recipe: Any) -> str | None:
    """저장한 레시피가 **조립 작업**에 그린 것을 섞었으면 경고 한 줄. 조립이 아니면 None.

    작업 종류를 묻는 GET 은 가져오기 · 묶음이 든 레시피에만 한다 — 부품 저장마다 묻지 않게."""
    drawn = _drawn_in_assembly(recipe)
    nodes = recipe.get("nodes") if isinstance(recipe, dict) else None
    placing = {"component", "group"}
    if not drawn or not any(
        isinstance(one, dict) and one.get("op") in placing for one in nodes or []
    ):
        return None
    work = await _get(ctx, f"/api/works/{_seg(work_id)}")
    if not isinstance(work, dict) or work.get("kind") != "assembly":
        return None
    return _assembly_warning(drawn)


@mcp.tool()
async def create_work(
    ctx: Context,
    name: str,
    recipe: dict[str, Any],
    description: str = "",
    note: str = "",
    kind: str = "part",
    jig_for_part_id: str | None = None,
    folder: str = "",
) -> Any:
    """새 작업을 만든다(첫 버전 = 이 레시피, 출처 "ai"). 평가가 끝날 때까지 기다려 요약을
    돌려준다. **`recipe_check` 를 통과한 레시피만 넣는다.** `folder` 는 「내 작업」 의 폴더
    경로(`고객A/2026` — 비우면 맨 위). 사용자가 쓰는 폴더는 `list_works` 의 `folder` 로 본다.

    `kind` 는 **무엇을 그렸나**다: `part`(제품 · 부품) 또는 `jig`(지그). 그리는 방법은 같고,
    종류가 **어느 카탈로그에 등록되는지**와 덤으로 쓰는 도구를 정한다(부품엔 지그 생성기,
    지그엔 잡는 부품). 지그를 그렸으면 `kind="jig"` 로 만들고 `jig_for_part_id` 로 어느 부품을
    잡는지 이어 둔다 — 등록할 때 그대로 따라간다.

    `kind="assembly"`(조립)는 **놓는 것**이다 — 노드는 `component`(다른 작업 · 공용 부품 ·
    지그를 가져옴)와 마지막 `group`, 구속이 가리키는 기준뿐이다. 새 형상이 필요하면 먼저
    `kind="part"` 로 따로 만들고 `work:<id>` 로 가져온다. 섞어 넣으면 저장은 되지만 답에
    `warning` 이 붙는다."""
    work = await _post(
        ctx,
        "/api/works",
        {
            "name": name,
            "description": description,
            "recipe": recipe,
            "source": "ai",
            "note": note or "AI 가 만듦",
            "kind": kind,
            "jig_for_part_id": jig_for_part_id,
            "folder": folder,
        },
    )
    if not isinstance(work, dict) or "error" in work:
        return work
    current = work.get("current") or {}
    evaluation = await _wait_job(ctx, current.get("job"))
    out: dict[str, Any] = {
        "work_id": work["id"],
        "name": work["name"],
        "version": current.get("number"),
        "evaluation": _slim_job(evaluation),
    }
    drawn = _drawn_in_assembly(recipe) if kind == "assembly" else []
    if drawn:
        out["warning"] = _assembly_warning(drawn)
    return await _linked(out, "works", work["id"])


@mcp.tool()
async def save_version(
    ctx: Context, work_id: str, recipe: dict[str, Any], note: str = ""
) -> Any:
    """작업에 **새 버전**을 저장한다(출처 "ai"). 옛 버전은 그대로 남고 사람이 화면에서 복원할
    수 있다. 평가가 끝날 때까지 기다려 요약을 돌려준다. `note` 에 무엇을 바꿨는지 한 줄
    적는다. 조립 작업에 그린 노드를 섞었으면 `warning` 이 붙는다(`create_work` 참고)."""
    version = await _post(
        ctx,
        f"/api/works/{_seg(work_id)}/versions",
        {"recipe": recipe, "source": "ai", "note": note or "AI 가 고침"},
    )
    if not isinstance(version, dict) or "error" in version:
        return version
    evaluation = await _wait_job(ctx, version.get("job"))
    out: dict[str, Any] = {
        "work_id": work_id,
        "version": version.get("number"),
        "evaluation": _slim_job(evaluation),
    }
    warning = await _assembly_note(ctx, work_id, recipe)
    if warning:
        out["warning"] = warning
    return await _linked(out, "works", work_id)


@mcp.tool()
async def restore_version(ctx: Context, work_id: str, number: int) -> Any:
    """옛 버전의 레시피로 새 버전을 만든다(복원)."""
    version = await _post(ctx, f"/api/works/{_seg(work_id)}/versions/{_seg(number)}/restore")
    if not isinstance(version, dict) or "error" in version:
        return version
    return await _linked(
        {"work_id": work_id, "version": version.get("number"), "restored_from": number},
        "works",
        work_id,
    )


# --------------------------------------------------------------------------- #
# 지그
# --------------------------------------------------------------------------- #
@mcp.tool()
async def jig_options(ctx: Context) -> Any:
    """지그 생성 옵션의 기본값(판 여유 · 받침 수 · 클램프 수 …). `run_jig` 에 일부만 넘겨도
    된다."""
    return await _get(ctx, "/api/works/jig-options")


@mcp.tool()
async def jig_preview(ctx: Context, source: str, options: dict[str, Any] | None = None) -> Any:
    """부품에서 지그를 **만들기 전에** 어떻게 놓이는지 본다 — 계획(받침 · 위치 핀/받침대 ·
    클램프 자리) · 간섭 · 부품 크기. 작업도 파일도 안 생긴다. 옵션을 바꿔 가며 몇 번 보고
    `run_jig` 로 만든다. 메시는 크니 돌려주지 않는다."""
    got = await _post(
        ctx, "/api/works/jig-from-part/preview", {"source": source, "options": options or {}}
    )
    if isinstance(got, dict) and "mesh" in got:
        return {k: v for k, v in got.items() if k != "mesh"}
    return got


@mcp.tool()
async def run_jig(
    ctx: Context,
    source: str,
    options: dict[str, Any] | None = None,
    name: str | None = None,
) -> Any:
    """부품에서 **지그 작업을 생성**한다. `source` 는 `work:<내 부품 작업 id>` 또는
    `part:<공용 부품 id>`. `options.kind` 가 형식이다(`jig_options` 로 기본값과 칸 이름):
    - `clamped`(기본) 판 · 받침 · 위치 핀 · 클램프 — 3-2-1 원칙의 고정구
    - `bolted` 부품의 수직 관통 구멍으로 볼트를 넣어 판에 조인다 — 진동 · 충격 시험
      (`bolt_max_count` · `bolt_head` hex|socket · `bolt_washer` · `bolt_spacer_height`)
    - `bending` 굽힘 — 긴 변으로 스팬(`bending_span_ratio` 또는 `bending_span`), 롤러 둘 +
      로딩 노즈(`bending_points` 4 면 노즈 둘, `bending_load_span`). **시험 규격을 고르면**
      (`bending_preset` — `list_test_presets` 의 id) 스팬 = 간격비 x 부품 두께, 롤러 · 노즈
      지름이 그 규격의 규칙을 따른다
    - `drop` 낙하 · 충격 자세 — `drop_orientation`(bottom|top|+x|-x|+y|-y|edge|corner) 이
      아래를 보게 놓고 바닥 · `drop_impactor`(none|ball|pen)
    먼저 `jig_preview` 로 계획 · 간섭을 보고 부른다.

    지그 작업이 새로 생기고(kind=jig, 잡는 부품이 이어진다), 결과가 **변수 있는 레시피**로 그
    첫 버전이 된 채로 돌아온다 — `판_두께` · `받침_높이` · `스팬` 같은 변수가 이미 있어
    `assemble_jig_on_part` → `doe_create` 로 바로 훑고, `patch_work` 로 받침을 옮기거나
    튜닝부를 붙인다.
    간섭이 있으면 `job.summary.interference.items` 와 계획의 notes 를 읽고 옵션을 고쳐 다시
    만든다(새 지그 작업이 또 생긴다 — 지난 것은 사용자가 내 작업에서 지운다)."""
    made = await _post(
        ctx,
        "/api/works/jig-from-part",
        {"source": source, "options": options or {}, "name": name},
    )
    if not isinstance(made, dict) or "error" in made:
        return made
    work_id = made["work"]["id"]
    job = await _wait_job(ctx, made["job"])
    out: dict[str, Any] = {
        "work_id": work_id,
        "name": made["work"]["name"],
        "job": _slim_job(job),
    }
    if isinstance(job, dict) and job.get("status") == "done":
        adopted = await _post(
            ctx, f"/api/works/{_seg(work_id)}/jig-runs/{_seg(job['id'])}/adopt", None
        )
        if isinstance(adopted, dict) and "number" in adopted:
            out["version"] = adopted["number"]
    return out


@mcp.tool()
async def assemble_jig_on_part(
    ctx: Context, part_source: str, jig_work_id: str, name: str | None = None
) -> Any:
    """부품과 지그를 **맞는 자리에** 놓은 **조립 작업**을 만든다 — 좌표 계산을 네가 안 한다.

    `part_source` 는 `work:<내 부품 작업 id>` 또는 `part:<공용 부품 id>`, `jig_work_id` 는 지그
    작업(kind=jig). 생성기(`run_jig`)로 만든 지그는 그 좌표계(부품 XY 중심이 원점, 판 윗면이
    z=0, 부품은 받침 높이만큼 뜸)로 정확히 놓고(`placement.mode="generated"`), 손으로 그린
    지그는 윗면에 얹어 어림한다(`"guessed"` — 사용자에게 확인을 받아라). 부품 높이는 변수
    `부품_높이` 로 들어가 있어 그대로 `doe_create(work_id=<조립>)` 로 훑을 수 있다. 다른 변수를
    심으려면 `get_work` → 레시피를 고쳐 `save_version`."""
    got = await _post(
        ctx,
        "/api/works/assemble",
        {"part_source": part_source, "jig_work_id": jig_work_id, "name": name},
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    work = got["work"]
    return {
        "work_id": work["id"],
        "name": work["name"],
        "kind": work["kind"],
        "version": work.get("current_version"),
        "placement": got["placement"],
        "recipe": (work.get("current") or {}).get("recipe"),
    }


@mcp.tool()
async def list_jig_runs(ctx: Context, work_id: str) -> Any:
    """지그 작업의 생성 기록(최근 것부터) — 계획 · 간섭 검사 결과를 되짚을 때."""
    runs = await _get(ctx, f"/api/works/{_seg(work_id)}/jig-runs")
    if isinstance(runs, list):
        return {
            "runs": [
                {
                    "job_id": r["id"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "interference_ok": (
                        (r.get("summary") or {}).get("interference") or {}
                    ).get("ok"),
                    "error": r.get("error"),
                }
                for r in runs
            ]
        }
    return runs


@mcp.tool()
async def get_job(ctx: Context, job_id: str) -> Any:
    """작업(평가 · 지그 생성) 하나의 상태와 요약."""
    return _slim_job(await _get(ctx, f"/api/jobs/{_seg(job_id)}"))


# --------------------------------------------------------------------------- #
# 승격 · 카탈로그
# --------------------------------------------------------------------------- #
@mcp.tool()
async def promote_part(
    ctx: Context,
    work_id: str,
    name: str | None = None,
    note: str = "",
    with_conditions: bool = True,
) -> Any:
    """현재 부품 버전을 **부품 카탈로그**에 등록한다(누구나 본다, 불변). **사용자가 시킬
    때만.** 해석 조건도 함께 올린다(`with_conditions`, 기본) — 사용자가 형상만 공개하라고 하면
    끈다."""
    made = await _post(
        ctx,
        f"/api/works/{_seg(work_id)}/promote/part",
        {"name": name, "note": note, "conditions": with_conditions},
    )
    return await _linked(
        made, "parts", made.get("part_id") if isinstance(made, dict) else None
    )


@mcp.tool()
async def promote_assembly(
    ctx: Context,
    work_id: str,
    name: str | None = None,
    note: str = "",
    with_conditions: bool = True,
    preview: bool = False,
    evaluate: bool = False,
) -> Any:
    """조립 작업의 현재 버전을 **공용 조립**으로 등록한다(부품 카탈로그의 `kind=assembly`,
    누구나 본다, 불변). **사용자가 시킬 때만.** 구성품 참조는 공용 것으로 바뀌어 실린다 —
    공용 부품 · 지그는 지금 버전으로 고정(`pin`), 이미 올린 내 작업은 그 버전(`reuse`), 공용에
    없는 내 구성품은 **함께 등록**(`register`). `preview=true` 면 등록하지 않고 구성품마다
    무엇이 일어나는지만 돌려준다 — 함께 등록될 것을 사용자에게 먼저 말한다.

    함께 등록할 구성품은 형상 평가가 끝나 있어야 한다 — `preview` 의 `evaluations` 가 끝나지
    않은 것(`missing` · `failed` · `queued` · `running`)이다. 비어 있지 않으면
    `evaluate=true` 로 평가를 걸고(등록하지 않는다), `preview` 로 빌 때까지 본 뒤 등록한다.
    `failed` 가 남으면 그 `error` 를 사용자에게 말한다."""
    if evaluate:
        return await _post(ctx, f"/api/works/{_seg(work_id)}/promote/assembly/evaluate", {})
    if preview:
        return await _get(ctx, f"/api/works/{_seg(work_id)}/promote/assembly")
    made = await _post(
        ctx,
        f"/api/works/{_seg(work_id)}/promote/assembly",
        {"name": name, "note": note, "conditions": with_conditions},
    )
    return await _linked(
        made, "parts", made.get("part_id") if isinstance(made, dict) else None
    )


@mcp.tool()
async def promote_jig_recipe(
    ctx: Context,
    work_id: str,
    name: str | None = None,
    note: str = "",
    part_id: str | None = None,
    with_conditions: bool = True,
) -> Any:
    """지그 작업의 현재 버전을 **지그 카탈로그**로. **사용자가 시킬 때만.**

    지그 작업은 두 길로 생긴다: (1) `run_jig` 가 부품에서 만들어 주는 것, (2) 사람 · AI 가 빈
    화면에서 **그리는** 것. 어느 쪽이든 등록하는 길은 이것 하나다. `part_id` 를 주면 어느
    부품의 지그인지 이어진다(생성한 것은 이미 이어져 있다). 해석 조건도 함께 올린다
    (`with_conditions`, 기본) — 사용자가 형상만 공개하라고 하면 끈다."""
    made = await _post(
        ctx,
        f"/api/works/{_seg(work_id)}/promote/jig-recipe",
        {"name": name, "note": note, "part_id": part_id, "conditions": with_conditions},
    )
    return await _linked(made, "jigs", made.get("jig_id") if isinstance(made, dict) else None)


@mcp.tool()
async def find_similar(
    ctx: Context,
    source: str | None = None,
    recipe: dict[str, Any] | None = None,
    where: list[str] | None = None,
    limit: int = 10,
) -> Any:
    """**유사 형상** — 이것과 유사한 형상이 이미 있나. `source`(`work:<id>` · `part:<id>` ·
    `jig:<id>` — 그 최신 버전) 또는 저장 전 `recipe` 하나를 준다. `where` 는 works · parts ·
    jigs 중(기본 셋 다), 작업은 네 것만.

    답의 줄마다 `score`(0 ~ 1), 성분별 유사도 `parts`(size · proportion · fill · holes · ops
    · solids), 사람 말 `why`(「크기 유사」 · 「구멍 동일」 · 「형상 비율 동일(크기 다름)」).
    **부품 줄에는 그 부품의 지그(`jigs`)가 붙는다** — 「이 제품에 맞는 지그가 있나」 는
    `source="part:<id>"`(또는 그 제품의 레시피)로 물어 유사 부품의 지그부터 본다. 새로 그리기
    전에 먼저 물어라. 치수 조건으로 거르려면 `find_by_shape`."""
    body: dict[str, Any] = {"limit": limit}
    if source:
        body["source"] = source
    if recipe is not None:
        body["recipe"] = recipe
    if where:
        body["where"] = where
    return await _post(ctx, "/api/search/similar", body)


#: 형상으로 찾을 곳 — 목록 주소와 `component` 의 source 접두.
_SHAPE_LISTS = {
    "works": ("/api/works", "work"),
    "parts": ("/api/parts", "part"),
    "jigs": ("/api/jigs", "jig"),
}


@mcp.tool()
async def find_by_shape(
    ctx: Context,
    where: str = "all",
    has: list[str] | None = None,
    thread: str = "",
    param: str = "",
    fits: str = "",
    volume_min: float | None = None,
    volume_max: float | None = None,
    hole: float | None = None,
    hole_tol: float = 0.1,
    holes: int | None = None,
    limit: int = 20,
) -> Any:
    """이름이 아니라 **형상으로** 찾는다 — 내 작업 · 부품 카탈로그 · 지그 카탈로그의 **최신
    버전**에서. 「이 제품에 맞는 기존 지그가 있나」 · 「M6 구멍 넷인 판이 있나」 를 먼저 묻는다
    — 새로 그리기 전에.

    - `where`: works · parts · jigs · all
    - `has`: 들어 있는 것 — hole · sheet_metal(판금 · 굽힘) · frame · fillet · chamfer ·
      pattern · fastener(볼트 · 너트 · 핀) · shell · sweep · revolve · assembly · step(가져온
      STEP), 또는 레시피 연산 이름. 여럿이면 다.
    - `thread`(M6) · `param`(변수 이름)
    - `fits`: 「이 상자 안에 드나」 `"100x60x30"`(방향 무관), 두 변이면 큰 두 변만(`"100x60"`)
    - `volume_min` · `volume_max`: 부피(mm³)
    - `hole`: 구멍 지름(± `hole_tol`), `holes`: 그 지름 구멍이 몇 개 이상(지름 없이 주면 모든
      구멍 수)

    답의 줄마다 `source`(조립의 `component` 에 그대로) · 크기(`size` · `dims`) · 부피 · 구멍
    (`holes` — 지름 `d` · 개수 `n` · 그중 관통) · 쓴 연산 · 나사 · 변수. 이 기능 전에 만든
    버전은 관리자가 서버 화면에서 「형상 색인 생성」 을 해야 잡힌다."""
    places = list(_SHAPE_LISTS) if where == "all" else [where]
    if any(one not in _SHAPE_LISTS for one in places):
        return {"error": f"where 는 {' · '.join(_SHAPE_LISTS)} · all 중 하나입니다"}
    params: dict[str, Any] = {"limit": limit}
    if has:
        params["has"] = has
    for key, value in (
        ("thread", thread),
        ("param", param),
        ("fits", fits),
        ("volume_min", volume_min),
        ("volume_max", volume_max),
        ("hole", hole),
        ("holes", holes),
    ):
        if value not in (None, ""):
            params[key] = value
    if hole is not None:
        params["hole_tol"] = hole_tol
    out: dict[str, Any] = {}
    for place in places:
        path, prefix = _SHAPE_LISTS[place]
        page = await _get(ctx, path, params)
        if not isinstance(page, dict) or "items" not in page:
            return page
        out[place] = {
            "total": page["total"],
            "items": [
                {
                    "source": f"{prefix}:{one['id']}",
                    "name": one["name"],
                    "folder": one.get("folder", ""),
                    "version": one.get("current_version"),
                    "shape": one.get("shape"),
                }
                for one in page["items"]
            ],
        }
    return out


@mcp.tool()
async def list_parts(
    ctx: Context,
    limit: int = 50,
    folder: str | None = None,
    query: str = "",
    tag: str = "",
    tag_id: str | None = None,
    linked_object: str | None = None,
    linked_relation: str = "",
    standard: str = "",
    kind: str = "part",
) -> Any:
    """부품 카탈로그(누구나 보는 것). 고치려면 `copy_part_to_work` 로 내 작업 공간에 복사한다.
    `kind` 는 `part`(기본) · `assembly`(공용 조립 — 복사하면 조립 작업이 된다) · `all`.
    `folder`(`고객A/2026` 같은 경로 — 그 아래까지) · `query`(이름 · 설명) · `tag`(이름) ·
    `tag_id`(태그 객체 — 같은 이름의 다른 타입을 가른다)로 거른다.
    `standard` 면 **규격 부품**만 — `any` 또는 종류(`support` 받침 · `pin` 위치 핀 · `clamp`
    토글 클램프). 각 부품의 `standard` 가 규격 사양(품번 · 쓰는 버전 · 치수), `folder` 가 놓인
    곳, `owner_id` 가 등록한 사용자(옮기기 · 고치기는 그 사용자 · 관리자).
    **기준정보로**: `linked_object`(SP 에서 받은 모델 같은 객체 — `object_resolve` 의 id)와
    이은 부품만, `linked_relation`(`ontology_links` 의 `relation`)으로 관계를 좁힌다."""
    params: dict[str, Any] = {"limit": limit, "kind": kind}
    if standard:
        params["standard"] = standard
    if folder is not None:
        params["folder"] = folder
    if query:
        params["q"] = query
    if tag:
        params["tag"] = tag
    if tag_id:
        params["tag_id"] = tag_id
    if linked_object:
        params["link_object"] = linked_object
        if linked_relation:
            params["link_relation"] = linked_relation
    page = await _get(ctx, "/api/parts", params)
    if isinstance(page, dict) and "items" in page:
        return {"total": page["total"], "parts": page["items"]}
    return page


@mcp.tool()
async def get_part(ctx: Context, part_id: str) -> Any:
    """부품 하나 — 현재 버전의 레시피 · **해석 조건**(등록할 때 함께 올렸으면) · 요약."""
    part = await _get(ctx, f"/api/parts/{_seg(part_id)}")
    if not isinstance(part, dict) or "error" in part:
        return part
    current = part.get("current") or {}
    return await _linked(
        {
            "part_id": part["id"],
            "name": part["name"],
            "description": part["description"],
            "current_version": part["current_version"],
            "jig_count": part.get("jig_count"),
            "standard": part.get("standard"),
            "recipe": current.get("recipe"),
            "conditions": current.get("conditions") or {},
            "evaluation": _slim_job(current.get("job")),
        },
        "parts",
        part["id"],
    )


@mcp.tool()
async def set_standard_part(
    ctx: Context, part_id: str, spec: dict[str, Any] | None = None
) -> Any:
    """**규격 사양**을 공용 부품에 붙이거나(`spec`) 뗀다(`spec` 없이) — **시스템 관리자만**,
    사용자가 시킬 때만. 지그 생성기가 요구에 맞는 규격품을 골라 놓고 부품표에 품번 · 수량을
    남긴다.

    `spec`: `kind`(`support` 받침 · `pin` 위치 핀 · `clamp` 토글 클램프) · `part_no`(품번) ·
    `version`(쓰는 버전 — 사내에서 그린 것) · `maker` · `preference`(작을수록 먼저), 그리고
    종류마다 —
    - 받침: `top_diameter` · `height`, 높이를 변수로 쓰면 `height_param` · `height_min` ·
      `height_max`
    - 핀: `diameter` · `length`, 길이를 변수로 쓰면 `length_param` · `length_min` ·
      `length_max`
    - 클램프: `reach` · `pad_height` · `pad_diameter` · `base_length` · `base_width`, 판에
      고정하는 나사를 적으면 `mount_thread`(`M5` …) · `mount_holes`(클램프 좌표 [[x, y], …],
      둘 다 함께, 베이스 안) — 생성기가 판에 그 탭 구멍을 내고 부품표에 볼트 수를 남긴다.
      `mount_thickness`(나사가 지나는 베이스 두께)를 더하면 볼트 길이까지 골라 `ISO 4762 M5x25`

    형상의 기준: 받침 · 핀은 바닥 중심이 원점이고 위가 +Z, 클램프는 베이스 바닥 중심이 원점이고
    팔이 +X 로 뻗어 누른 상태의 패드 중심이 (reach, 0, pad_height). 레시피로만 그린다(STEP
    가져오기 · 다른 도면 가져오기 없이). 어기면 `details.problems` 가 무엇을 고칠지 말한다."""
    if spec is None:
        return await _delete(ctx, f"/api/parts/{_seg(part_id)}/standard")
    return await _put(ctx, f"/api/parts/{_seg(part_id)}/standard", spec)


@mcp.tool()
async def export_standard_parts(ctx: Context, part_ids: list[str] | None = None) -> Any:
    """**규격 부품 묶음**을 만든다 — **시스템 관리자만**, 사용자가 시킬 때만. 고른 규격
    부품(`part_ids`, 비우면 전부)의 사양과 쓰는 버전의 레시피를 묶음 하나로 돌려준다. 다른
    서버(운영)에서 `import_standard_parts` 로 들인다. 사용자에게 파일로 건넬 때는 화면의
    「규격 부품 내보내기」 가 낫다(부품 목록에서 골라 JSON 파일로 받는다)."""
    return await _post(ctx, "/api/parts/standard/export", {"ids": part_ids or []})


@mcp.tool()
async def import_standard_parts(
    ctx: Context, bundle: dict[str, Any], dry_run: bool = True
) -> Any:
    """**규격 부품 묶음**을 이 서버의 카탈로그로 — **시스템 관리자만**. 품번으로 짝짓는다:
    없으면 새 부품(`create`), 형상이 다르면 새 버전(`version`), 사양만 다르면 사양만(`spec`),
    같으면 그대로(`same`), 사양 · 형상 기준을 어기면 건너뛴다(`skip`, `problems`).

    **기본은 미리 보기**(`dry_run=True`) — 아무것도 바꾸지 않고 항목마다 할 일만 돌려준다.
    사용자에게 보여 주고 확인받은 뒤 `dry_run=False` 로 다시 부른다."""
    flag = "true" if dry_run else "false"
    return await _post(ctx, "/api/parts/standard/import", bundle, params={"dry_run": flag})


@mcp.tool()
async def list_test_presets(ctx: Context, test: str = "") -> Any:
    """**시험 규격** — 공개 규격(ASTM · ISO · IEC, `origin=builtin`)과 사내 규격(`internal`)의
    프리셋. `test` 로 시험 종류를 거른다:

    - 시편을 그린다(`create_specimen_work`): `bending` 굽힘(숏빔 전단 포함) · `tensile` 인장
      (도그본 · 띠 · 구멍 띠) · `compressive` 압축(각기둥 · 원기둥 · 띠 · 구멍 띠) · `shear`
      V 노치 전단 · `lap` 접착 겹치기 이음 · `fastener` 체결부(핀 베어링 · 뽑힘)
    - 제품에 건다(`apply_product_test`): `force` 정하중 · `directed` 방향 하중(코드 당김 ·
      커넥터 렌칭) · `handle` 손잡이·벽걸이 · `crush` 압착 · `compression` 적층 압축 ·
      `pressure` 수압 · `torsion` 비틀림 · `acceleration` 등가 정적 가속도(충격 근사) ·
      `vibration` 정현파 진동 · `random` 랜덤 진동(가속도 PSD) · `modal` 고유진동수

    프리셋마다 시편 치수(`specimen`) 또는 시험 설정(`setup`), 해석 기본값(`analysis`),
    출처(`source`). `verified=false` 면 규격서와 아직 대조하지 않은 값이다 — 사용자에게
    그렇다고 말한다."""
    found = await _get(ctx, "/api/specimens/presets", {"test": test} if test else None)
    return {"presets": found} if isinstance(found, list) else found


@mcp.tool()
async def preview_specimen(
    ctx: Context,
    preset_id: str,
    length: float | None = None,
    width: float | None = None,
    thickness: float | None = None,
    dimensions: dict[str, float] | None = None,
    fixture: bool = True,
    conditions: bool = True,
) -> Any:
    """시험 규격으로 **만들지 않고 그려 본다** — 인자는 `create_specimen_work` 와 같다.

    풀린 치수(`values` — 지지 간격 · 처짐 · 반지름 …), 노트(지그에 붙인 기본 재료 · 규격과
    다른 점), 조건 요약(재료가 어디에 붙었나 · 구속 · 하중 · 해석 종류)을 준다. 마음에 들면
    같은 인자로 `create_specimen_work`."""
    got = await _post(
        ctx,
        "/api/specimens/build",
        {
            "preset_id": preset_id,
            "length": length,
            "width": width,
            "thickness": thickness,
            "dimensions": dimensions or {},
            "fixture": fixture,
            "conditions": conditions,
        },
    )
    if not isinstance(got, dict) or "error" in got:
        return got
    made = got.get("conditions") or {}
    return {
        "values": got.get("values") or {},
        "notes": got.get("notes") or [],
        "params": (got.get("recipe") or {}).get("params") or {},
        "nodes": len((got.get("recipe") or {}).get("nodes") or []),
        "conditions": {
            "materials": [
                {
                    "apply_to": one.get("apply_to"),
                    "name": (one.get("ref") or {}).get("name"),
                    "source": (one.get("ref") or {}).get("source"),
                }
                for one in made.get("materials") or []
            ],
            "constraints": [one.get("name") for one in made.get("constraints") or []],
            "loads": [one.get("name") for one in made.get("loads") or []],
            "contacts": [one.get("name") for one in made.get("contacts") or []],
            "analysis": (made.get("analysis") or {}).get("type"),
        }
        if made
        else None,
    }


@mcp.tool()
async def create_specimen_work(
    ctx: Context,
    preset_id: str,
    length: float | None = None,
    width: float | None = None,
    thickness: float | None = None,
    dimensions: dict[str, float] | None = None,
    fixture: bool = True,
    conditions: bool = True,
    name: str | None = None,
    folder: str = "",
) -> Any:
    """시험 규격으로 **내 작업**을 만든다 — 시편(치수는 비우면 프리셋 값), `fixture` 면 시험
    지그(굽힘: 지지 롤러 둘 + 로딩 노즈, 인장 · 전단 · 이음: 그립이 무는 자리를 면 나누기로),
    `conditions` 면 해석 조건(굽힘: 롤러 고정 · 노즈 원격 변위 · 마찰 접촉, 인장: 한쪽 그립
    고정 · 다른 쪽 X 당김, 전단: 한쪽 물림 고정 · 다른 쪽 Y 이동, 이음: 본드 접촉 + 그립)
    까지. `dimensions` 는 그 밖의 시편 치수(프리셋 `specimen` 의 칸 이름 → 값 — 인장의
    `gauge_width` · `radius`, 전단의 `notch_depth` 등). 치수가 레시피 변수라 바로
    `doe_create` 로 훑고, 조건이 설계점마다 따라간다. 시편의 **물성은 비어 있다(지그는 기본
    강재)** — `condition_material_search` 로 골라 `set_conditions` 로 붙인다(이음은 피착재와
    접착층 따로). 강체 지그(굽힘의 롤러 · 노즈, 핀 베어링의 핀)에는 일반 구조용 강(설치가
    MatNexus 재료로 바꿀 수 있다)이 붙어 있다 — 해석은 지그도 재료가 있어야 걸리므로
    `materials` 를 통째로 줄 때 그 줄을 지우지 않는다. 결과의 `notes` 는 그린 것의 설명(지그에
    붙인 재료 등)이라 사용자에게 전한다. 만들기 전에 보려면 `preview_specimen`."""
    body = {
        "preset_id": preset_id,
        "length": length,
        "width": width,
        "thickness": thickness,
        "dimensions": dimensions or {},
        "fixture": fixture,
        "conditions": conditions,
        "name": name,
        "folder": folder,
    }
    return await _post(ctx, "/api/specimens/works", body)


@mcp.tool()
async def apply_product_test(
    ctx: Context,
    preset_id: str,
    source: str,
    x: float | None = None,
    y: float | None = None,
    z: float | None = None,
    axis: str | None = None,
    faces: dict[str, list[dict[str, Any]]] | None = None,
    mass: float | None = None,
    direction: list[float] | None = None,
    name: str | None = None,
    folder: str = "",
) -> Any:
    """**제품에 시험 규격을 건다** — 정하중(`force`) · 방향 하중(`directed`) · 손잡이·
    벽걸이(`handle`) · 압착(`crush`) · 적층 압축(`compression`) · 수압(`pressure`) ·
    비틀림(`torsion`) · 등가 가속도(`acceleration`) · 정현파 진동(`vibration`) · 랜덤
    진동(`random`) · 고유진동수(`modal`). `source` 는 `work:<내 부품 작업 id>` 또는
    `part:<공용 부품 id>`. 제품 레시피를 그대로 쓴 **새 내 작업**이 생기고, 제품의 물성 ·
    접촉 · 파트별 설정은 그대로, 구속 · 하중 · 해석 설정은 시험의 것이 붙는다.

    기본 자리: 받침은 아랫면(-Z), 정하중은 윗면(+Z)의 (`x`, `y`)(비우면 가운데)를 원으로
    누르고, 압축 · 압착은 윗면 전체, 수압은 모든 면, 비틀림은 `axis`(비우면 가장 긴 축)의
    양 끝 면. 진동(정현파 · 랜덤) · 등가 가속도는 `axis`(비우면 z) 한 축 — 다른 축은 다시
    부른다.

    `faces` 로 면을 고른다 — `{"support": [...], "load": [...], "twist": [...]}`, 한 면은
    `{"point": [x, y, z], "normal": [nx, ny, nz], "kind": "plane"}`(면 위의 점 · 법선 ·
    종류 — `recipe_find` 의 답 `center` · `normal` · `kind` 를 그대로). support 는 고정
    면, load 는 하중 면(정하중 — 평면 하나, `z` 도 받는다 · 압착 — 평판, 반대쪽 끝 면이
    받침 · 수압 — 바깥 면만 · 방향 하중), twist 는 비트는 끝(비틀림). **손잡이·벽걸이는
    support, 방향 하중은 load 가 꼭 있어야 한다**. 방향 하중의 `direction`(`[x, y, z]`)은
    힘의 방향이자 모멘트의 축 — 비우면 고른 평면에서 바깥으로(당김), 곡면이면 꼭 준다.
    적층 압축은 `mass`(제품 무게 kg)가 꼭 있어야 한다. 시험 변수(`시험_하중` · `시험_X` ·
    `시험_가속도_g` · `시험_각도` · `시험_무게` …)가 레시피 변수라 `doe_create` 로 훑는다."""
    body = {
        "preset_id": preset_id,
        "source": source,
        "x": x,
        "y": y,
        "z": z,
        "axis": axis,
        "faces": faces or {},
        "mass": mass,
        "direction": direction,
        "name": name,
        "folder": folder,
    }
    return await _post(ctx, "/api/specimens/product-tests", body)


@mcp.tool()
async def save_test_preset(
    ctx: Context, preset: dict[str, Any], preset_id: str | None = None
) -> Any:
    """**사내 시험 규격**을 더하거나(`preset_id` 없이) 고친다 — **시스템 관리자만**, 사용자가
    시킬 때만. 모양은 `list_test_presets` 의 `preset` 그대로(공개 규격 하나를 받아 고쳐 쓰면
    된다 — `id` 는 서버가 정한다). 공개 규격은 고칠 수 없다. 값이 틀리면
    `details.problems` 가 어느 칸이 왜인지 말한다."""
    if preset_id:
        return await _put(ctx, f"/api/specimens/presets/{_seg(preset_id)}", {"preset": preset})
    return await _post(ctx, "/api/specimens/presets", {"preset": preset})


@mcp.tool()
async def delete_test_preset(ctx: Context, preset_id: str) -> Any:
    """사내 시험 규격을 지운다 — **시스템 관리자만**. 이미 만든 작업 · 지그는 그대로다."""
    return await _delete(ctx, f"/api/specimens/presets/{_seg(preset_id)}")


@mcp.tool()
async def copy_part_to_work(
    ctx: Context, part_id: str, name: str | None = None, with_conditions: bool = True
) -> Any:
    """부품의 레시피로 내 작업을 새로 만든다 — 다른 사용자의 부품을 고치는 유일한 길.

    부품에 해석 조건이 실려 있으면 **함께 옮긴다**(`with_conditions`, 기본). 같은 형상이라 선택
    그룹이 그대로 맞으므로, 복사한 작업으로 바로 `doe_run(work_id=…)` 을 부르면 그 조건으로
    내보낸다."""
    work = await _post(
        ctx,
        f"/api/parts/{_seg(part_id)}/copy-to-work",
        {"name": name, "conditions": with_conditions},
    )
    if not isinstance(work, dict) or "error" in work:
        return work
    current = work.get("current") or {}
    return await _linked(
        {
            "work_id": work["id"],
            "name": work["name"],
            "version": work["current_version"],
            "has_conditions": bool(current.get("conditions")),
        },
        "works",
        work["id"],
    )


@mcp.tool()
async def list_jigs(
    ctx: Context,
    part_id: str | None = None,
    limit: int = 50,
    folder: str | None = None,
    query: str = "",
    tag: str = "",
    tag_id: str | None = None,
    linked_object: str | None = None,
    linked_relation: str = "",
) -> Any:
    """지그 카탈로그. `part_id` 를 주면 그 부품의 지그만, `folder` 면 그 폴더(아래까지)만,
    `query`(이름 · 설명) · `tag`(이름) · `tag_id`(태그 객체)로도 거른다.
    **기준정보로**: `linked_object`(SP 에서 받은 모델 같은 객체 — `object_resolve` 의 id)와
    이은 지그만, `linked_relation`(`ontology_links` 의 `relation`)으로 관계를 좁힌다."""
    params: dict[str, Any] = {"limit": limit}
    if part_id:
        params["part_id"] = part_id
    if folder is not None:
        params["folder"] = folder
    if query:
        params["q"] = query
    if tag:
        params["tag"] = tag
    if tag_id:
        params["tag_id"] = tag_id
    if linked_object:
        params["link_object"] = linked_object
        if linked_relation:
            params["link_relation"] = linked_relation
    page = await _get(ctx, "/api/jigs", params)
    if isinstance(page, dict) and "items" in page:
        return {"total": page["total"], "jigs": page["items"]}
    return page


@mcp.tool()
async def get_jig(ctx: Context, jig_id: str) -> Any:
    """지그 하나 — 어느 부품 버전의 지그인지, 계획과 간섭 요약, **해석 조건**(등록할 때 함께
    올렸으면). 고치거나 그 지그로 DOE 를 돌리려면 `copy_jig_to_work` 로 내 작업에 복사한다
    (`has_recipe` 가 거짓이면 생성기로 만든 이전 버전이라 복사할 수 없다)."""
    jig = await _get(ctx, f"/api/jigs/{_seg(jig_id)}")
    if not isinstance(jig, dict) or "error" in jig:
        return jig
    current = jig.get("current") or {}
    return await _linked(
        {
            "jig_id": jig["id"],
            "name": jig["name"],
            "part_id": jig.get("part_id"),
            "part_name": jig.get("part_name"),
            "part_version": current.get("part_version"),
            "current_version": jig["current_version"],
            "options": current.get("options"),
            "summary": current.get("summary"),
            "conditions": current.get("conditions") or {},
            "has_recipe": bool(current.get("recipe")),
        },
        "jigs",
        jig["id"],
    )


@mcp.tool()
async def list_catalog_versions(ctx: Context, space: str, item_id: str) -> Any:
    """공용 부품(`space="parts"`) · 지그(`"jigs"`) 하나의 **버전 목록** — 번호 · 해석 조건이
    있나 · 평가 상태(새것부터). 등록한 버전은 고치지 않는다. 옛 버전의 형상은
    `part_geometry(number=…)`, 그 버전으로 고치려면 `copy_part_to_work(number=…)` ·
    `copy_jig_to_work`."""
    if space not in ("parts", "jigs"):
        return {"error": "space 는 parts · jigs 중 하나입니다."}
    rows = await _get(ctx, f"/api/{_seg(space)}/{_seg(item_id)}/versions")
    if not isinstance(rows, list):
        return rows
    return {
        "space": space,
        "id": item_id,
        "versions": [
            {
                "number": one["number"],
                "has_conditions": bool(one.get("conditions")),
                "evaluation": _slim_job(one.get("job")),
                **({"note": one["note"]} if one.get("note") else {}),
                **({"by": one["promoted_by_name"]} if one.get("promoted_by_name") else {}),
                **(
                    {"part_id": one["part_id"], "part_version": one.get("part_version")}
                    if one.get("part_id")
                    else {}
                ),
            }
            for one in rows
        ],
    }


@mcp.tool()
async def copy_jig_to_work(
    ctx: Context, jig_id: str, name: str | None = None, with_conditions: bool = True
) -> Any:
    """지그의 레시피로 내 작업(종류 지그)을 새로 만든다 — 다른 사용자의 지그를 고치거나 그
    지그로 DOE 를 돌리는 길(부품의 `copy_part_to_work` 와 같다). 잡는 부품이 이어지고, 해석
    조건이 실려 있으면 **함께 옮긴다**(`with_conditions`, 기본). 복사한 작업으로 바로
    `doe_run(work_id=…)`."""
    work = await _post(
        ctx,
        f"/api/jigs/{_seg(jig_id)}/copy-to-work",
        {"name": name, "conditions": with_conditions},
    )
    if not isinstance(work, dict) or "error" in work:
        return work
    current = work.get("current") or {}
    return await _linked(
        {
            "work_id": work["id"],
            "name": work["name"],
            "version": work["current_version"],
            "has_conditions": bool(current.get("conditions")),
        },
        "works",
        work["id"],
    )


# --------------------------------------------------------------------------- #
# 운영 — 멈추기 · 워커 상태.
# --------------------------------------------------------------------------- #
@mcp.tool()
async def cancel_job(ctx: Context, job_id: str) -> Any:
    """작업(부품 평가 · 지그 생성 · DOE)을 **멈춘다** — 대기 중이면 바로 취소, 도는 중이면
    지금 단계를 마치고 멈춘다(`cancel_requested_at` 이 차고, 끝나면 `status` 가 cancelled).
    건 사람 · 그 작업의 주인 · 관리자만. **사용자가 멈추라고 할 때만** 부른다.

    DOE 는 `doe_cancel` 이 낫다 — 만든 점과 표가 남고 `doe_rerun(only="failed")` 가 남은 점을
    잇는다."""
    job = await _post(ctx, f"/api/jobs/{_seg(job_id)}/cancel", {})
    if not isinstance(job, dict) or "error" in job:
        return job
    return {**_slim_job(job), "cancel_requested_at": job.get("cancel_requested_at")}


@mcp.tool()
async def doe_cancel(ctx: Context, study_id: str) -> Any:
    """DOE 생성을 **멈춘다** — 그때까지 만든 점과 표(`manifest.csv`)는 남고, 남은 점은
    pending 으로 둔다. 이어 만들려면 `doe_rerun(study_id, only="failed")`(안 만든 점 · 실패한
    점을 같은 값으로). 도는 중이면 지금 만드는 형상까지 마치고 멈추므로 `doe_status` 로 끝을
    본다. **사용자가 멈추라고 할 때만** 부른다."""
    got = await _post(ctx, f"/api/doe/{_seg(study_id)}/cancel", {})
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "study_id": got["id"],
        "done": got["done"],
        "points_total": got["point_count"],
        "job": _slim_job(got.get("job")),
    }


@mcp.tool()
async def worker_status(ctx: Context) -> Any:
    """워커가 살아 있나 · 무엇을 하나 · 줄이 얼마나 긴가(**관리자 토큰만**).

    `alive` 가 0 인데 `queue.queued` 가 있으면 작업이 영영 안 돈다 — 사용자에게 워커를 띄우라고
    말한다. 워커 `state`: idle · busy · stopping · stopped · lost(신호가 2분 넘게 끊김 — 잡고
    있던 작업은 되살아난다). 큰 DOE 를 걸기 전에 줄을 보고 걸리는 시간을 가늠할 때도 쓴다."""
    return await _get(ctx, "/api/server/workers")


# --------------------------------------------------------------------------- #
# 정리 — 폴더 · 꼬리표 · 이름. 사람이 목록 화면에서 하는 일.
# --------------------------------------------------------------------------- #
#: 폴더를 쓰는 공간 — 내 작업과 공용 셋. 경로는 `고객A/2026` 처럼 `/` 로 나눈다.
_SPACES = ("works", "parts", "jigs", "templates")


def _space(space: str) -> str | None:
    return None if space in _SPACES else f"space 는 {' · '.join(_SPACES)} 중 하나입니다."


@mcp.tool()
async def list_folders(ctx: Context, space: str = "works", scope: str = "all") -> Any:
    """폴더 나무 — 경로마다 **바로 그 폴더에** 있는 수(위 폴더도 빠짐없이, 맨 위는 `""`).

    `space`: `works`(내 작업 — 생성 연도별 수 `years` 도 준다) · `parts` · `jigs` · `templates`
    (`scope` = all · mine · shared). 폴더는 항목이 들고 있는 경로라, 비어 있는 폴더는 없다 —
    새 폴더는 항목을 그 경로로 옮기면 생긴다(`move_to_folder`)."""
    if problem := _space(space):
        return {"error": problem}
    folders = await _get(
        ctx, f"/api/{_seg(space)}/folders", {"scope": scope} if space == "templates" else None
    )
    if not isinstance(folders, list):
        return folders
    out: dict[str, Any] = {"space": space, "folders": folders}
    if space == "works":
        years = await _get(ctx, "/api/works/years")
        if isinstance(years, list):
            out["years"] = years
    return out


@mcp.tool()
async def move_to_folder(ctx: Context, space: str, ids: list[str], folder: str = "") -> Any:
    """항목 여럿을 한 폴더로 옮긴다 — `folder` 는 `고객A/2026` 같은 경로(없으면 생긴다, 비우면
    맨 위). `space` 는 `works` · `parts` · `jigs` · `templates`.

    공용 공간(부품 · 지그 · 템플릿)은 **등록한 사용자 · 관리자만** 옮긴다 — 하나라도 다른
    사용자의 것이면 아무것도 옮기지 않는다(그때는 오류를 그대로 사용자에게 전한다)."""
    if problem := _space(space):
        return {"error": problem}
    return await _post(ctx, f"/api/{_seg(space)}/move", {"ids": ids, "folder": folder})


@mcp.tool()
async def rename_folder(ctx: Context, space: str, path: str, to: str = "") -> Any:
    """폴더 이름 바꾸기 · 옮기기 — 하위 폴더와 그 안의 항목이 함께 간다. 이미 있는 경로면
    합쳐진다. **폴더 삭제는 위 폴더로 합치는 것이다**(`to` 를 위 폴더 경로로, 맨 위면 `""`)
    — 항목은 지우지 않는다.

    공용 공간에서 그 폴더(하위 포함)에 **다른 사용자의 것이 섞여 있으면 관리자만** 된다."""
    if problem := _space(space):
        return {"error": problem}
    return await _post(ctx, f"/api/{_seg(space)}/folders/rename", {"path": path, "to": to})


@mcp.tool()
async def list_tags(
    ctx: Context, space: str = "works", scope: str = "mine", typed: bool = False
) -> Any:
    """태그 **이름** 전부(많이 쓴 것부터) — `works` · `parts` · `jigs` · `templates` ·
    `doe`(대상 작업의 태그, `scope` = mine · all). 목록 도구의 `tag` 로 거를 때 쓸 이름을
    여기서 고른다. `typed` 면 **태그 객체**를 타입별로(`object_id` · 타입 · 붙은 수) — 목록
    도구의 `tag_id` 로 거르면 이름이 같은 다른 타입(고객사 A · 프로젝트 A)이 갈린다. 붙이고
    떼는 것은 `tag_add` · `tag_remove`."""
    if typed:
        target = {
            "works": "work",
            "parts": "part",
            "jigs": "jig",
            "templates": "template",
        }.get(space)
        if space == "doe":
            used = await _get(ctx, "/api/doe/tag-objects", {"scope": scope})
        elif target is None:
            return {"error": "typed 는 works · parts · jigs · templates · doe 에서만 됩니다."}
        else:
            used = await _get(ctx, f"/api/tags/used/{_seg(target)}")
        return {"space": space, "tags": used} if isinstance(used, list) else used
    if space == "doe":
        tags = await _get(ctx, "/api/doe/tags", {"scope": scope})
    elif problem := _space(space):
        return {"error": problem}
    else:
        tags = await _get(ctx, f"/api/{_seg(space)}/tags")
    return {"space": space, "tags": tags} if isinstance(tags, list) else tags


# --- 태그 — 온톨로지의 객체를 붙인다(ADR 0011) --------------------------------------

#: 태그가 붙는 것 — `kind` 값.
_TAG_KINDS = ("work", "part", "jig", "template")


def _tag_kind(kind: str) -> str | None:
    return None if kind in _TAG_KINDS else f"kind 는 {' · '.join(_TAG_KINDS)} 중 하나입니다."


@mcp.tool()
async def tag_types(ctx: Context) -> Any:
    """**태그로 고를 수 있는 타입** — 태그는 글자가 아니라 온톨로지의 객체다(ADR 0011).

    「일반 태그」(`cc_tag`)가 맨 앞이고, 타입을 안 고르면 거기다. `mode`: `pick`(있는 것에서
    고르기만) · `grow`(붙이는 사람 누구나 새 이름을 만든다). `can_create` 가 거짓이면 그
    타입에는 새 이름을 못 만든다 — `tag_candidates` 에서 고른다(`note` 가 까닭)."""
    return await _get(ctx, "/api/tags/types")


@mcp.tool()
async def tag_candidates(
    ctx: Context, type_slug: str = "cc_tag", query: str = "", limit: int = 20
) -> Any:
    """그 태그 타입에서 **고를 객체** — 이름에 `query` 가 든 것, 많이 쓴 것(`uses`)부터. 붙일
    때는 `tag_add(object_id=…)`. 같은 말이 이미 있으면 새로 만들지 말고 이것을 쓴다 — 태그는
    모두의 어휘라 「굽힘시험」 과 「굽힘 시험」 이 따로 생기면 묶음이 갈린다."""
    return await _get(
        ctx,
        f"/api/tags/types/{_seg(type_slug)}/objects",
        {"q": query, "limit": max(1, min(int(limit), 100))},
    )


@mcp.tool()
async def tags_get(ctx: Context, kind: str, id: str) -> Any:
    """작업(`kind="work"`) · 공용 부품(`part`) · 지그(`jig`) · 템플릿(`template`) 하나에 **붙은
    태그** — 객체 id · 이름 · 타입(붙인 순서). 작업은 주인 · 관리자만, 내 템플릿은 주인만 본다.
    태그 객체를 열면(`object_get`) 그 태그가 붙은 다른 것들이 「태그가 붙은 것」 으로
    보인다."""
    if problem := _tag_kind(kind):
        return {"error": problem}
    return await _get(ctx, f"/api/tags/{_seg(kind)}/{_seg(id)}")


@mcp.tool()
async def tag_add(
    ctx: Context,
    kind: str,
    id: str,
    object_id: str | None = None,
    type_slug: str | None = None,
    label: str | None = None,
) -> Any:
    """태그 하나를 **붙인다** — 붙은 태그 전부를 돌려준다(이미 붙어 있으면 그대로).

    - 고른 객체: `object_id`(`tag_candidates` 의 것).
    - 이름으로: `label` 과 `type_slug`(비우면 「일반 태그」). 그 타입에서 같은 이름 · 별칭을
      먼저 찾고, 없으면 만든다 — **「늘리기」 타입만**(`tag_types` 의 `can_create`). 고르기만
      하는 타입에 없는 이름이면 거절된다.
    - 붙이는 사람은 그 행을 고칠 수 있어야 한다 — 작업은 주인, 부품 · 지그 · 템플릿은 올린
      사람 · 관리자.
    - 작업의 태그를 이름 목록으로 통째로 바꾸려면 `update_work(tags=[…])`(새 이름은 「일반
      태그」 로)."""
    if problem := _tag_kind(kind):
        return {"error": problem}
    if not object_id and not (label or "").strip():
        return {"error": "object_id 또는 label 중 하나를 주십시오."}
    body = {"object_id": object_id, "type_slug": type_slug, "label": label}
    return await _post(
        ctx,
        f"/api/tags/{_seg(kind)}/{_seg(id)}",
        {k: v for k, v in body.items() if v is not None},
    )


@mcp.tool()
async def tag_remove(ctx: Context, kind: str, id: str, object_id: str) -> Any:
    """태그 하나를 **뗀다** — 객체는 남는다(다른 데 붙어 있을 수 있고, 어휘는 쌓이는 것이다).
    붙은 태그 전부를 돌려준다. `object_id` 는 `tags_get` 의 것."""
    if problem := _tag_kind(kind):
        return {"error": problem}
    return await _delete(ctx, f"/api/tags/{_seg(kind)}/{_seg(id)}/{_seg(object_id)}")


@mcp.tool()
async def tag_settings(
    ctx: Context, type_slug: str | None = None, mode: str | None = None
) -> Any:
    """(시스템 관리자) **어느 타입을 태그로 쓰나** — 인자 없이 부르면 목록, `type_slug` 와
    `mode` 를 주면 바꾼다. `mode`: `off`(태그로 안 씀) · `pick`(고르기) · `grow`(고르기 ·
    늘리기 — 붙이는 사람 누구나 그 타입에 전역 객체를 만든다). 「일반 태그」 는 끌 수 없고,
    끈 타입의 태그는 붙은 채 남는다. `note` 는 늘리기여도 만들 수 없는 까닭(입력 정책 · 허브
    관리 …)."""
    if type_slug is None and mode is None:
        return await _get(ctx, "/api/tags/settings")
    if not type_slug or not mode:
        return {"error": "바꾸려면 type_slug 와 mode 를 함께 주십시오."}
    return await _put(ctx, f"/api/tags/settings/{_seg(type_slug)}", {"mode": mode})


@mcp.tool()
async def tag_similar(ctx: Context) -> Any:
    """(시스템 관리자) **이름이 비슷한 태그 묶음** — 같은 타입 안에서 띄어쓰기 · 이음표 ·
    대소문자만 다른 것(「굽힘시험」 · 「굽힘 시험」 · 「굽힘-시험」). 묶음마다 `keep`(남길 것의
    추천 — 많이 쓴 것 → 식별자가 있는 것 → 먼저 만든 것)과 `members[]`(`object_id` · `label` ·
    `uses`). 합치기는 `tag_merge`. 규칙이 묶었어도 다른 말일 수 있다 — 사용자에게 보이고 고르게
    한다."""
    return await _get(ctx, "/api/tags/similar")


@mcp.tool()
async def tag_merge(ctx: Context, into: str, merge: list[str]) -> Any:
    """(시스템 관리자) 태그를 하나로 — `merge` 의 태그 객체들을 `into` 에 합치고 지운다
    (같은 타입끼리만, 한 번에 50개까지). 붙은 작업 · 부품 · 지그 · 템플릿이 `into` 로 옮겨
    가고(이미 둘 다 붙은 행은 한 겹으로), 지운 이름은 `into` 의 별칭이 되어 같은 표기로 다시
    붙여도 `into` 로 풀린다. **되돌리는 도구가 없다** — 사용자가 고른 것만 합친다. 답:
    `merged` · `moved`(옮긴 선) · `dropped`(겹쳐 버린 선)."""
    if not merge:
        return {"error": "합칠 태그(merge)를 하나 이상 주십시오."}
    return await _post(ctx, "/api/tags/merge", {"into": into, "merge": merge})


@mcp.tool()
async def update_work(
    ctx: Context,
    work_id: str,
    name: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    folder: str | None = None,
    kind: str | None = None,
    unit_system: str | None = None,
) -> Any:
    """작업의 **이름 · 설명 · 태그 · 폴더 · 종류 · 내보내기 단위계**를 고친다 — 준 것만.

    도면(레시피)은 여기서 안 바뀐다 — `save_version` · `patch_work`. `tags` 는 **전체를
    바꾼다**(빈 목록이면 다 뗀다 — 하나 더하려면 `get_work` 의 `tags` 에 붙여서 준다). 태그는
    온톨로지의 객체다 — 이름이 같은 것은 타입째 그대로 두고, 새 이름은 「일반 태그」 로 붙는다.
    `kind` 는 part · jig · assembly. `folder` 는 경로(비우면 맨 위)."""
    body = {
        key: value
        for key, value in (
            ("name", name),
            ("description", description),
            ("tags", tags),
            ("folder", folder),
            ("kind", kind),
            ("unit_system", unit_system),
        )
        if value is not None
    }
    if not body:
        return {
            "error": "바꿀 칸이 없습니다 — name · description · tags · folder · kind 중 하나를"
        }
    work = await _patch(ctx, f"/api/works/{_seg(work_id)}", body)
    if not isinstance(work, dict) or "error" in work:
        return work
    return {
        "work_id": work["id"],
        "name": work["name"],
        "kind": work.get("kind"),
        "folder": work.get("folder", ""),
        "tags": work.get("tags", []),
    }


@mcp.tool()
async def duplicate_work(
    ctx: Context, work_id: str, name: str | None = None, with_conditions: bool = False
) -> Any:
    """작업을 **현재 도면으로 복제**한다 — 종류 · 태그 · 폴더 · 잡는 부품 · 지그 옵션이
    따라가고 버전은 1 부터. 원본을 그대로 두고 변형을 그릴 때(「이 지그 복사해서 두께만」).

    `with_conditions` 면 **해석 조건도** 복사한다 — 같은 조건으로 변형을 훑을 때(DOE). 다른
    부품의 출발점으로 쓸 거면 끄고 둔다(옛 선택 그룹이 엉뚱한 면을 가리킬 수 있다). 사용자가
    어느 쪽인지 말하지 않았으면 물어본다."""
    query: dict[str, str] = {}
    if name:
        query["name"] = name
    if with_conditions:
        query["conditions"] = "true"
    work = await _post(ctx, f"/api/works/{_seg(work_id)}/duplicate", params=query or None)
    if not isinstance(work, dict) or "error" in work:
        return work
    return await _linked(
        {
            "work_id": work["id"],
            "name": work["name"],
            "folder": work.get("folder", ""),
            "with_conditions": with_conditions,
        },
        "works",
        work["id"],
    )


@mcp.tool()
async def delete_work(ctx: Context, work_id: str) -> Any:
    """작업을 **휴지통으로** 보낸다 — 지우지 않는다(`restore_work` 로 복원한다). 등록된
    부품 · 지그는 제 사본을 들고 있어 영향이 없다. **사용자가 지우라고 할 때만** 부른다."""
    return await _delete(ctx, f"/api/works/{_seg(work_id)}")


@mcp.tool()
async def restore_work(ctx: Context, work_id: str) -> Any:
    """휴지통의 작업을 복원한다. 휴지통은 `list_works(trashed=True)` 로 본다."""
    work = await _post(ctx, f"/api/works/{_seg(work_id)}/restore")
    if not isinstance(work, dict) or "error" in work:
        return work
    return {"work_id": work["id"], "name": work["name"], "restored": True}


@mcp.tool()
async def list_templates(
    ctx: Context,
    scope: str = "all",
    folder: str | None = None,
    query: str = "",
    tag: str = "",
    limit: int = 50,
    tag_id: str | None = None,
) -> Any:
    """템플릿 목록 — `scope` = all(내 것 + 공용) · mine · shared. `folder` 면 그 폴더
    (아래까지), `query` · `tag`(이름) · `tag_id`(태그 객체)로도 거른다. 본문은
    `template_recipe(id)`. 내 것만 고치고(`update_template`), 다른 사용자의 공용 것은
    `copy_template` 로 복사해서 쓴다."""
    params: dict[str, Any] = {"scope": scope, "limit": limit}
    if folder is not None:
        params["folder"] = folder
    if query:
        params["q"] = query
    if tag:
        params["tag"] = tag
    if tag_id:
        params["tag_id"] = tag_id
    page = await _get(ctx, "/api/templates", params)
    if not isinstance(page, dict) or "items" not in page:
        return page
    return {
        "total": page["total"],
        "templates": [
            {
                "id": t["id"],
                "name": t["name"],
                "description": t["description"],
                "folder": t.get("folder", ""),
                "tags": t.get("tags", []),
                "shared": t["is_shared"],
                "mine": t["mine"],
                "owner": t["owner_name"],
                "node_count": t["node_count"],
            }
            for t in page["items"]
        ],
    }


@mcp.tool()
async def update_template(
    ctx: Context,
    template_id: str,
    name: str | None = None,
    description: str | None = None,
    shared: bool | None = None,
    folder: str | None = None,
    tags: list[str] | None = None,
) -> Any:
    """내 템플릿의 이름 · 설명 · **공용 여부** · 폴더 · 태그를 고친다 — 준 것만. `tags` 는 이름
    목록으로 **통째로 바꾼다**(새 이름은 「일반 태그」 — 타입을 골라 붙이려면 `tag_add`).
    공용으로 공개하면 로그인한 누구나 시작점으로 고른다(고치는 것은 작성자뿐). 레시피 본문을
    바꾸려면 새로 `save_template` 한다."""
    body = {
        key: value
        for key, value in (
            ("name", name),
            ("description", description),
            ("is_shared", shared),
            ("folder", folder),
            ("tags", tags),
        )
        if value is not None
    }
    if not body:
        return {
            "error": "바꿀 칸이 없습니다 — name · description · shared · folder · tags 중 "
            "하나를."
        }
    got = await _patch(ctx, f"/api/templates/{_seg(template_id)}", body)
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "id": got["id"],
        "name": got["name"],
        "shared": got["is_shared"],
        "folder": got.get("folder", ""),
    }


@mcp.tool()
async def copy_template(ctx: Context, template_id: str) -> Any:
    """템플릿을 **내 것으로 복사**한다 — 다른 사용자의 공용 템플릿은 고칠 수 없으니. 폴더 ·
    태그가 따라온다."""
    got = await _post(ctx, f"/api/templates/{_seg(template_id)}/copy", {})
    if not isinstance(got, dict) or "error" in got:
        return got
    return {"id": got["id"], "name": got["name"], "folder": got.get("folder", "")}


@mcp.tool()
async def update_catalog_item(
    ctx: Context,
    space: str,
    item_id: str,
    name: str | None = None,
    description: str | None = None,
    folder: str | None = None,
) -> Any:
    """공용 부품 · 지그(`space` = parts · jigs)의 이름 · 설명 · 폴더를 고친다 — 준 것만.
    **등록한 사용자 · 관리자만** 된다. 형상(버전)은 여기서 안 바뀐다 — 내 작업에서 고쳐 다시
    등록한다. 태그는 `tag_add` · `tag_remove`(`kind` = part · jig)."""
    if space not in ("parts", "jigs"):
        return {"error": "space 는 parts · jigs 중 하나입니다(템플릿은 update_template)."}
    body = {
        key: value
        for key, value in (("name", name), ("description", description), ("folder", folder))
        if value is not None
    }
    if not body:
        return {"error": "바꿀 칸이 없습니다 — name · description · folder 중 하나를."}
    got = await _patch(ctx, f"/api/{_seg(space)}/{_seg(item_id)}", body)
    if not isinstance(got, dict) or "error" in got:
        return got
    return {"id": got["id"], "name": got["name"], "folder": got.get("folder", "")}


# --- VOC — 게시판이고 절차다(접수 · 처리 · 확인) ------------------------------------------

#: VOC 의 상태 — 옮길 수 있는 곳은 사람 · 지금 상태마다 다르다(`voc_get` 의 `allowed`).
_VOC_STATUSES = ("open", "accepted", "in_progress", "resolved", "closed", "rejected")


@mcp.tool()
async def voc_list(
    ctx: Context,
    status: str | None = None,
    query: str = "",
    mine: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> Any:
    """VOC 게시판 — 번호(`seq`) · 제목 · 상태 · 낸 사람(새것부터). **목록은 누구나 본다** —
    같은 문제를 여럿이 따로 내지 않게, 새로 내기 전에 `query` 로 같은 것이 있는지 먼저 찾는다.
    `status`: open(등록) · accepted · in_progress · resolved(해결) · closed · rejected, `mine`
    이면 내가 낸 것만."""
    if status is not None and status not in _VOC_STATUSES:
        return {"error": f"status 는 {' · '.join(_VOC_STATUSES)} 중 하나입니다."}
    params: dict[str, Any] = {
        "q": query,
        "mine": "true" if mine else "false",
        "limit": max(1, min(int(limit), 100)),
        "offset": max(0, int(offset)),
    }
    if status:
        params["status"] = status
    return await _get(ctx, "/api/voc", params)


@mcp.tool()
async def voc_get(ctx: Context, item_id: str) -> Any:
    """VOC 하나 — 본문 · 이력(상태를 옮긴 것과 댓글, 시간순) · 첨부 이름, 그리고 **이 사람이
    지금 할 수 있는 것**: `allowed`(옮길 수 있는 상태) · `note_required`(말을 꼭 적어야 하는
    상태). `item_id` 는 `voc_list` 의 `id`."""
    return await _get(ctx, f"/api/voc/{_seg(item_id)}")


@mcp.tool()
async def voc_create(ctx: Context, title: str, body: str, page_path: str | None = None) -> Any:
    """VOC 를 **낸다** — 문제 · 요청 하나. 먼저 `voc_list(query=…)` 로 같은 것이 있는지 본다
    (있으면 거기 `voc_event` 로 말을 보탠다). `page_path` 는 겪은 화면의 경로(`/works/…`).
    본문에는 무엇을 했고 · 무엇을 기대했고 · 무엇이 일어났는지를 적는다. 화면을 찍은 그림 같은
    첨부는 화면에서 붙인다."""
    payload: dict[str, Any] = {"title": title, "body": body}
    if page_path:
        payload["page_path"] = page_path
    return await _post(ctx, "/api/voc", payload)


@mcp.tool()
async def voc_update(
    ctx: Context, item_id: str, title: str | None = None, body: str | None = None
) -> Any:
    """낸 VOC 의 제목 · 본문을 고친다 — 준 것만. 낸 사람과 관리자만."""
    payload = {key: value for key, value in (("title", title), ("body", body)) if value}
    if not payload:
        return {"error": "바꿀 칸이 없습니다 — title · body 중 하나를."}
    return await _patch(ctx, f"/api/voc/{_seg(item_id)}", payload)


@mcp.tool()
async def voc_event(
    ctx: Context, item_id: str, note: str | None = None, status: str | None = None
) -> Any:
    """VOC 에 **말을 보태거나 상태를 옮긴다** — `status` 를 비우면 댓글이다(누구나). 옮길 수
    있는 상태는 사람과 지금 상태마다 다르다 — `voc_get` 의 `allowed` 에서 고르고, 그 상태가
    `note_required` 에 있으면 `note` 를 꼭 적는다(해결 · 반려 · 다시 열기)."""
    if status is None and not (note or "").strip():
        return {"error": "note 나 status 중 하나는 주십시오."}
    payload = {key: value for key, value in (("status", status), ("note", note)) if value}
    return await _post(ctx, f"/api/voc/{_seg(item_id)}/events", payload)


@mcp.tool()
async def voc_summary(ctx: Context) -> Any:
    """**이 사람이 손댈 차례인 VOC 수** — `waiting`(접수 대기, 시스템 관리자에게만) ·
    `to_confirm`(내가 낸 것 중 「해결」 되어 확인 · 종료를 기다리는 것)."""
    return await _get(ctx, "/api/voc/summary")


@mcp.tool()
async def voc_delete(ctx: Context, item_id: str) -> Any:
    """VOC 를 **지운다**(목록 · 상세에서 뺀다) — 낸 사람과 관리자만. **사람이 지우라고 한
    것만.** 잘못 낸 것이 아니면 지우지 말고 `voc_event` 로 반려 · 종료한다(이력이 남는다)."""
    return await _delete(ctx, f"/api/voc/{_seg(item_id)}")


# --- 자동 파이프라인 — HWAX 포털의 엔진이 서비스 계정으로 부른다(ADR 0016) ---------------

#: 자동 파이프라인 도구 한 번이 백엔드를 기다리는 최대 초 — 엔진이 끊는 110초보다 짧게.
#: 오래 걸리는 일(설계점 만들기 · 내보내기)은 백엔드가 작업 큐 · 워커로 돌리고 바로 답한다.
AUTO_TIMEOUT = 100.0

#: 백엔드가 낱말(`details.reason`)을 싣지 않은 오류의 HTTP 상태 → 계약의 `error` 낱말.
#: SimEngBay 의 `auto_*` 와 같은 낱말을 쓴다(로그를 읽는 사람이 한 벌만 알면 되게).
_AUTO_ERROR_WORDS = {
    400: "bad_request",
    403: "permission",
    404: "not_found",
    422: "bad_request",
}

#: 읽기만 하는 넷 — 계약은 `auto_submit` 에만 `readOnlyHint` 를 달지 말라고 한다.
_AUTO_READ = ToolAnnotations(readOnlyHint=True)

#: 제출 — 쓰지만 지우지 않는다. 같은 키로 다시 부르면 같은 실행이다(SimEngBay 와 같은 표시).
_AUTO_SUBMIT = ToolAnnotations(destructiveHint=False)


def _auto_failed(error: str, detail: str, **extra: Any) -> CallToolResult:
    """계약의 실패 꼴 — `isError: true` 와 `{"error": <낱말>, "detail": <사람 글>}` 하나.

    예외로 올리면 FastMCP 가 글 앞에 `Error executing tool <이름>: ` 를 붙여 JSON 이 깨진다.
    그래서 결과로 낸다. **`isError: false` 인 답에는 `error` 칸을 싣지 않는다**(엔진은
    `isError` 로 성공을 가른다)."""
    payload = {"error": error, "detail": detail, **extra}
    text = json.dumps(payload, ensure_ascii=False)
    return CallToolResult(isError=True, content=[TextContent(type="text", text=text)])


def _auto_refusal(response: httpx.Response) -> CallToolResult:
    """백엔드의 오류 봉투 → 계약의 실패 꼴. 낱말은 백엔드가 `details.reason` 에 싣는다
    (`not_ready` 면 `missing`, `not_done` 이면 `state` 도) — 없으면 HTTP 상태로 고른다."""
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    details = error.get("details")
    details = details if isinstance(details, dict) else {}
    word = details.get("reason")
    if not isinstance(word, str) or not word:
        status = response.status_code
        word = "infra" if status >= 500 else _AUTO_ERROR_WORDS.get(status, "bad_request")
    said = error.get("message") or f"HTTP {response.status_code}"
    tag = error.get("code")
    detail = f"[{tag}] {said}" if tag else str(said)
    extra: dict[str, Any] = {}
    if word == "not_ready":
        extra["missing"] = details.get("missing") or []
    if word == "not_done" and details.get("state"):
        extra["state"] = details["state"]
    return _auto_failed(word, detail, **extra)


async def _auto(
    ctx: Context, method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any] | CallToolResult:
    """자동 파이프라인 도구의 한 길 — 백엔드를 한 번 부르고 계약의 꼴로 돌려준다.

    - 성공은 백엔드의 JSON 그대로(객체, `error` 칸 없음).
    - **401 은 다른 도구와 같이 예외로**(`backend_errors.rejected`) — 게이트웨이가 서비스
      계정의 위임 토큰을 새로 받아 한 번 다시 부르는 신호다. 이것 하나만 계약의 JSON 꼴이
      아니다.
    - 백엔드 5xx · 닿지 못함 · 시간 초과는 `infra`.
    - 그 밖의 실패는 `isError: true` + `{"error", "detail"}`."""
    try:
        async with _client(AUTO_TIMEOUT) as client:
            response = await client.request(
                method, path, json=body, headers=_forward_headers(ctx)
            )
    except guards.UnsafePath as refused:
        return _auto_failed("bad_request", str(refused))
    except httpx.TimeoutException:
        return _auto_failed(
            "infra", f"CompCore 백엔드가 {AUTO_TIMEOUT:.0f}초 안에 답하지 않았습니다."
        )
    except httpx.HTTPError as failed:
        return _auto_failed(
            "infra", f"CompCore 백엔드에 닿지 못했습니다({type(failed).__name__})."
        )
    if response.status_code == 401:
        raise rejected(response)
    if response.status_code >= 400:
        return _auto_refusal(response)
    try:
        got = response.json()
    except ValueError:
        return _auto_failed("infra", "CompCore 백엔드가 JSON 이 아닌 답을 주었습니다.")
    if not isinstance(got, dict) or "error" in got:
        return _auto_failed("infra", "CompCore 백엔드의 답이 계약의 꼴이 아닙니다.")
    return got


@mcp.tool(annotations=_AUTO_READ)
async def auto_profiles(ctx: Context) -> Any:
    """**자동 파이프라인 엔진(HWAX 포털) 전용 — 대화에서 부르지 않는다.** 시스템 관리자가 켠
    형상 DOE profile(훑을 인자 · 방식 · 표본)의 id 와 판, 앱 판(`app_version`), 서비스 계정을
    받을 수 있는지(`service_identity`)를 준다."""
    return await _auto(ctx, "GET", "/api/auto/profiles")


@mcp.tool(annotations=_AUTO_READ)
async def auto_check(
    ctx: Context,
    subject: dict[str, Any],
    profile: str,
    upstream: dict[str, Any] | None = None,
) -> Any:
    """**자동 파이프라인 엔진 전용.** 이 과제(`subject.project` = 과제코드)를 profile 로 걸 수
    있나 — 과제 태그가 붙은 작업 하나 · 인자 이름 · 점 수 · 해석 조건 · 재료 · 공유 폴더를
    **읽기만으로** 본다. 답은 `ready` · `missing[]` · `inputs[]`. 형상 DOE 는 첫 단계라
    `upstream` 을 쓰지 않는다."""
    return await _auto(
        ctx,
        "POST",
        "/api/auto/check",
        {"subject": subject, "profile": profile, "upstream": upstream},
    )


@mcp.tool(annotations=_AUTO_SUBMIT)
async def auto_submit(
    ctx: Context,
    subject: dict[str, Any],
    profile: str,
    idem_key: str,
    upstream: dict[str, Any] | None = None,
) -> Any:
    """**자동 파이프라인 엔진 전용.** 과제 태그가 붙은 작업에 profile 의 형상 DOE 를 서비스
    계정 명의로 접수한다 — 설계점은 워커가 만들고, 다 되면 공유 폴더로 저절로 내보낸다. 같은
    `idem_key`(64자 소문자 16진수)로 다시 부르면 새로 만들지 않고 같은 `run_ref` 를
    `created: false` 로 준다. 입력이 안 갖춰졌으면 만들지 않고 `not_ready` 와 `missing` 으로
    실패한다."""
    return await _auto(
        ctx,
        "POST",
        "/api/auto/submit",
        {"subject": subject, "profile": profile, "idem_key": idem_key, "upstream": upstream},
    )


@mcp.tool(annotations=_AUTO_READ)
async def auto_status(ctx: Context, run_ref: str) -> Any:
    """**자동 파이프라인 엔진 전용.** `auto_submit` 이 준 `run_ref` 의 상태 — `queued` ·
    `running`(만드는 중이거나 공유 폴더로 내보내기를 기다리는 중) · `done`(공유 폴더에 놓임) ·
    `failed` · `cancelled`, 그리고 `progress`(0~1) · `detail`. 읽기만 한다."""
    return await _auto(ctx, "GET", f"/api/auto/runs/{_seg(run_ref)}/status")


@mcp.tool(annotations=_AUTO_READ)
async def auto_result(ctx: Context, run_ref: str) -> Any:
    """**자동 파이프라인 엔진 전용.** 끝난(`done`) 실행의 결과 봉투 — 설계점 수 · 만든 점 ·
    실패한 점(`metrics`), 스터디 id(`artifacts` 의 `compcore_study`), 입력(`inputs`), 메모
    (공유 폴더 이름 · 실패한 점의 까닭). 합부는 판정하지 않는다(`verdict: unknown`). 끝나지
    않았으면 `not_done` 과 지금 `state`."""
    return await _auto(ctx, "GET", f"/api/auto/runs/{_seg(run_ref)}/result")


# **기준정보 도구를 붙인다 — `mcp.run()` 보다 앞이어야 한다**(그 뒤의 등록은 운영에서 안
# 붙는다, SP 가 겪은 것). 시험이 이 순서를 지킨다(`tests/test_ontology.py`).
ontology.register(mcp)


if __name__ == "__main__":
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    mcp.settings.host = host
    mcp.settings.port = int(os.environ.get("MCP_PORT", "8062"))
    if host not in ("127.0.0.1", "localhost", "::1"):
        # FastMCP 는 localhost 로 고정된 DNS rebinding 보호를 켠다 — 다른 주소로 열면 421 이
        # 난다. 허용 Host 를 주거나(권장) 보호를 끈다(사내망 · 방화벽 뒤).
        from mcp.server.transport_security import TransportSecuritySettings

        allowed = [
            h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
        ]
        mcp.settings.transport_security = (
            TransportSecuritySettings(
                enable_dns_rebinding_protection=True, allowed_hosts=allowed, allowed_origins=[]
            )
            if allowed
            else TransportSecuritySettings(enable_dns_rebinding_protection=False)
        )
    mcp.run(transport="streamable-http")
