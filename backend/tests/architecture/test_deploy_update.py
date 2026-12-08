"""`deploy/deploy.sh update` 의 안전장치 — **서비스를 내린 채 끝나지 않고, 준비되지 않은 판을
「갱신 완료」 라 하지 않는다.**

SP 의 `backend/tests/architecture/test_deploy.py` 의 update 시험을 옮겼다(스크립트의 그 부분이
SP 의 것이다, 2026-12-08). deploy.sh 에서 함수를 꺼내 가짜 `apptainer` · `systemctl` · `curl` ·
`sleep` 과 함께 돌린다 — 진짜 서버 없이 차례를 본다. SIF 는 `version=` 한 줄을 든 글 파일이다.

  내리기 전에 — 판이 내려가면 멈춘다(ALLOW_DOWNGRADE=1 이면 통과), 새 판이 DB 를 모르면 멈춘다
  내린 뒤에 실패하면 직전 판으로 되돌리고 다시 켠다 · 같은 판을 다시 깔면 직전 판을 남긴다
  준비됨(/api/health/ready)이 설 때까지 되돌리기를 쥔다 — 503 이면 되돌리고 실패로 끝난다
  타이머를 멈추고 도는 주기 일이 끝나기를 기다린 뒤 내린다 — 마이그레이션이 없으면 안 기다린다
  끝나는 모든 길(끊김 · 실패)에서 멈춘 타이머를 되살린다 · 꺼 둔 워커는 되돌릴 때도 켜지 않는다
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DEPLOY = REPO / "deploy"

_no_bash = pytest.mark.skipif(
    shutil.which("bash") is None or os.name == "nt", reason="bash 가 있는 리눅스에서만"
)


def _piece(text: str, name: str) -> str:
    """deploy.sh 에서 함수 하나를 꺼낸다 — 스크립트 전체는 root · BUILD_INFO 를 요구한다."""
    one_line = re.search(rf"^{name}\(\)\s*\{{[^\n]*\}}$", text, re.M)
    if one_line:
        return one_line.group(0)
    block = re.search(rf"^{name}\(\)\s*\{{[^\n]*\n.*?^\}}$", text, re.M | re.S)
    assert block, f"deploy.sh 에 {name} 이 없습니다"
    return block.group(0)


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _version_of(path: Path) -> str:
    return path.read_text(encoding="utf-8").splitlines()[0].removeprefix("version=")


#: 유닛 이름 — deploy.sh 는 맨 위에서 slug 로 만든다(여기서는 그대로 준다).
_UNITS = {
    "SERVICE_NAME": "compcore",
    "WORKER_SERVICE_NAME": "compcore-worker",
    "SYNC_SERVICE_NAME": "compcore-sync",
    "METRICS_SERVICE_NAME": "compcore-metrics",
    "BACKUP_SERVICE_NAME": "compcore-backup",
    "CLEANUP_SERVICE_NAME": "compcore-cleanup",
}


def _update_world(
    tmp_path: Path,
    *,
    installed: str,
    bundle: str,
    db_known: bool = True,
    migrations: bool = True,
    allow_downgrade: bool = False,
    prev: str | None = None,
    tail: str = "update_preflight\necho PREFLIGHT_OK\n",
    extra_env: dict[str, str] | None = None,
    systemctl: str | None = None,
    curl: str | None = None,
    sleep: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """deploy.sh 의 update 조각을 가짜 도구로 돌린다. 가짜 apptainer 는 SIF 의 `version=` 줄을
    BUILD_INFO 로 읽고, `unknown_db` 가 든 이미지는 `alembic current` 에서 「Can't locate
    revision」 으로 실패한다. `alembic heads` 는 `migrations` 면 지금 판보다 앞선 머리를
    답한다."""
    text = (DEPLOY / "deploy.sh").read_text(encoding="utf-8")
    constants = [line for line in text.splitlines() if re.match(r"^UPDATE_[A-Z_]+=", line)]
    names = (
        "err",
        "info",
        "warn",
        "in_container",
        "installed_version",
        "is_downgrade",
        "update_preflight",
        "swap_sif",
        "update_rollback",
        "health_check",
        "update_timer_names",
        "update_pause_timers",
        "update_resume_timers",
        "update_wait_jobs",
        "update_on_exit",
        "update_arm_exit",
    )
    pieces = [_piece(text, name) for name in names]
    bin_dir, tools, install_dir, here = (
        tmp_path / n for n in ("bin", "tools", "inst", "here")
    )
    for one in (bin_dir, tools, install_dir, here):
        one.mkdir()
    for tool in (
        "sed",
        "grep",
        "tr",
        "chmod",
        "cat",
        "sort",
        "tail",
        "install",
        "mv",
        "rm",
        "seq",
        "find",
    ):
        found = shutil.which(tool)
        assert found, f"{tool} 이 없습니다"
        (tools / tool).symlink_to(found)
    log = tmp_path / "calls.log"
    head = "0042_next_step" if migrations else "0041_core_subscriptions"
    _stub(
        bin_dir / "apptainer",
        f"""shift
while [ "$1" = "--bind" ]; do shift 2; done
sif="$1"; shift
echo "apptainer $(basename "$sif") $*" >> "{log}"
case "$*" in
  *BUILD_INFO*) sed -n 's|^version=||p' "$sif" ;;
  *"alembic current"*) if grep -q unknown_db "$sif"; then
      echo "FAILED: Can't locate revision identified by '0099_future'" >&2; exit 255; fi
    echo "0041_core_subscriptions" ;;
  *"alembic heads"*) echo "{head} (head)" ;;
esac
""",
    )
    _stub(bin_dir / "systemctl", systemctl or f'echo "systemctl $*" >> "{log}"\n')
    _stub(bin_dir / "curl", curl or 'printf \'{"status":"ready"}\\n200\'\n')
    _stub(bin_dir / "sleep", sleep or "exit 0\n")
    (install_dir / "app.sif").write_text(f"version={installed}\n", encoding="utf-8")
    if prev is not None:
        (install_dir / "app.sif.prev").write_text(f"version={prev}\n", encoding="utf-8")
    (here / "app.sif").write_text(
        f"version={bundle}\n" + ("" if db_known else "unknown_db\n"), encoding="utf-8"
    )
    env = {
        "PATH": f"{bin_dir}:{tools}",
        "INSTALL_DIR": str(install_dir),
        "HERE": str(here),
        "VERSION": bundle,
        "OPERATOR": os.environ.get("USER") or "nobody",
        "APP_SLUG": "compcore",
        "APP_PORT": "8060",
        "ENV_FILE": str(tmp_path / ".env"),
        "FILESTORE_HOST_DIR": str(tmp_path),
        "LOG_HOST_DIR": str(tmp_path),
        "BACKUP_HOST_DIR": "",
        "WORKER_ENABLED": "1",
        **_UNITS,
        **({"ALLOW_DOWNGRADE": "1"} if allow_downgrade else {}),
        **(extra_env or {}),
    }
    script = (
        'set -euo pipefail\nas_op() { "$@"; }\n'
        + "\n".join([*constants, *pieces])
        + "\n"
        + tail
    )
    done = subprocess.run(
        [shutil.which("bash") or "bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, calls, install_dir


@_no_bash
@pytest.mark.parametrize(
    ("now", "bundle", "down"),
    [
        ("v0.37.2", "v0.37.1", True),
        ("v0.37.2", "v0.37.2", False),  # 다시 깐다
        ("v0.37.1", "v0.37.2", False),
        ("v0.37.9", "v0.37.10", False),  # 글자 차례가 아니라 판 차례
        ("", "v0.37.2", False),  # 모르면 막지 않는다
    ],
)
def test_판이_내려가는지는_판_차례로_본다(
    tmp_path: Path, now: str, bundle: str, down: bool
) -> None:
    tail = f'if is_downgrade "{now}" "{bundle}"; then echo DOWN; else echo UP; fi\n'
    done, _, _ = _update_world(tmp_path, installed="x", bundle="y", tail=tail)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == ("DOWN" if down else "UP")


@_no_bash
def test_판이_내려가면_내리기_전에_멈춘다(tmp_path: Path) -> None:
    done, calls, inst = _update_world(tmp_path, installed="v0.37.2", bundle="v0.37.1")
    assert done.returncode != 0
    assert "판이 내려갑니다: 지금 v0.37.2 → 이 번들 v0.37.1" in done.stderr
    assert not any(one.startswith("systemctl") for one in calls)  # 서비스는 그대로
    assert not (inst / "app.sif.new").exists()


@_no_bash
def test_ALLOW_DOWNGRADE_면_내리되_DB_를_모르면_멈춘다(tmp_path: Path) -> None:
    (tmp_path / "ok").mkdir()
    done, _, inst = _update_world(
        tmp_path / "ok", installed="v0.37.2", bundle="v0.37.1", allow_downgrade=True
    )
    assert done.returncode == 0 and "PREFLIGHT_OK" in done.stdout, done.stderr
    assert _version_of(inst / "app.sif.new") == "v0.37.1"

    (tmp_path / "ahead").mkdir()
    done, calls, inst = _update_world(
        tmp_path / "ahead",
        installed="v0.37.2",
        bundle="v0.37.1",
        allow_downgrade=True,
        db_known=False,
    )
    assert done.returncode != 0 and "지금 DB 를 열 수 없습니다" in done.stderr
    assert "Can't locate revision" in done.stderr and "서비스는 그대로" in done.stderr
    assert not (inst / "app.sif.new").exists() and _version_of(inst / "app.sif") == "v0.37.2"
    assert not any(one.startswith("systemctl") for one in calls)


@_no_bash
def test_사전_점검은_마이그레이션이_있는지_말한다(tmp_path: Path) -> None:
    (tmp_path / "none").mkdir()
    done, _, _ = _update_world(
        tmp_path / "none", installed="v0.37.1", bundle="v0.37.2", migrations=False
    )
    assert "DB 마이그레이션: 없음" in done.stdout, done.stdout
    (tmp_path / "some").mkdir()
    done, _, _ = _update_world(
        tmp_path / "some", installed="v0.37.1", bundle="v0.37.2", migrations=True
    )
    assert (
        "DB 마이그레이션: 있음 — 지금 0041_core_subscriptions → 0042_next_step" in done.stdout
    )


@_no_bash
def test_내린_뒤에_실패하면_직전_판으로_되돌리고_다시_켠다(tmp_path: Path) -> None:
    tail = (
        "update_preflight\n"
        "UPDATE_DOWN=1\ntrap update_rollback EXIT\n"
        "swap_sif\n"
        "false  # 마이그레이션이 실패했다\n"
    )
    done, calls, inst = _update_world(
        tmp_path, installed="v0.37.1", bundle="v0.37.2", tail=tail
    )
    assert done.returncode != 0
    assert "직전 판(v0.37.1)으로 되돌리고 다시 켭니다" in done.stderr
    assert "마이그레이션은 한 트랜잭션이라" in done.stderr
    assert _version_of(inst / "app.sif") == "v0.37.1"
    assert not (inst / "app.sif.new").exists()
    assert "systemctl start compcore" in calls and "systemctl start compcore-worker" in calls


@_no_bash
def test_꺼_둔_워커는_되돌릴_때도_켜지_않는다(tmp_path: Path) -> None:
    """대기 서버(WORKER_ENABLED=0) — 워커를 켜면 두 서버가 같은 큐를 집는다."""
    tail = "update_preflight\nUPDATE_DOWN=1\ntrap update_rollback EXIT\nswap_sif\nfalse\n"
    done, calls, _ = _update_world(
        tmp_path,
        installed="v0.37.1",
        bundle="v0.37.2",
        tail=tail,
        extra_env={"WORKER_ENABLED": "0"},
    )
    assert done.returncode != 0
    assert "systemctl start compcore" in calls
    assert "systemctl start compcore-worker" not in calls


@_no_bash
def test_같은_판을_다시_깔면_직전_판_보관을_덮지_않는다(tmp_path: Path) -> None:
    tail = "update_preflight\nswap_sif\n"
    done, _, inst = _update_world(
        tmp_path, installed="v0.37.2", bundle="v0.37.2", prev="v0.37.1", tail=tail
    )
    assert done.returncode == 0, done.stderr
    assert _version_of(inst / "app.sif.prev") == "v0.37.1"  # 그 앞 판이 남는다
    assert _version_of(inst / "app.sif") == "v0.37.2" and not (inst / "app.sif.new").exists()


#: cmd_update 가 부르지만 여기서는 할 일이 없는 단계 — 가짜로 바꾼다(`failing` 이면 실패).
_UPDATE_NOOPS = (
    "ensure_dirs",
    "sync_env_identity",
    "sync_env_paths",
    "run_notices",
    "render_service_unit",
    "setup_worker",
    "setup_mcp",
    "setup_sync_timer",
    "setup_metrics_timer",
    "setup_backup_timer",
    "setup_cleanup_timer",
    "setup_lb",
    "check_doe_dir",
)

#: 가짜 systemctl — 타이머가 켜 있는지 · oneshot 이 도는지를 파일로 든다.
#: `kill-on-<명령>-<유닛>` 이 있으면 처음 한 번 update 에 SIGTERM 을 보낸다(끊김).
_STATEFUL_SYSTEMCTL = r"""echo "systemctl $*" >> "$CALLS"
unit="${2:-}"; base="${unit%.*}"
timer="$STATE/timer-$base"; busy="$STATE/busy-$base"
case "$1" in
  is-active)
    case "$unit" in
      *.timer)
        if [ -f "$timer" ]; then echo active; else echo inactive; exit 3; fi ;;
      *.service)
        if [ -f "$busy" ]; then
          n=$(cat "$busy")
          if [ "$n" = "0" ]; then rm -f "$busy"; echo inactive; exit 3; fi
          [ "$n" -gt 0 ] && echo $((n - 1)) > "$busy"
          echo activating; exit 0
        fi
        echo inactive; exit 3 ;;
    esac ;;
  is-enabled)
    if [ -f "$STATE/enabled-$base" ]; then echo enabled; else echo disabled; exit 1; fi ;;
  stop) case "$unit" in *.timer) rm -f "$timer" ;; esac ;;
  start) case "$unit" in *.timer) : > "$timer" ;; esac ;;
esac
if [ -f "$STATE/kill-on-$1-$unit" ]; then
  rm -f "$STATE/kill-on-$1-$unit"; kill -TERM "$PPID"
fi
exit 0
"""

#: 가짜 sleep — `kill-on-sleep` 이 있으면 처음 한 번 update 에 SIGTERM 을 보낸다.
_KILLING_SLEEP = r"""if [ -f "$STATE/kill-on-sleep" ]; then
  rm -f "$STATE/kill-on-sleep"; kill -TERM "$PPID"
fi
exit 0
"""

_READY_CURL = r"""code="$(cat "$STATE/ready")"
printf '{"status":"x"}\n%s' "$code"
"""


def _full_update(
    tmp_path: Path,
    *,
    ready: str = "200",
    migrations: bool = True,
    timers: tuple[str, ...] = (),
    busy: dict[str, int] | None = None,
    extra_env: dict[str, str] | None = None,
    kill_on: tuple[str, ...] = (),
    failing: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """`cmd_update` 를 **통째로** 가짜 systemctl · curl · apptainer 로 돌린다.

    - `ready` — 준비됨(/api/health/ready)이 답할 상태 코드.
    - `timers` — 켜져 있는 타이머의 이름 꼬리(`backup` → `compcore-backup.timer`).
    - `busy` — 지금 도는 oneshot(꼬리 → 「activating」 으로 답할 횟수, -1 이면 끝없이).
    - `kill_on` — 그 명령이 처음 불릴 때 update 에 SIGTERM(`sleep` · `stop-<유닛>`).
    - `failing` — 실패하는 단계(`_UPDATE_NOOPS` 가운데).
    """
    state = tmp_path / "state"
    state.mkdir()
    for one in timers:
        (state / f"timer-compcore-{one}").write_text("", encoding="utf-8")
        (state / f"enabled-compcore-{one}").write_text("", encoding="utf-8")
    for one, times in (busy or {}).items():
        (state / f"busy-compcore-{one}").write_text(str(times), encoding="utf-8")
    (state / "ready").write_text(ready, encoding="utf-8")
    for one in kill_on:
        (state / f"kill-on-{one}").write_text("", encoding="utf-8")
    text = (DEPLOY / "deploy.sh").read_text(encoding="utf-8")
    noops = "\n".join(
        f"{name}() {{ {'return 1' if name in failing else ':'}; }}" for name in _UPDATE_NOOPS
    )
    tail = (
        f"{noops}\n"
        'run_migrations() { echo "MIGRATE" >> "$CALLS"; }\n'
        f"{_piece(text, 'cmd_update')}\ncmd_update\n"
    )
    (tmp_path / ".env").write_text("APP_SLUG=compcore\n", encoding="utf-8")
    return _update_world(
        tmp_path,
        installed="v0.37.1",
        bundle="v0.37.2",
        migrations=migrations,
        tail=tail,
        extra_env={
            "APP_NAME": "CompCore",
            "CALLS": str(tmp_path / "calls.log"),
            "STATE": str(state),
            **(extra_env or {}),
        },
        systemctl=_STATEFUL_SYSTEMCTL,
        curl=_READY_CURL,
        sleep=_KILLING_SLEEP,
    )


@_no_bash
def test_update_는_준비되지_않은_새_판을_되돌리고_실패로_끝난다(tmp_path: Path) -> None:
    """예전에는 `health_check || true` 라 — 503 · 기동하다 죽는 판도 「[OK] 갱신 완료」 를 찍고
    그대로 남았다."""
    done, calls, inst = _full_update(tmp_path, ready="503")
    assert done.returncode != 0
    assert "[OK] 갱신 완료" not in done.stdout
    assert "새 판(v0.37.2)이 준비되지 않았습니다" in done.stderr
    assert "직전 판(v0.37.1)으로 되돌리고 다시 켭니다" in done.stderr
    assert "마이그레이션은 적용된 채입니다" in done.stderr  # 이미 적용한 뒤에 되돌렸다
    assert _version_of(inst / "app.sif") == "v0.37.1"
    restarted = calls[calls.index("MIGRATE") :]
    down = restarted.index("systemctl stop compcore")
    assert "systemctl start compcore" in restarted[down:]


@_no_bash
def test_update_는_준비됨을_본_뒤에야_끝났다고_말한다(tmp_path: Path) -> None:
    done, calls, inst = _full_update(tmp_path, ready="200")
    assert done.returncode == 0, done.stderr
    assert "[OK] 갱신 완료" in done.stdout
    assert _version_of(inst / "app.sif") == "v0.37.2"
    assert _version_of(inst / "app.sif.prev") == "v0.37.1"
    assert "준비됨(/api/health/ready)을 기다립니다" in done.stdout
    assert "되돌리고" not in done.stderr and "MIGRATE" in calls


@_no_bash
def test_update_는_타이머를_멈추고_도는_백업이_끝나기를_기다린_뒤_내린다(
    tmp_path: Path,
) -> None:
    """03:00 백업의 pg_dump 가 표마다 AccessShareLock 을 쥔 채 돌면 마이그레이션의 ALTER TABLE
    이 그 뒤에서 서비스를 내린 채 기다린다. 타이머를 멈추고, 도는 것은 끝나기를 기다린 뒤
    내리고, 다 켠 뒤 멈췄던 타이머를 되살린다."""
    done, calls, _ = _full_update(tmp_path, timers=("backup", "sync"), busy={"backup": 2})
    assert done.returncode == 0, done.stderr
    stop_backup = calls.index("systemctl stop compcore-backup.timer")
    stop_sync = calls.index("systemctl stop compcore-sync.timer")
    down = calls.index("systemctl stop compcore")
    assert stop_backup < down and stop_sync < down
    asked = [
        i
        for i, one in enumerate(calls)
        if one == "systemctl is-active compcore-backup.service"
    ]
    assert len(asked) >= 3 and asked[-1] < down
    assert calls.index("MIGRATE") > down
    assert calls.index("systemctl start compcore-backup.timer") > calls.index("MIGRATE")
    assert calls.index("systemctl start compcore-sync.timer") > calls.index("MIGRATE")
    assert "systemctl start compcore-metrics.timer" not in calls  # 켜 있지 않던 것


@_no_bash
def test_update_는_도는_일이_안_끝나면_내리기_전에_멈추고_타이머를_되살린다(
    tmp_path: Path,
) -> None:
    done, calls, inst = _full_update(
        tmp_path,
        timers=("cleanup",),
        busy={"cleanup": -1},
        extra_env={"UPDATE_WAIT_SECONDS": "10"},
    )
    assert done.returncode != 0
    assert "지금 compcore-cleanup 이(가) 돌고 있습니다" in done.stderr
    assert "서비스는 그대로 돌고 있습니다" in done.stderr
    assert "systemctl stop compcore" not in calls and "MIGRATE" not in calls
    assert "systemctl start compcore-cleanup.timer" in calls  # 멈췄던 타이머를 되살렸다
    assert not (inst / "app.sif.new").exists() and _version_of(inst / "app.sif") == "v0.37.1"


@_no_bash
def test_update_는_마이그레이션이_없으면_도는_일을_기다리지_않는다(tmp_path: Path) -> None:
    done, calls, _ = _full_update(
        tmp_path, migrations=False, timers=("backup",), busy={"backup": -1}
    )
    assert done.returncode == 0, done.stderr
    assert "systemctl is-active compcore-backup.service" not in calls
    assert "systemctl stop compcore-backup.timer" in calls
    assert "systemctl start compcore-backup.timer" in calls


def test_update_는_내리기_전에_보고_내린_뒤에만_되돌리기를_건다() -> None:
    """덫(`update_on_exit`)은 타이머를 멈추기 **전에** 걸고 끝까지 둔다 — 되돌리기는
    `UPDATE_DOWN` 이 정한다(내리기 직전에 세우고 준비됨을 보면 내린다)."""
    body = _piece((DEPLOY / "deploy.sh").read_text(encoding="utf-8"), "cmd_update")
    arm = body.index("update_arm_exit")
    down = body.index("UPDATE_DOWN=1")
    stop = body.index('systemctl stop "$SERVICE_NAME"')
    assert (
        body.index("update_preflight") < arm < body.index("update_pause_timers") < down < stop
    )
    assert stop < body.index("swap_sif")
    gate = body.index('health_check "${UPDATE_READY_SECONDS:-120}"')
    assert body.index('systemctl start "$SERVICE_NAME"') < gate < body.index("UPDATE_DOWN=0")
    assert "trap - EXIT" not in body  # 뒤의 setup_* 가 실패해도 타이머는 되살린다
    assert "place_sif" not in body  # 새 SIF 는 내리기 전에 옆에 놓는다
    assert "health_check || true" not in body


@_no_bash
def test_update_가_기다리는_중에_끊겨도_타이머를_되살린다(tmp_path: Path) -> None:
    """도는 백업을 기다리는 동안 Ctrl-C · SIGTERM · ssh 끊김 — 서비스는 내리지 않았으므로
    되돌리지 않고, 멈춘 타이머는 되살린다(안 그러면 밤 백업이 다음 update 까지 안 돈다)."""
    done, calls, inst = _full_update(
        tmp_path, timers=("backup", "sync"), busy={"backup": -1}, kill_on=("sleep",)
    )
    assert done.returncode == 143, done.stderr
    assert "systemctl stop compcore" not in calls and "MIGRATE" not in calls
    assert "systemctl start compcore-backup.timer" in calls
    assert "systemctl start compcore-sync.timer" in calls
    assert _version_of(inst / "app.sif") == "v0.37.1"


@_no_bash
def test_update_가_워커를_멈추는_중에_끊기면_되돌리고_타이머를_되살린다(
    tmp_path: Path,
) -> None:
    done, calls, inst = _full_update(
        tmp_path, timers=("metrics",), kill_on=("stop-compcore-worker",)
    )
    assert done.returncode == 143, done.stderr
    assert "MIGRATE" not in calls
    after = calls[calls.index("systemctl stop compcore-worker") :]
    assert "systemctl start compcore" in after and "systemctl start compcore-worker" in after
    assert "systemctl start compcore-metrics.timer" in after
    assert _version_of(inst / "app.sif") == "v0.37.1"  # 바꾸기 전이었다 — 그대로


@_no_bash
def test_update_가_다시_켠_뒤의_단계에서_실패해도_타이머를_되살린다(tmp_path: Path) -> None:
    """준비됨을 본 뒤(되돌리기는 끝)의 실패 — 새 판은 그대로 두고 0 이 아닌 값으로 끝난다."""
    done, calls, inst = _full_update(tmp_path, timers=("sync",), failing=("setup_worker",))
    assert done.returncode != 0
    assert "[OK] 갱신 완료" not in done.stdout and "되돌리고" not in done.stderr
    assert calls.index("systemctl start compcore-sync.timer") > calls.index("MIGRATE")
    assert _version_of(inst / "app.sif") == "v0.37.2"
