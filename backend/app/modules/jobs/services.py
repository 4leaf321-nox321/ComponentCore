"""작업 로직 — 걸기(enqueue) · 집기(claim) · 돌리기(execute) · 조회.

`execute` 는 워커가 부르지만 **요청 안에서도 부를 수 있다**(`JOBS_INLINE`). 시험과 워커 없는
작은 설치가 그 길을 쓴다. 두 길이 같은 함수를 지나므로 "워커에서는 되는데 인라인에서는 안
되는" 차이가 안 생긴다.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.modules.accounts.models import User
from app.modules.jobs import registry
from app.modules.jobs.models import FINISHED, Artifact, Job, WorkerBeat
from app.modules.jobs.schemas import ArtifactOut, JobOut, StageOut
from app.modules.works.models import Work
from app.shared import filestore
from app.shared.errors import AppError, Forbidden, NotFound, code

logger = logging.getLogger(__name__)

#: 이보다 오래 `running` 인 작업은 워커가 죽은 것으로 보고 다시 건다(신호를 안 적는 옛 워커).
STALE_AFTER = timedelta(minutes=30)
MAX_ATTEMPTS = 2
#: 워커가 신호를 적는 간격 · 이만큼 끊기면 그 워커는 죽은 것으로 본다. 작업 하나가 몇 분
#: 걸려도 신호는 따로 도는 줄이 적으므로 짧게 잡아도 된다.
BEAT_EVERY = 15.0
WORKER_LOST_AFTER = timedelta(minutes=2)


def _now() -> datetime:
    return datetime.now(UTC)


# --- 조회 ---------------------------------------------------------------------


def artifacts_of(db: Session, job_id: uuid.UUID) -> list[Artifact]:
    return list(
        db.scalars(select(Artifact).where(Artifact.job_id == job_id).order_by(Artifact.kind))
    )


def job_out(db: Session, job: Job) -> JobOut:
    requester = db.get(User, job.requested_by_id) if job.requested_by_id else None
    work = db.get(Work, job.work_id) if job.work_id else None
    return JobOut(
        id=job.id,
        kind=job.kind,
        status=job.status,
        requested_by_id=job.requested_by_id,
        requested_by_name=requester.display_name if requester else None,
        work_id=job.work_id,
        work_name=work.name if work else None,
        options=job.options,
        progress=[StageOut(**one) for one in job.progress],
        summary=job.summary,
        error=job.error,
        artifacts=[ArtifactOut.model_validate(one) for one in artifacts_of(db, job.id)],
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        cancel_requested_at=job.cancel_requested_at,
    )


def get_job(db: Session, job_id: uuid.UUID) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise NotFound(code("JOBS", 1), "작업을 찾을 수 없습니다.")
    return job


def list_jobs(
    db: Session,
    *,
    requested_by: uuid.UUID | None,
    work_id: uuid.UUID | None,
    kind: str | None,
    status: str | None,
    limit: int,
    offset: int,
) -> tuple[list[Job], int]:
    query = select(Job)
    if requested_by is not None:
        query = query.where(Job.requested_by_id == requested_by)
    if work_id is not None:
        query = query.where(Job.work_id == work_id)
    if kind:
        query = query.where(Job.kind == kind)
    if status:
        query = query.where(Job.status == status)
    total = int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    rows = list(db.scalars(query.order_by(Job.created_at.desc()).limit(limit).offset(offset)))
    return rows, total


def get_artifact(db: Session, artifact_id: uuid.UUID) -> Artifact:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise NotFound(code("JOBS", 2), "작업물을 찾을 수 없습니다.")
    return artifact


def artifact_path(artifact: Artifact) -> Path:
    path = filestore.resolve(artifact.path)
    if not path.exists():
        raise NotFound(code("JOBS", 3), "작업물 파일이 저장소에 존재하지 않습니다.")
    return path


# --- 걸기 ---------------------------------------------------------------------


def enqueue(
    db: Session,
    *,
    kind: str,
    requested_by: User | None,
    work_id: uuid.UUID | None,
    input: dict[str, Any],
    options: dict[str, Any],
) -> Job:
    """작업을 건다. **종류가 등록돼 있는지 여기서 본다** — 워커가 집어 들고 나서 모르는
    종류라고 실패하면, 사람은 「왜 실패했나」 를 목록에서 찾아야 한다."""
    registry.resolve(kind)
    job = Job(
        kind=kind,
        status="queued",
        requested_by_id=requested_by.id if requested_by else None,
        work_id=work_id,
        input=input,
        options=options,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    if get_settings().jobs_inline:
        execute(db, job, worker_id="inline")
    return job


# --- 집기 ---------------------------------------------------------------------


def claim_next(db: Session, worker_id: str) -> Job | None:
    """queued 하나를 running 으로 바꿔 가져온다. 여러 워커가 같은 행을 집지 않게 잠근다.

    `SKIP LOCKED` — 다른 워커가 잠근 행은 건너뛴다. 이것이 없으면 두 번째 워커는 첫 워커가
    커밋할 때까지 서고, 워커를 늘린 뜻이 없어진다.
    """
    picked = db.execute(
        text(
            "SELECT id FROM jobs WHERE status = 'queued' "
            "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"
        )
    ).scalar()
    if picked is None:
        db.commit()
        return None
    db.execute(
        update(Job)
        .where(Job.id == picked)
        .values(
            status="running", worker_id=worker_id, started_at=_now(), attempts=Job.attempts + 1
        )
    )
    db.commit()
    job = db.get(Job, picked)
    assert job is not None
    return job


def requeue_stale(db: Session) -> int:
    """워커가 죽어 `running` 에 갇힌 작업을 되살린다. 시도 횟수를 넘긴 것은 실패로 적는다.

    죽은 것을 아는 길은 둘이다 — 그 워커의 **신호가 끊겼거나**(`workers.last_seen_at`, 2분),
    신호를 안 적는 워커(옛 워커 · 인라인)면 **너무 오래 돌았거나**(30분). 취소를 요청받은 채
    죽었으면 되살리지 않고 취소로 끝낸다."""
    now = _now()
    lost = {
        one.id
        for one in db.scalars(
            select(WorkerBeat).where(WorkerBeat.last_seen_at < now - WORKER_LOST_AFTER)
        )
    }
    seen = set(db.scalars(select(WorkerBeat.id)))
    stale = [
        job
        for job in db.scalars(select(Job).where(Job.status == "running"))
        if job.worker_id in lost
        or (
            job.worker_id not in seen
            and job.started_at is not None
            and job.started_at < now - STALE_AFTER
        )
    ]
    for job in stale:
        if job.cancel_requested_at is not None:
            job.status = "cancelled"
            job.error = "취소 요청 후 워커가 중단되었습니다."
            job.finished_at = now
        elif job.attempts >= MAX_ATTEMPTS:
            job.status = "failed"
            job.error = "워커가 응답하지 않아 중단되었습니다(재시도 한도 초과)."
            job.finished_at = _now()
        else:
            job.status = "queued"
            job.worker_id = None
            job.started_at = None
    db.commit()
    return len(stale)


# --- 취소 ---------------------------------------------------------------------


def require_cancel(db: Session, job: Job, user: User) -> None:
    """**건 사람 · 그 작업(work)의 주인 · 관리자**가 멈춘다. 보는 것(카탈로그에 실린 것은
    누구나 본다)과 멈추는 것은 다르다."""
    if user.is_system_admin or job.requested_by_id == user.id:
        return
    if _work_owner(db, job.work_id) == user.id:
        return
    raise Forbidden(code("JOBS", 6), "이 작업을 중지할 권한이 없습니다.")


def cancel(db: Session, job: Job) -> Job:
    """작업을 멈춘다 — **대기 중이면 바로 취소**, 도는 중이면 **취소를 요청**한다(워커가 다음
    단계에서 멈춘다). 이미 끝났으면 말한다.

    대기 → 취소는 **조건부로** 바꾼다(`status='queued'` 일 때만). 그 사이 워커가 집었으면 한
    줄도 안 바뀌고, 그때는 도는 작업으로 다룬다 — 안 그러면 워커가 도는 작업이 「취소됨」
    으로 적힌다."""
    if job.status in FINISHED:
        raise AppError(code("JOBS", 7), f"이미 종료된 작업입니다({job.status}).")
    now = _now()
    took = db.execute(
        update(Job)
        .where(Job.id == job.id, Job.status == "queued")
        .values(
            status="cancelled",
            finished_at=now,
            cancel_requested_at=now,
            error="취소되었습니다.",
        )
        .returning(Job.id)
    ).scalar()
    if not took:
        db.execute(
            update(Job)
            .where(
                Job.id == job.id, Job.status == "running", Job.cancel_requested_at.is_(None)
            )
            .values(cancel_requested_at=now)
        )
    db.commit()
    db.refresh(job)
    return job


def _cancel_requested(db: Session, job_id: uuid.UUID) -> bool:
    """다른 요청(사람)이 적은 취소를 본다 — 이 세션의 객체가 아니라 DB 를 읽는다."""
    return db.scalar(select(Job.cancel_requested_at).where(Job.id == job_id)) is not None


# --- 워커 신호 ------------------------------------------------------------------


def beat(
    db: Session,
    worker_id: str,
    *,
    state: str,
    current_job_id: uuid.UUID | None = None,
    hostname: str = "",
    pid: int = 0,
    version: str = "",
) -> None:
    """워커가 살아 있다고 적는다 — 없으면 줄을 만든다."""
    row = db.get(WorkerBeat, worker_id)
    if row is None:
        row = WorkerBeat(id=worker_id, hostname=hostname, pid=pid, version=version)
        db.add(row)
    row.state = state
    row.current_job_id = current_job_id
    row.last_seen_at = _now()
    db.commit()


#: 서버 화면에 보이는 워커 — 이보다 오래 소식이 없고 멈춘 워커는 목록에서 뺀다.
SHOWN_FOR = timedelta(days=1)
#: 워커 줄을 이만큼 남긴다 — 그보다 오래 소식이 없는 줄은 지운다(`prune_workers`).
KEPT_FOR = timedelta(days=7)


def prune_workers(db: Session) -> int:
    """오래 소식이 없는 워커 줄을 지운다 — **이 표는 이력이 아니라 신호판이다.**

    워커는 뜰 때마다 `host:pid` 줄을 하나 만든다(재시작 · 배포 · 개발의 watchfiles 마다).
    지우지 않으면 끝없이 는다 — 개발에서 4일에 280줄(2026-10-07). 화면은 하루치만
    보이므로(`SHOWN_FOR`) 일주일 지난 줄은 아무도 안 본다. 작업을 쥔 채 끊긴 워커의 작업은
    그보다 훨씬 먼저 `requeue_stale` 이 되살렸다(2분). 작업은 워커 줄을 가리키지 않는다
    (`jobs.worker_id` 는 글자다)."""
    gone = db.execute(delete(WorkerBeat).where(WorkerBeat.last_seen_at < _now() - KEPT_FOR))
    db.commit()
    return int(getattr(gone, "rowcount", 0) or 0)


def workers_overview(db: Session) -> dict[str, Any]:
    """서버 화면의 「워커」 — 워커마다 상태 · 마지막 신호 · 하는 일, 그리고 **줄**(대기 수 ·
    가장 오래 기다린 것 · 도는 것 · 멈추는 중)."""
    now = _now()
    rows = list(
        db.scalars(
            select(WorkerBeat)
            .where(
                (WorkerBeat.last_seen_at > now - SHOWN_FOR) | (WorkerBeat.state != "stopped")
            )
            .order_by(WorkerBeat.started_at.desc())
        )
    )
    workers = []
    for row in rows:
        silent = (now - row.last_seen_at).total_seconds()
        job = db.get(Job, row.current_job_id) if row.current_job_id else None
        state = row.state
        if state != "stopped" and silent > WORKER_LOST_AFTER.total_seconds():
            state = "lost"
        workers.append(
            {
                "id": row.id,
                "hostname": row.hostname,
                "pid": row.pid,
                "version": row.version,
                "state": state,
                "started_at": row.started_at,
                "last_seen_at": row.last_seen_at,
                "silent_seconds": round(silent, 1),
                "job": (
                    {
                        "id": str(job.id),
                        "kind": job.kind,
                        "status": job.status,
                        "started_at": job.started_at,
                        "step": (job.progress or [{}])[-1].get("detail")
                        if job.progress
                        else "",
                        "cancelling": job.cancel_requested_at is not None,
                    }
                    if job is not None and state in ("busy", "stopping")
                    else None
                ),
            }
        )
    oldest = db.scalar(select(func.min(Job.created_at)).where(Job.status == "queued"))
    counted: dict[str, int] = {
        str(status): int(many)
        for status, many in db.execute(
            select(Job.status, func.count())
            .where(Job.status.in_(("queued", "running")))
            .group_by(Job.status)
        ).all()
    }
    cancelling = int(
        db.scalar(
            select(func.count()).where(
                Job.status == "running", Job.cancel_requested_at.is_not(None)
            )
        )
        or 0
    )
    return {
        "workers": workers,
        "queue": {
            "queued": int(counted.get("queued", 0)),
            "running": int(counted.get("running", 0)),
            "cancelling": cancelling,
            "oldest_queued_seconds": round((now - oldest).total_seconds(), 1)
            if oldest
            else None,
        },
        "alive": sum(1 for one in workers if one["state"] in ("idle", "busy", "stopping")),
    }


# --- 돌리기 -------------------------------------------------------------------


def execute(db: Session, job: Job, *, worker_id: str) -> Job:
    """실행 함수를 부르고 결과를 적는다. **실패도 기록이다.**"""
    if job.status != "running":
        job.status = "running"
        job.worker_id = worker_id
        job.started_at = _now()
        job.attempts += 1
        db.commit()

    out_dir = filestore.new_dir("jobs", job.kind)
    job.output_dir = filestore.relative_to_root(out_dir)
    job.progress = []
    db.commit()

    def progress(name: str, millis: int, detail: str) -> None:
        # 새 리스트로 갈아 끼운다 — JSONB 는 제자리 변경을 못 알아챈다.
        job.progress = [*job.progress, {"name": name, "millis": millis, "detail": detail}]
        db.commit()
        # **단계마다 취소를 본다** — 사람이 멈추라고 했으면 여기서 멈춘다(돌던 계산을 자르지
        # 않고 단계 사이에서).
        if _cancel_requested(db, job.id):
            raise registry.Cancelled(detail or name)

    ending: dict[str, Any] = {}
    made: list[registry.ArtifactSpec] = []
    try:
        if _cancel_requested(db, job.id):
            raise registry.Cancelled("시작 전")
        outcome = registry.resolve(job.kind)(job.input, job.options, out_dir, progress)
    except registry.Cancelled as stop:
        ending = {
            "status": "cancelled",
            "error": f"취소되었습니다(중단 시점: {stop})." if str(stop) else "취소되었습니다.",
        }
        logger.info("작업 취소 (%s %s): %s", job.kind, job.id, stop)
    except registry.UserFacingError as failure:
        ending = {"status": "failed", "error": str(failure)}
        logger.warning("작업 실패 (%s %s): %s", job.kind, job.id, failure)
    except Exception as failure:
        ending = {
            "status": "failed",
            "error": f"실행 중 오류가 발생했습니다: {type(failure).__name__}: {failure}",
        }
        logger.exception("작업 중 예외 (%s %s)", job.kind, job.id)
    else:
        ending = {"status": "done", "summary": outcome.summary}
        made = list(outcome.artifacts)
    # **아직 내 작업일 때만 끝을 적는다**(ADR 0016 의 6). 신호가 끊겨 되살린 작업은 다른
    # 워커가 다시 집는다(`worker_id` 가 바뀐다). 옛 워커가 늦게 끝나 「끝났다」 로 덮으면,
    # 다시 도는 쪽이 아직 쓰는 결과를 끝난 것으로 읽는다(저절로 내보내기가 반쪽을 보낸다).
    mine = db.execute(
        update(Job)
        .where(Job.id == job.id, Job.worker_id == worker_id, Job.status == "running")
        .values(**ending, finished_at=_now())
        .execution_options(synchronize_session=False)
    )
    if not int(getattr(mine, "rowcount", 0) or 0):
        db.rollback()
        logger.warning(
            "작업 %s 은(는) 이제 이 워커(%s)의 것이 아닙니다 — 결과를 적지 않습니다",
            job.id,
            worker_id,
        )
        db.refresh(job)
        return job
    for spec in made:
        db.add(
            Artifact(
                job_id=job.id,
                work_id=job.work_id,
                owner_id=job.requested_by_id,
                kind=spec.kind,
                filename=spec.path.name,
                path=filestore.relative_to_root(spec.path),
                content_type=spec.content_type,
                size_bytes=spec.path.stat().st_size,
            )
        )
    db.commit()
    db.refresh(job)
    return job


def _is_promoted(db: Session, job_id: uuid.UUID) -> bool:
    """이 작업이 카탈로그(부품 · 지그 버전)에 실려 있나 — 그러면 누구나 본다."""
    from app.modules.jigs.models import JigVersion
    from app.modules.parts.models import PartVersion

    in_parts = db.scalar(select(PartVersion.id).where(PartVersion.job_id == job_id).limit(1))
    if in_parts is not None:
        return True
    in_jigs = db.scalar(select(JigVersion.id).where(JigVersion.job_id == job_id).limit(1))
    return in_jigs is not None


def _in_published_recipe(db: Session, artifact: Artifact) -> bool:
    """**올린 STEP**(`import_step`)을 가리키는 레시피가 공개되어 있나 — 카탈로그(부품 · 지그
    버전)나 **공개 DOE**(`visibility="read"`)에.

    올린 원본은 평가 작업의 결과물이 아니라 `_is_promoted` 로는 못 잡는다. 그래서 STEP 으로
    시작한 부품을 공용으로 올려도, 복사한 사람은 미리보기 · 저장 · DOE 에서 「남의 작업물」 로
    막혔다(2026-10-04). 공개한 형상의 원본이라 보여도 새는 것이 없다 — 평가된 STEP · DOE 의
    설계점 형상은 이미 누구나 본다. 공개 DOE 를 「내 것으로 복제」 하는 길도 이것으로
    열린다."""
    if artifact.kind != "import_step":
        return False
    from app.modules.doe.models import DoeStudy
    from app.modules.jigs.models import JigVersion
    from app.modules.parts.models import PartVersion

    key = {"nodes": [{"op": "import_step", "file": str(artifact.id)}]}
    in_parts = db.scalar(
        select(PartVersion.id).where(PartVersion.recipe.contains(key)).limit(1)
    )
    if in_parts is not None:
        return True
    in_jigs = db.scalar(select(JigVersion.id).where(JigVersion.recipe.contains(key)).limit(1))
    if in_jigs is not None:
        return True
    in_studies = db.scalar(
        select(DoeStudy.id)
        .where(DoeStudy.visibility == "read", DoeStudy.recipe.contains(key))
        .limit(1)
    )
    return in_studies is not None


def _work_owner(db: Session, work_id: uuid.UUID | None) -> uuid.UUID | None:
    if work_id is None:
        return None
    work = db.get(Work, work_id)
    return work.owner_id if work else None


def require_visible(db: Session, job: Job, user: User) -> None:
    """**작업(work)이 곧 공간이다.** 그 작업의 소유자(와 관리자)가 본다. 카탈로그에 승격된
    결과는 누구나 본다 — 부품 · 지그 화면이 그것을 내려받는다."""
    if user.is_system_admin or job.requested_by_id == user.id:
        return
    if _work_owner(db, job.work_id) == user.id:
        return
    if _is_promoted(db, job.id):
        return
    raise Forbidden(code("JOBS", 4), "이 작업을 조회할 권한이 없습니다.")


def require_artifact_visible(db: Session, artifact: Artifact, user: User) -> None:
    if user.is_system_admin or artifact.owner_id == user.id:
        return
    if _work_owner(db, artifact.work_id) == user.id:
        return
    if artifact.job_id is not None and _is_promoted(db, artifact.job_id):
        return
    if _in_published_recipe(db, artifact):
        return
    raise Forbidden(code("JOBS", 5), "이 작업물을 조회할 권한이 없습니다.")
