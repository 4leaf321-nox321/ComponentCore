"""MCP 도구의 두 울타리(`guards.py`) — 게이트웨이가 부르는 그대로(FastMCP `tools/call`) 본다.

도구 인자가 주소를 바꾸면(`..` · `?` · `#` · `/`) 요청을 보내지 않고 보통 오류로 끝난다
  — 위험하지 않은 도구로 위험한 엔드포인트를 부르던 길(SP ADR 0102 §5)
쿼리는 `params=` 로 — 자유 인자가 쿼리에 칸을 더하지 못한다
위험 도구는 MCP 로는 시스템 관리자만(SP ADR 0030) — 아니면 위험한 요청이 나가지 않는다,
  위험하지 않은 도구는 묻지도 않는다, 설명 끝에 그것이 적혀 있다
주소에 넣는 식은 모두 마디 하나로 인용하고, 쿼리를 주소에 이어 붙이지 않는다(소스를 훑는다)
도구는 모두 울타리를 거쳐 붙는다
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import guards
import httpx
import ontology
import pytest
import server

HERE = Path(__file__).resolve().parents[1]


def _serve(
    monkeypatch: pytest.MonkeyPatch, answer: Any = None, *, admin: bool = False
) -> list[httpx.Request]:
    """CompCore 도구와 옮긴 기준정보 도구 모두 가짜 백엔드로 — 받은 요청을 모은다."""
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/auth/me":
            return httpx.Response(200, json={"id": "u1", "is_system_admin": admin})
        return answer(request) if answer else httpx.Response(200, json={"id": "x"})

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(server, "_TRANSPORT", transport)
    monkeypatch.setattr(ontology, "_TRANSPORT", transport)
    return seen


def _call(name: str, arguments: dict[str, Any]) -> Any:
    """게이트웨이가 보는 그대로 — FastMCP 의 도구 호출 처리기를 거친 결과(JSON 으로 읽은 것).
    도구가 터지면 `tool_error` 에 그 글."""
    from mcp import types
    from mcp.server.lowlevel.server import request_ctx
    from mcp.shared.context import RequestContext

    handler = server.mcp._mcp_server.request_handlers[types.CallToolRequest]
    request = SimpleNamespace(headers={"authorization": "Bearer t"})
    held = request_ctx.set(
        RequestContext(
            request_id=1, meta=None, session=None, lifespan_context=None, request=request
        )
    )
    try:
        got = asyncio.run(
            handler(
                types.CallToolRequest(
                    method="tools/call",
                    params=types.CallToolRequestParams(name=name, arguments=arguments),
                )
            )
        ).root
    finally:
        request_ctx.reset(held)
    text = "".join(getattr(one, "text", "") or "" for one in got.content)
    return {"tool_error": text} if got.isError else json.loads(text)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        # 위험하지 않은 도구(POST 내보내기)로 작업 멈추기(`cancel_job`)를 — `..` 로 거슬러
        # 오르고 `#` 로 뒤를 버린다.
        ("doe_export", {"study_id": "../jobs/J1/cancel#"}),
        # 읽는 도구로 다른 자리를 — `/` 가 마디를 늘린다.
        ("get_work", {"work_id": "W1/versions"}),
        # 옮긴 기준정보 도구도 같다 — 읽기로 계획 반영(`task_apply`)을.
        ("object_get", {"type_slug": "part", "object_id": "../../tasks/T1/apply#"}),
        # 마디 자체가 `..`.
        ("get_job", {"job_id": ".."}),
        # CompCore 의 기준정보 칸.
        ("ontology_links", {"kind": "part", "id": "../jigs/J1"}),
    ],
)
def test_인자가_주소를_바꾸면_요청을_보내지_않는다(
    monkeypatch: pytest.MonkeyPatch, name: str, arguments: dict[str, Any]
) -> None:
    seen = _serve(monkeypatch)
    got = _call(name, arguments)
    assert seen == [], [f"{one.method} {one.url}" for one in seen]
    assert got["unsafe_path"] is True
    assert got["error"].startswith("부를 수 없는 경로입니다 — ")


def test_보통_인자는_그대로_간다(monkeypatch: pytest.MonkeyPatch) -> None:
    """한글 slug · 점이 든 이름도 마디 하나로 — 서버가 받는 경로는 전과 같다."""
    seen = _serve(monkeypatch)
    _call("object_get", {"type_slug": "부품", "object_id": "a.b-1"})
    assert [(one.method, one.url.path) for one in seen] == [("GET", "/api/objects/부품/a.b-1")]


@pytest.mark.parametrize(
    ("arguments", "raw"),
    [
        # `?` 는 쿼리가 되지 않는다 — 인자 그대로 제 마디에(서버는 없는 DOE 라고 답한다).
        ({"study_id": "s1?owner=other"}, b"/api/doe/s1%3Fowner%3Dother/status"),
        # 퍼센트 꼴로 감춘 `..` · `/` 도 `%` 가 인용되어 백엔드가 한 번 풀면 글자 그대로다.
        ({"study_id": "%2e%2e%2fworks"}, b"/api/doe/%252e%252e%252fworks/status"),
    ],
)
def test_인용된_인자는_제_마디에_머문다(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], raw: bytes
) -> None:
    seen = _serve(monkeypatch)
    _call("doe_status", arguments)
    assert [one.url.raw_path for one in seen] == [raw]


def test_쿼리는_칸으로_간다_자유_인자가_칸을_더하지_못한다(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _serve(monkeypatch, lambda _r: httpx.Response(200, json=[]))
    _call("list_folders", {"space": "templates", "scope": "all&owner=other"})
    assert len(seen) == 1
    assert seen[0].url.path == "/api/templates/folders"
    assert dict(seen[0].url.params) == {"scope": "all&owner=other"}


@pytest.mark.parametrize(
    ("name", "arguments", "dangerous"),
    [
        ("delete_work", {"work_id": "W1"}, ("DELETE", "/api/works/W1")),
        ("cancel_job", {"job_id": "J1"}, ("POST", "/api/jobs/J1/cancel")),
        (
            "objects_delete",
            {"type_slug": "part", "ids": ["p1"], "apply": True},
            ("POST", "/api/objects/part/bulk-delete"),
        ),
    ],
)
def test_위험_도구는_MCP_로는_시스템_관리자만(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    arguments: dict[str, Any],
    dangerous: tuple[str, str],
) -> None:
    seen = _serve(monkeypatch, admin=False)
    got = _call(name, arguments)
    assert got["admin_only"] is True
    assert "시스템 관리자만" in got["error"] and f"`{name}`" in got["error"]
    assert [(one.method, one.url.path) for one in seen] == [("GET", "/api/auth/me")]

    seen = _serve(monkeypatch, admin=True)
    _call(name, arguments)
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/auth/me")
    assert dangerous in [(one.method, one.url.path) for one in seen[1:]]


def test_관리자인지_못_보면_그_까닭을_전하고_멈춘다(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403, json={"error": {"code": "CCR-X-0001", "message": "안 됩니다"}}
        )

    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return refuse(request)

    monkeypatch.setattr(server, "_TRANSPORT", httpx.MockTransport(respond))
    got = _call("delete_work", {"work_id": "W1"})
    assert got == {"error": "[CCR-X-0001] 안 됩니다"}
    assert [one.url.path for one in seen] == ["/api/auth/me"]


def test_위험하지_않은_도구는_관리자인지_묻지_않는다(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch)
    _call("restore_work", {"work_id": "W1"})
    assert [(one.method, one.url.path) for one in seen] == [("POST", "/api/works/W1/restore")]


def test_위험_도구의_설명_끝에_관리자_전용이_적힌다() -> None:
    tools = {one.name: one for one in asyncio.run(server.mcp.list_tools())}
    for name in server.DESTRUCTIVE_TOOLS:
        assert (tools[name].description or "").endswith(guards.ADMIN_ONLY_NOTE.strip()), name
    for name in set(tools) - server.DESTRUCTIVE_TOOLS:
        assert guards.ADMIN_ONLY_NOTE.strip() not in (tools[name].description or ""), name


def test_도구는_모두_울타리를_거쳐_붙는다() -> None:
    """붙이는 자리(`_GuardedMCP.add_tool`)가 하나라 `@mcp.tool()` 도 `ontology.register` 도
    거친다 — 새 도구를 넣은 사람이 감싸기를 잊을 수 없다."""
    registered = server.mcp._tool_manager.list_tools()
    assert len(registered) > 150
    assert all(getattr(one.fn, "paths_guarded", False) for one in registered)


#: 주소의 f-문자열 — `f"/api/…"`(안에 `job['id']` 처럼 다른 따옴표가 들 수 있다).
_API_FSTRING = re.compile(r"""\bf(?:"(/api/[^"\n]*)"|'(/api/[^'\n]*)')""")
#: 주소의 보통 문자열 — `"/api/…"`.
_API_STRING = re.compile(r"""(?<![\w])(?:"(/api/[^"\n]*)"|'(/api/[^'\n]*)')""")


@pytest.mark.parametrize("filename", ["server.py", "ontology.py", "ontology_links.py"])
def test_주소에_넣는_식은_모두_인용하고_쿼리를_잇지_않는다(filename: str) -> None:
    """새 도구가 `f"/api/works/{work_id}"` 처럼 인자를 그대로 넣으면 여기서 걸린다 — `_seg(…)`
    로 넣는다. 쿼리는 주소에 잇지 않고 `params=` 로 준다(경로의 `?` 는 막힌다)."""
    source = (HERE / filename).read_text(encoding="utf-8")
    fstrings = [one or other for one, other in _API_FSTRING.findall(source)]
    strings = [one or other for one, other in _API_STRING.findall(source)]
    assert len(fstrings) > 0 and len(strings) > 0
    bare = [
        path
        for path in fstrings
        for expr in re.findall(r"\{([^{}]*)\}", path)
        if not expr.startswith(("_seg(", "quote("))
    ]
    assert bare == []
    assert [path for path in fstrings + strings if "?" in path] == []


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("/api/works/W1", None),
        ("/api/objects/%EB%B6%80%ED%92%88/a.b", None),
        ("/api/works/a%252fb", None),  # 인용된 `%` — 백엔드가 `%2f` 로 한 번만 푼다
        ("/health", "백엔드의 /api 아래 경로가 아닙니다"),
        ("/api/works/../jobs", "인자에 . · .. 마디가 들어 있습니다"),
        ("/api/works/./W1", "인자에 . · .. 마디가 들어 있습니다"),
        ("/api/works/W1?x=1", "인자에 `?` 가 들어 있습니다"),
        ("/api/works/W1#", "인자에 `#` 가 들어 있습니다"),
        ("/api/works/W1\\x", "인자에 `\\` 가 들어 있습니다"),
        ("/api/works/W1\nx", "제어 문자가 들어 있습니다"),
        ("/api/works/a%2Fb", "인자에 / · . · \\ 가 들어 있습니다(퍼센트 꼴 포함)"),
        ("/api/works/%2e%2e", "인자에 / · . · \\ 가 들어 있습니다(퍼센트 꼴 포함)"),
        ("/api/works/a%5cb", "인자에 / · . · \\ 가 들어 있습니다(퍼센트 꼴 포함)"),
    ],
)
def test_경로를_보는_규칙(path: str, why: str | None) -> None:
    assert guards.path_refusal(path) == why


def test_인자는_마디_하나로() -> None:
    assert guards.seg("a/b") == "a%2Fb"
    assert guards.seg("..") == ".."  # 마디 자체가 `..` 이면 `path_refusal` 이 막는다
    assert guards.seg("a%2fb") == "a%252fb"
    assert guards.seg(3) == "3"
    assert guards.path_refusal(f"/api/works/{guards.seg('a/b')}") is not None
    assert guards.path_refusal(f"/api/works/{guards.seg('a%2fb')}") is None
