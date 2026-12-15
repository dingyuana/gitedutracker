import os
import sys
import time
from datetime import date
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from app.services import mail_jobs


def _wait(job_id, timeout=5.0):
    deadline = time.time() + timeout
    job = None
    while time.time() < deadline:
        job = mail_jobs.get_mail_job(job_id)
        if job and job["status"] != "running":
            return job
        time.sleep(0.01)
    return job


def test_job_runs_in_background_with_progress():
    result = {"sent": 2, "skipped": 0, "failed": 0}
    seen = {}

    def fake_send(target_date, session=None, project_id=None, resend_all=False, progress_cb=None):
        seen["args"] = (target_date, project_id, resend_all)
        if progress_cb:
            progress_cb(1, 2, "张三")
            progress_cb(2, 2, "李四")
        return result

    fake_session = MagicMock()
    with patch.object(mail_jobs, "send_daily_comments", side_effect=fake_send), \
         patch.object(mail_jobs, "get_session", return_value=iter([fake_session])):
        job_id = mail_jobs.start_mail_job(date(2026, 12, 14), project_id=4, resend_all=True)
        job = _wait(job_id)

    assert job["status"] == "finished"
    assert job["result"] == result
    assert job["done"] == 2 and job["total"] == 2
    assert seen["args"] == (date(2026, 12, 14), 4, True)
    fake_session.close.assert_called_once()


def test_job_records_error_status():
    with patch.object(mail_jobs, "send_daily_comments", side_effect=RuntimeError("boom")), \
         patch.object(mail_jobs, "get_session", return_value=iter([MagicMock()])):
        job_id = mail_jobs.start_mail_job(date(2026, 12, 14))
        job = _wait(job_id)

    assert job["status"] == "error"
    assert "boom" in job["error"]


def test_is_mail_running_false_when_idle():
    assert mail_jobs.is_mail_running() is False
