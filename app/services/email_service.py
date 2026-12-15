from __future__ import annotations

import logging
import smtplib
import time
from datetime import date
from email.mime.text import MIMEText
from typing import Callable, Optional

from sqlmodel import Session, select

from app.models import Assessment, Project, Student
from app.services.settings_service import get_effective_settings
from app.utils.text import strip_comment_label

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 2
MAX_CONSECUTIVE_FAILURES = 3


def _build_email(student: Student, assessments: list[Assessment],
                 project_names: Optional[dict[int, str]] = None) -> tuple[str, str]:
    """Build subject and HTML body for a student's daily email (comments only, no scores)."""
    date_str = assessments[0].date.isoformat()
    subject = f"GitHub 学习评估 - {date_str}"

    comments = [strip_comment_label(a.comment) for a in assessments if a.comment]
    if comments:
        comment_blocks = "".join(
            f'<blockquote style="margin:0.5rem 0;padding:0.75rem 1rem;'
            f'border-left:4px solid #4caf50;background:#f7faf7;color:#333;">'
            f'{c}</blockquote>'
            for c in comments
        )
    else:
        comment_blocks = '<p>今日暂无详细评语，请继续努力！</p>'

    body = f"""\
<html>
<body style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;line-height:1.7;color:#222;max-width:600px;margin:0 auto;">
<h2 style="color:#2e7d32;">🌱 {date_str} GitHub 学习评估</h2>
<p style="font-size:1rem;">{student.name} 同学，你好！</p>
{comment_blocks}
<hr style="border:none;border-top:1px solid #eee;">
<p style="color:#666;">无论进展如何，持续学习和动手实践本身就是最重要的。如果遇到什么困难，随时可以联系老师或同学交流，我们一起想办法解决！继续加油！🚀</p>
</body>
</html>
"""
    return subject, body


def _send_one(smtp_host: str, smtp_port: int, smtp_user: str, smtp_pass: str,
              smtp_from: str, to: str, subject: str, body: str) -> bool:
    """Send a single email with retry logic. Returns True on success."""
    msg = MIMEText(body, 'html', 'utf-8')
    msg['Subject'] = subject
    msg['From'] = smtp_from
    msg['To'] = to

    last_error: Optional[Exception] = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_from, [to], msg.as_string())
            return True
        except Exception as exc:
            last_error = exc
            logger.warning("SMTP send failed (attempt %d/%d) to %s: %s",
                           attempt, MAX_RETRIES, to, exc)
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SECONDS)
    return False


class _SmtpConnection:
    """整批复用一条 SMTP 连接，避免逐封新建连接触发服务商限流。

    连接被服务端断开时自动重连重试；整批由调用方在结束时 close()。
    """

    def __init__(self, host: str, port: int, user: str, password: str, sender: str):
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._sender = sender
        self._server: Optional[smtplib.SMTP] = None

    def _open(self) -> smtplib.SMTP:
        server = smtplib.SMTP(self._host, self._port, timeout=20)
        server.starttls()
        server.login(self._user, self._password)
        return server

    def _close(self) -> None:
        if self._server is not None:
            try:
                self._server.quit()
            except Exception:
                pass
            self._server = None

    def send(self, to: str, subject: str, body: str) -> bool:
        msg = MIMEText(body, 'html', 'utf-8')
        msg['Subject'] = subject
        msg['From'] = self._sender
        msg['To'] = to

        for attempt in range(1, MAX_RETRIES + 1):
            try:
                if self._server is None:
                    self._server = self._open()
                self._server.sendmail(self._sender, [to], msg.as_string())
                return True
            except Exception as exc:
                logger.warning("SMTP send failed (attempt %d/%d) to %s: %s",
                               attempt, MAX_RETRIES, to, exc)
                self._close()
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_DELAY_SECONDS)
        return False

    def close(self) -> None:
        self._close()


def send_daily_comments(target_date: date, session: Optional[Session] = None,
                        project_id: Optional[int] = None,
                        resend_all: bool = False,
                        progress_cb: Optional[Callable[[int, int, str], None]] = None) -> dict:
    """Send daily summary emails to all students with done assessments that haven't been emailed.

    Queries: Assessment.status='done' AND email_sent=false, JOIN Student for email.
    project_id 非空时只发送该项目当天的评测（按评测任务集体发送）。
    resend_all=True 时不过滤 email_sent，当天已发送过的学生也重新发送（全部发送模式）。
    Groups by student — one email per student per day (D25).
    Marks email_sent=true after successful send.

    Returns:
        {"sent": int, "skipped": int, "failed": int}
    """
    if session is None:
        from app.database import get_session
        session = next(get_session())

    settings = get_effective_settings(session)

    # Query done assessments, joined with Student
    conditions = [Assessment.status == 'done', Assessment.date == target_date]
    if not resend_all:
        conditions.append(Assessment.email_sent == False)
    if project_id is not None:
        conditions.append(Assessment.project_id == project_id)
    stmt = (
        select(Assessment, Student)
        .join(Student, Assessment.student_id == Student.id)
        .where(*conditions)
    )
    results = session.exec(stmt).all()

    from collections import defaultdict
    student_assessments: dict[int, tuple[Student, list[Assessment]]] = defaultdict(list)
    all_project_ids: set[int] = set()
    for assessment, student in results:
        student_assessments[student.id].append((student, assessment))
        all_project_ids.add(assessment.project_id)

    project_names: dict[int, str] = {
        p.id: p.name
        for p in session.exec(select(Project).where(Project.id.in_(all_project_ids))).all()
    }

    sent = 0
    skipped = 0
    failed = 0

    # 整批复用一条连接；服务商限流时连续失败 3 位即提前收手，剩余留待下次（email_sent 幂等）
    conn = _SmtpConnection(
        host=settings.smtp_host,
        port=settings.smtp_port,
        user=settings.smtp_user,
        password=settings.smtp_pass,
        sender=settings.smtp_from,
    )
    interval = float(getattr(settings, "smtp_send_interval", 0) or 0)
    pairs = list(student_assessments.items())
    total_students = len(pairs)
    processed = 0
    consecutive_failures = 0

    def report(student_name: str) -> None:
        if progress_cb is not None:
            progress_cb(processed, total_students, student_name)

    try:
        for idx, (student_id, entries) in enumerate(pairs):
            student = entries[0][0]
            assessments = [e[1] for e in entries]

            if not student.email:
                skipped += 1
                processed += 1
                report(student.name)
                continue

            subject, body = _build_email(student, assessments, project_names=project_names)
            success = conn.send(to=student.email, subject=subject, body=body)

            processed += 1
            if success:
                for a in assessments:
                    a.email_sent = True
                sent += 1
                consecutive_failures = 0
                report(student.name)
            else:
                failed += 1
                consecutive_failures += 1
                report(student.name)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    remaining = len(pairs) - idx - 1
                    failed += remaining
                    logger.error(
                        "SMTP 连续 %d 位学生发送失败，提前结束本轮；剩余 %d 位未尝试，稍后重试即可",
                        consecutive_failures, remaining,
                    )
                    break

            if interval > 0 and idx < len(pairs) - 1:
                time.sleep(interval)
    finally:
        conn.close()

    session.commit()

    return {
        "sent": sent,
        "skipped": skipped,
        "failed": failed,
    }


def send_student_comment(student_id: int, target_date: date,
                         session: Optional[Session] = None, force: bool = False) -> dict:
    """手动发送单个学生某天的评语邮件（邮件只含评语，不含分数）。

    force=True 时忽略 email_sent 标记重发；默认已发送过则跳过。
    """
    if session is None:
        from app.database import get_session
        session = next(get_session())

    student = session.get(Student, student_id)
    if student is None:
        return {"sent": False, "skipped": False, "error": "学生不存在"}
    if not student.email:
        return {"sent": False, "skipped": False, "error": "该学生未填写邮箱"}

    assessments = session.exec(
        select(Assessment).where(
            Assessment.student_id == student_id,
            Assessment.date == target_date,
            Assessment.status == 'done',
        )
    ).all()
    if not assessments:
        return {"sent": False, "skipped": False, "error": "该日期没有已完成的评语"}

    if all(a.email_sent for a in assessments) and not force:
        return {"sent": False, "skipped": True, "error": None}

    settings = get_effective_settings(session)
    subject, body = _build_email(student, assessments)
    ok = _send_one(
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        smtp_user=settings.smtp_user,
        smtp_pass=settings.smtp_pass,
        smtp_from=settings.smtp_from,
        to=student.email,
        subject=subject,
        body=body,
    )
    if not ok:
        return {"sent": False, "skipped": False, "error": "邮件发送失败，请检查 SMTP 配置"}

    for a in assessments:
        a.email_sent = True
    session.commit()
    return {"sent": True, "skipped": False, "error": None}
