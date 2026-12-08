"""워커의 살림살이(`worker.PlatformChores.tick`) — **하나가 실패해도 나머지와 작업 집기는
간다.**

전에는 정리 하나가 예외를 내면 워커 바퀴의 큰 `try` 로 빠져 그 바퀴의 `claim_next` 까지 못
가고, 다음 바퀴도 같은 정리에서 또 빠져 작업이 하나도 안 돌았다(SP ADR 0103 §7). 이제 일마다
예외를 따로 잡고, 차례 시각은 시작할 때 옮겨 실패한 일이 곧장 다시 돌지 않는다.
"""

from __future__ import annotations

import time

import pytest

from app import worker
from app.modules.tasks import services as tasks


def _fresh(monkeypatch: pytest.MonkeyPatch) -> tuple[worker.PlatformChores, list[str]]:
    ran: list[str] = []
    monkeypatch.setattr(tasks, "heartbeat", lambda *_a: ran.append("beat"))
    monkeypatch.setattr(
        worker.PlatformChores, "_recover", staticmethod(lambda: ran.append("recover"))
    )
    monkeypatch.setattr(
        worker.PlatformChores, "retry_webhooks", staticmethod(lambda: ran.append("webhooks"))
    )
    chores = worker.PlatformChores("w-test")
    chores._gc_every = 0.0  # 고아 정리 스레드는 띄우지 않는다
    return chores, ran


def _tick_just_booted(chores: worker.PlatformChores, monkeypatch: pytest.MonkeyPatch) -> None:
    """**막 부팅한 서버**에서 한 바퀴 — `time.monotonic()` 은 부팅부터 센 초다. 오래 켜진 개발
    PC 에서는 지나고 막 뜬 CI 러너에서는 떨어지던 시험(2026-12-08)을 어디서나 같게 만든다.
    시계는 이 한 바퀴 동안만 바꾼다."""
    with monkeypatch.context() as patched:
        patched.setattr(time, "monotonic", lambda: 5.0)
        chores.tick()


def test_정리_하나가_실패해도_나머지는_돌고_예외를_내지_않는다(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    chores, ran = _fresh(monkeypatch)

    def broken() -> None:
        raise RuntimeError("정리가 터졌다")

    monkeypatch.setattr(worker.PlatformChores, "_purge", staticmethod(broken))
    _tick_just_booted(chores, monkeypatch)  # 예외가 새지 않는다 — 바퀴는 claim_next 로 간다
    assert ran == ["beat", "recover", "webhooks"]
    assert "살림살이 「오래된 기록 정리」 실패" in caplog.text


def test_실패한_일은_차례_시각을_옮겨_곧장_다시_돌지_않는다(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chores, _ran = _fresh(monkeypatch)
    calls: list[int] = []

    def broken() -> None:
        calls.append(1)
        raise RuntimeError("또")

    monkeypatch.setattr(worker.PlatformChores, "_purge", staticmethod(broken))
    _tick_just_booted(chores, monkeypatch)
    _tick_just_booted(chores, monkeypatch)  # 바로 다음 바퀴 — PURGE_EVERY 가 안 지났다
    assert calls == [1]


def test_박동을_못_남겨도_바퀴는_간다(monkeypatch: pytest.MonkeyPatch) -> None:
    chores, ran = _fresh(monkeypatch)

    def no_db(*_a: object) -> None:
        raise ConnectionError("DB 가 잠깐 끊겼다")

    monkeypatch.setattr(tasks, "heartbeat", no_db)
    monkeypatch.setattr(worker.PlatformChores, "_purge", staticmethod(lambda: None))
    _tick_just_booted(chores, monkeypatch)
    assert ran == ["recover", "webhooks"]
    assert chores._last_beat == float("-inf")  # 다음 바퀴에 다시 남긴다
