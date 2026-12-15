from __future__ import annotations

import logging
import threading
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from app.database import get_session
from app.services.email_service import send_daily_comments

logger = logging.getLogger(__name__)

_jobs: dict = {}
_lock = threading.Lock()
_MAX_FINISHED_JOBS = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prune_finished_jobs() -> None:
    """已完成任务超上限时淘汰最旧的，进行中的不受影响。"""
    finished = sorted(
        ((jid, j) for jid, j in _jobs.items()
         if j.get("status") in ("finished", "error")),
        key=lambda kv: kv[1].get("started_at", ""),
    )
    for jid, _ in finished[:max(0, len(finished) - _MAX_FINISHED_JOBS)]:
        del _jobs[jid]


def start_mail_job(target_date: date, project_id: Optional[int] = None,
                   resend_all: bool = False) -> str:
    """后台线程发送评语邮件：HTTP 请求立即返回，不阻塞其它任务。"""
    job_id = uuid.uuid4().hex[:12]
    with _lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "date": str(target_date),
            "project_id": project_id,
            "resend_all": resend_all,
            "done": 0,
            "total": 0,
            "current": "",
            "started_at": _now(),
        }
        _prune_finished_jobs()

    def progress_cb(done: int, total: int, current: str) -> None:
        with _lock:
            job = _jobs.get(job_id)
            if job is not None:
                job["done"] = done
                job["total"] = total
                job["current"] = current

    def worker() -> None:
        session = next(get_session())
        try:
            result = send_daily_comments(
                target_date,
                session=session,
                project_id=project_id,
                resend_all=resend_all,
                progress_cb=progress_cb,
            )
            with _lock:
                job = _jobs.get(job_id)
                if job is not None:
                    job["status"] = "finished"
                    job["result"] = result
                    job["current"] = ""
        except Exception as exc:
            logger.exception("邮件发送任务失败 job=%s", job_id)
            with _lock:
                job = _jobs.get(job_id)
                if job is not None:
                    job["status"] = "error"
                    job["error"] = str(exc)
        finally:
            session.close()

    threading.Thread(target=worker, daemon=True).start()
    return job_id


def get_mail_job(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def is_mail_running() -> bool:
    with _lock:
        return any(job.get("status") == "running" for job in _jobs.values())
