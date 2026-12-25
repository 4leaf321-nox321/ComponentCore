"""화면에 그대로 뜨는 서버 문구도 화면 문구 규칙(`AGENTS.md`)을 따른다 — **문맥 없이 판정할 수
있는 말만** 찾는다.

표준 용어는 「선택」 이고 지시는 「~하십시오」 인데, 오류 · 안내 문구 여덟 곳에 「고르세요」 가
다시 들어와 있었다(SP ADR 0123 M3 — 화면 쪽은 `frontend/src/shared/screenTerms.test.ts` 가
본다).
문자열만 보고 독스트링 · 주석은 뺀다 — 설명은 규칙 밖이다(`AGENTS.md`).
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

#: 쓰지 않는 말 → 대신 쓸 말.
NEVER = {"고르세요": "선택하십시오"}


def _docstrings(tree: ast.AST) -> set[int]:
    """모듈 · 클래스 · 함수의 첫 문자열(독스트링)과 칸 밑의 설명 문자열 — `id` 로."""
    out: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for one in body:
            if (
                isinstance(one, ast.Expr)
                and isinstance(one.value, ast.Constant)
                and isinstance(one.value.value, str)
            ):
                out.add(id(one.value))
    return out


def _misuses(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = _docstrings(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in skip:
            continue
        for said, instead in NEVER.items():
            if said in node.value:
                where = path.relative_to(APP.parent)
                found.append(f"{where}:{node.lineno} 「{said}」 → {instead}")
    return found


def test_서버_문구에_쓰지_않기로_한_말이_없다() -> None:
    files = sorted(APP.rglob("*.py"))
    # 아무것도 안 읽고 통과하는 일이 없게 — 경로가 틀어지면 이 시험이 빈다.
    assert len(files) > 100
    found = [one for path in files for one in _misuses(path)]
    assert found == []


def test_독스트링은_보지_않고_문자열을_본다(tmp_path: Path) -> None:
    snippet = tmp_path / "snippet.py"
    snippet.write_text(
        '"""고르세요 — 모듈 설명은 보지 않는다."""\n'
        "\n"
        "def f() -> str:\n"
        '    """고르세요 — 함수 설명도."""\n'
        "    # 고르세요 — 주석도\n"
        '    return "부서를 고르세요."\n',
        encoding="utf-8",
    )
    tree = ast.parse(snippet.read_text(encoding="utf-8"))
    skip = _docstrings(tree)
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skip
        and "고르세요" in node.value
    ]
    assert lines == [6]
