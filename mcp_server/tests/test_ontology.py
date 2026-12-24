"""기준정보(온톨로지) 도구가 CompCore 의 서버에 **제대로 붙었나** — SP 에서 옮긴 시험
(`test_ontology_sp.py`)이 못 보는 CompCore 의 몫(ADR 0008).

    cd mcp_server && ./venv/bin/python -m pytest tests
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import ontology
import server

#: SP 에서 옮긴 도구 72 — 이름을 바꾼 것(`object_search` · `task_*` · `ontology_guide`) 포함.
LINK_TOOLS = {"ontology_links", "ontology_link", "ontology_unlink", "ontology_link_defaults"}
SP_TOOLS = {fn.__name__ for fn in ontology._TOOLS} - LINK_TOOLS


def _ctx(authorization: str | None = "Bearer t") -> Any:
    headers = {"authorization": authorization} if authorization else {}
    return SimpleNamespace(
        request_context=SimpleNamespace(request=SimpleNamespace(headers=headers))
    )


def _serve(handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    ontology._TRANSPORT = httpx.MockTransport(respond)
    return seen


def test_옮긴_도구가_다_붙고_이름이_겹치지_않는다() -> None:
    """CompCore 의 도구 + 옮긴 72 + 기준정보 칸 4. 이름이 겹치면 뒤에 붙은 것이 앞의 것을
    **조용히 덮는다** — 작업 · 부품 찾기 `search` 가 객체 찾기로 바뀌는 식으로."""
    assert len(SP_TOOLS) == 72
    listed = {one.name for one in asyncio.run(server.mcp.list_tools())}
    assert listed >= SP_TOOLS | LINK_TOOLS
    own = listed - SP_TOOLS - LINK_TOOLS
    assert {"search", "get_guide", "get_job", "cancel_job"} <= own  # CompCore 의 것은 그대로
    assert len(listed) == len(own) + len(SP_TOOLS) + len(LINK_TOOLS)
    # 들이지 않은 것 — 그 API 가 CompCore 에 없다.
    assert (
        not {"platform_profile", "extensions_schema", "extension_call", "job_status"} & listed
    )


def test_기동_블록보다_앞에서_붙인다() -> None:
    """`mcp.run()` 은 블로킹이다 — 그 뒤의 등록은 운영(`python server.py`)에서 안 붙는다.
    시험은 모듈을 import 하므로 `list_tools` 로는 못 잡는다 — **소스의 순서**를 본다(SP 가
    겪은 것)."""
    source = Path(server.__file__).read_text(encoding="utf-8")
    boot = source.index('if __name__ == "__main__":')
    assert source.index("ontology.register(mcp)") < boot
    assert "@mcp.tool()" not in source[boot:]


def test_안내문이_기준정보_도구를_가리킨다() -> None:
    assert ontology.INSTRUCTIONS in str(server.mcp.instructions)
    assert "ontology_guide" in ontology.INSTRUCTIONS


def test_기준정보_칸은_부품과_지그의_경로로_간다() -> None:
    seen = _serve(lambda _r: httpx.Response(200, json={"type_slug": "cc_part", "rows": []}))
    asyncio.run(ontology_links_call("ontology_links", "part", "p1"))
    asyncio.run(ontology_links_call("ontology_link", "part", "p1", "uses_part", "m5"))
    asyncio.run(ontology_links_call("ontology_unlink", "jig", "j1", "l9"))
    assert [(one.method, one.url.path) for one in seen] == [
        ("GET", "/api/parts/p1/ontology"),
        ("POST", "/api/parts/p1/ontology/links"),
        ("DELETE", "/api/jigs/j1/ontology/links/l9"),
    ]
    assert json.loads(seen[1].content) == {"relation": "uses_part", "object_id": "m5"}
    assert seen[0].headers["authorization"] == "Bearer t"

    # 모르는 종류는 부르지 않는다 — 짐작한 경로로 가면 404 가 「없는 부품」 으로 읽힌다.
    before = len(seen)
    got = asyncio.run(ontology_links_call("ontology_links", "work", "w1"))
    assert "error" in got and len(seen) == before


def test_기본_관계는_보기와_만들기가_한_도구다() -> None:
    seen = _serve(lambda _r: httpx.Response(200, json=[]))
    asyncio.run(ontology_links_call("ontology_link_defaults"))
    asyncio.run(ontology_links_call("ontology_link_defaults", True))
    assert [(one.method, one.url.path) for one in seen] == [
        ("GET", "/api/ontology/link-defaults"),
        ("POST", "/api/ontology/link-defaults"),
    ]


async def ontology_links_call(name: str, *args: Any) -> Any:
    import ontology_links

    return await getattr(ontology_links, name)(_ctx(), *args)


def test_안내서는_옮긴_이름만_말한다() -> None:
    """빼거나 바꾼 도구를 안내서가 가리키면 AI 는 없는 도구를 부른다."""
    version, sections = ontology._guide_sections()
    assert version and "overview" in sections
    text = Path(ontology._GUIDE_PATH).read_text(encoding="utf-8")
    for gone in (
        "platform_profile",
        "extensions_schema",
        "extension_call",
        "job_status",
        "get_guide",
    ):
        assert gone not in text, gone
    assert "ontology_links" in sections["overview"]
    assert "정본은 SP" in sections["platforms"]
    overview = asyncio.run(ontology.ontology_guide(_ctx(None)))
    assert overview["topic"] == "overview" and "extensions" not in overview["more_topics"]


def test_객체를_고칠_때_읽은_때를_함께_보내고_바꿀_것이_없으면_안_싣는다() -> None:
    """`base_updated_at` — 그 사이 다른 사람이 고쳤으면 서버가 덮지 않고 409(OBJECTS-0162,
    SP ADR 0103 §1). 받은 글자 그대로 싣는다(시각으로 바꾸면 자릿수가 잘린다)."""
    seen = _serve(lambda _r: httpx.Response(200, json={"id": "o1"}))
    stamp = "2026-12-08T09:00:00.123456+09:00"
    asyncio.run(
        ontology.object_update(_ctx(), "part", "o1", label="볼트", base_updated_at=stamp)
    )
    assert seen[0].method == "PATCH"
    assert json.loads(seen[0].content) == {"label": "볼트", "base_updated_at": stamp}
    # 바꿀 칸이 없으면 이것만으로는 아무것도 안 보낸다.
    seen = _serve(lambda _r: httpx.Response(200, json={}))
    got = asyncio.run(ontology.object_update(_ctx(), "part", "o1", base_updated_at=stamp))
    assert seen == [] and got["message"] == "바꿀 것이 없었습니다"


def test_객체_연도는_clear_로_비우고_같은_칸을_값으로_주면서_비우면_보내기_전에_거절한다() -> (
    None
):
    """연도 인자의 None 은 「안 보냄」 이다 — 비울 연도는 `clear` 에 이름으로 적어 null 로
    싣는다(SP ADR 0123 G12). 모르는 이름 · 값과 함께 비우기는 보내기 전에 거절한다."""
    seen = _serve(lambda _r: httpx.Response(200, json={"id": "o1"}))
    asyncio.run(ontology.object_update(_ctx(), "part", "o1", clear=["valid_to_year"]))
    assert json.loads(seen[-1].content) == {"valid_to_year": None}
    bad = asyncio.run(ontology.object_update(_ctx(), "part", "o1", clear=["label"]))
    assert "clear 에는" in bad["error"]
    both = asyncio.run(
        ontology.object_update(
            _ctx(), "part", "o1", valid_to_year=2030, clear=["valid_to_year"]
        )
    )
    assert "비울 수 없다" in both["error"] and len(seen) == 1


def test_객체_고치기가_거절되면_별칭을_보내지_않고_그_거절을_돌려준다() -> None:
    """예전에는 409(OBJECTS-0162)를 받고도 별칭을 보내, 그 답(옛 값의 객체)이 거절을 덮어
    AI 는 「고쳤다」 고 말했다(SP ADR 0123 B6). 다른 칸은 저장되고 별칭만 거절되면 저장된
    객체를 `saved` 로 함께 싣는다."""
    rejected = {"error": {"code": "OBJECTS-0162", "message": "그 사이 바뀌었습니다"}}
    seen = _serve(lambda _r: httpx.Response(409, json=rejected))
    got = asyncio.run(
        ontology.object_update(_ctx(), "part", "o1", label="볼트", aliases=["앵커"])
    )
    assert [one.method for one in seen] == ["PATCH"] and "OBJECTS-0162" in got["error"]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": "o1", "label": "볼트"})
        return httpx.Response(
            422, json={"error": {"code": "OBJECTS-0080", "message": "다른 객체가 씁니다"}}
        )

    seen = _serve(answer)
    got = asyncio.run(
        ontology.object_update(_ctx(), "part", "o1", label="볼트", aliases=["앵커"])
    )
    assert [one.method for one in seen] == ["PATCH", "PUT"]
    assert "OBJECTS-0080" in got["error"] and got["saved"]["label"] == "볼트", got


def test_정의_가져오기와_복원은_적용할_때만_미리_본_지문을_싣는다() -> None:
    """`expected_fingerprint` — 그 사이 계획이 바뀌었으면 서버가 409(ONTOLOGY-0095, SP ADR
    0103 §3). 미리 보기에는 싣지 않는다(서버도 보지 않는다)."""
    seen = _serve(lambda _r: httpx.Response(200, json={"applied": False}))
    ctx = _ctx()
    asyncio.run(ontology.ontology_import(ctx, {"types": []}, expected_fingerprint="fp"))
    assert dict(seen[-1].url.params) == {"dry_run": "true"}
    asyncio.run(
        ontology.ontology_import(ctx, {"types": []}, apply=True, expected_fingerprint="fp")
    )
    assert dict(seen[-1].url.params) == {"dry_run": "false", "expected_fingerprint": "fp"}
    asyncio.run(ontology.ontology_import(ctx, {"types": []}, apply=True))
    assert dict(seen[-1].url.params) == {"dry_run": "false"}

    asyncio.run(ontology.ontology_restore(ctx, "s1", expected_fingerprint="fp"))
    assert dict(seen[-1].url.params) == {"dry_run": "true"}
    asyncio.run(ontology.ontology_restore(ctx, "s1", apply=True, expected_fingerprint="fp"))
    assert seen[-1].url.path == "/api/ontology/snapshots/s1/restore"
    assert dict(seen[-1].url.params) == {"dry_run": "false", "expected_fingerprint": "fp"}


def test_이력은_쪽으로_읽고_다음_쪽과_갈래를_건넨다() -> None:
    """관계 기록이 수만 건인 객체의 이력을 한 번에 받지 않는다(SP ADR 0123 L3)."""
    body = {"items": [], "total": 0, "counts": {}, "limit": 50, "next_before": None}
    seen = _serve(lambda _r: httpx.Response(200, json=body))
    asyncio.run(ontology.object_history(_ctx(), "part", "bolt"))
    assert seen[0].url.path == "/api/objects/part/bolt/history/page"
    assert dict(seen[0].url.params) == {"limit": "50"}
    ctx = _ctx()
    asyncio.run(
        ontology.object_history(ctx, "part", "bolt", limit=200, before="e-12", kind="object")
    )
    assert dict(seen[1].url.params) == {"limit": "200", "before": "e-12", "kind": "object"}


def test_값이_많은_고를_값_이름_변경과_승격은_계획_작업으로_간다(monkeypatch: Any) -> None:
    """요청 안에서 안 끝나는 큰 타입(ONTOLOGY-0096, SP ADR 0123 G3) — 같은 내용으로 계획
    작업을 세운다. 적용을 달라고 했어도 작업은 계획부터다(적용은 `task_apply`)."""
    too_many = {
        "error": {
            "code": "CCR-ONTOLOGY-0096",
            "message": "값이 있는 객체가 20,000건을 넘어 …",
            "details": {"limit": 20000},
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/job"):
            return httpx.Response(202, json={"id": "j1", "status": "queued"})
        return httpx.Response(409, json=too_many)

    async def no_wait(ctx: Any, job: Any, limit: Any) -> Any:
        return {"waited": job["id"]}

    monkeypatch.setattr(ontology, "_wait_job", no_wait)
    seen = _serve(handler)
    got = asyncio.run(
        ontology.ontology_rename_option(_ctx(), "part", "state", "진행", "처리 중", apply=True)
    )
    assert got == {"waited": "j1"}
    path = "/api/ontology/types/part/properties/state/rename-option"
    assert [one.url.path for one in seen] == [path, f"{path}/job"]
    assert json.loads(seen[1].content) == {"from": "진행", "to": "처리 중", "apply": False}

    seen = _serve(handler)
    got = asyncio.run(
        ontology.ontology_promote(_ctx(), "part", "state", new_slug="state", new_label="상태")
    )
    assert got == {"waited": "j1"}
    assert seen[1].url.path == "/api/ontology/types/part/properties/state/promote/job"
