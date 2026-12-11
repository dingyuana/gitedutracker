from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from openai import APIError, RateLimitError
from sqlmodel import Session, select

from app.models import Assessment, ScoringConfig
from app.services.ai_scoring_service import LLMInvalidResponse, score_student
from app.services.scoring_engine import (
    compute_final, derive_schedule_adjustment, derive_volume_score,
)
from app.services.settings_service import get_effective_settings


RETRY_DELAY_REPO_PULL_HOURS = 1
RETRY_DELAY_LLM_HOURS = 2
MAX_RETRY_ATTEMPTS = 5


def _find_assessment(session: Session, student_id: int, ctx_dict: dict,
                     eval_type: str, target_date: Optional[date]):
    q = select(Assessment).where(
        Assessment.student_id == student_id,
        Assessment.date == (target_date or ctx_dict.get("date")),
        Assessment.eval_type == eval_type,
    )
    proj_id = ctx_dict.get("project_id")
    if proj_id is not None:
        q = q.where(Assessment.project_id == proj_id)
    return session.exec(q).first()


def arm_retry(assessment: Assessment, reason: str) -> None:
    """按失败原因安排下次重试；超过上限则转人工处理，避免无效仓库被无限重试。"""
    assessment.fail_reason = reason
    if assessment.attempts >= MAX_RETRY_ATTEMPTS:
        assessment.status = "needs_manual"
        assessment.next_retry_at = None
        return
    # 同步类失败（仓库地址/网络）只等 1 小时；只有 LLM 失败等 2 小时
    hours = (RETRY_DELAY_LLM_HOURS if reason == "llm"
             else RETRY_DELAY_REPO_PULL_HOURS)
    assessment.status = "failed"
    assessment.next_retry_at = datetime.now(timezone.utc) + timedelta(hours=hours)


def _attempt_score(
    student_id: int,
    context: str,
    session: Session,
    settings,
    target_date: Optional[date] = None,
) -> bool:
    """尝试一次评分，含 3 次重试（指数退避 1s, 2s）。

    成功  → 更新 Assessment(status='done') 并返回 True
    3 次均失败 → Assessment(status='failed', next_retry_at=now+2h, saved_context_json=context) 并返回 False
    """
    max_attempts = 3
    ctx_dict = json.loads(context) if isinstance(context, str) else context
    eval_type = ctx_dict.get("eval_mode") or "diff"

    for attempt in range(1, max_attempts + 1):
        try:
            subscores = score_student(ctx_dict, settings)

            config = session.exec(select(ScoringConfig)).first()
            if config is None:
                from app.models import ScoringConfig as _DefaultConfig
                config = _DefaultConfig()

            subscores["loc"] = ctx_dict.get("loc_additions", 0) + ctx_dict.get("loc_deletions", 0)
            engine_input = {
                "loc": subscores["loc"],
                "volume": subscores.get("volume"),
                "quality": subscores.get("quality_score", 0),
                "match": subscores.get("match_score", 0),
                "schedule_status": subscores.get("schedule_status", "ontime"),
                "bonus": subscores.get("bonus", 0),
            }
            total_score = compute_final(engine_input, config)

            assessment = _find_assessment(session, student_id, ctx_dict, eval_type, target_date)
            if assessment is None:
                return False

            assessment.status = "done"
            assessment.fail_reason = None
            assessment.next_retry_at = None
            assessment.quality_score = subscores.get("quality_score")
            assessment.match_score = subscores.get("match_score")
            assessment.volume_score = derive_volume_score(engine_input, config)
            assessment.schedule_status = subscores.get("schedule_status", "ontime")
            assessment.schedule_adjustment = derive_schedule_adjustment(engine_input, config)
            assessment.total_score = total_score
            assessment.bonus_score = subscores.get("bonus")
            assessment.comment = subscores.get("comment", "")
            assessment.attempts += 1
            assessment.evaluated_at = datetime.now(timezone.utc)
            assessment.saved_context_json = context

            session.commit()
            return True

        except Exception as e:
            if attempt == max_attempts:
                assessment = _find_assessment(session, student_id, ctx_dict, eval_type, target_date)
                if assessment is None:
                    return False

                assessment.attempts += 1
                assessment.saved_context_json = context
                arm_retry(assessment, "llm")
                session.commit()
                return False
            time.sleep(2 ** (attempt - 1))

    return False


SYNC_FAIL_REASONS = ("repo_pull", "github_network")


def retry_failed_assessments(session: Optional[Session] = None) -> int:
    """查询所有 status='failed' 且 next_retry_at <= now 的 Assessment 并重试。

    同步类失败（仓库地址/网络）必须重新抓取 GitHub 活动数据，不能拿旧上下文重算，
    否则会把网络问题固化成 0 分。返回本次尝试重试的总条数，与 SPEC 接口契约一致。
    """
    if session is None:
        from app.database import get_session
        session = next(get_session())

    settings = get_effective_settings(session)

    now = datetime.now(timezone.utc)

    assessments = session.exec(
        select(Assessment).where(
            Assessment.status == "failed",
            Assessment.next_retry_at.isnot(None),
            Assessment.next_retry_at <= now,
        )
    ).all()

    resync_targets: set[tuple[date, str]] = set()
    for assessment in assessments:
        if assessment.fail_reason in SYNC_FAIL_REASONS:
            assessment.attempts += 1
            session.add(assessment)
            resync_targets.add((assessment.date, assessment.eval_type or "diff"))
            continue
        if assessment.saved_context_json is None:
            continue

        _attempt_score(
            assessment.student_id,
            assessment.saved_context_json,
            session,
            settings,
            target_date=assessment.date,
        )

    if resync_targets:
        session.commit()
        from app.services.pipeline import run_today
        for target_date, eval_mode in sorted(resync_targets):
            try:
                run_today(target_date, session=session, eval_mode=eval_mode, only_missing=True)
            except Exception as e:
                logging.warning("同步类失败重试仍失败 (%s, %s): %s", target_date, eval_mode, e)

    return len(assessments)
