import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from app.services import eval_jobs


class TestJobPruning:

    def test_finished_jobs_pruned_beyond_cap(self):
        saved = dict(eval_jobs._jobs)
        try:
            eval_jobs._jobs.clear()
            for i in range(60):
                eval_jobs._jobs[f"old{i:03d}"] = {
                    "status": "finished",
                    "started_at": f"2026-01-01T00:00:{i:02d}+00:00",
                }
            eval_jobs._jobs["running1"] = {
                "status": "scoring",
                "started_at": "2026-01-01T00:00:00+00:00",
            }

            eval_jobs._prune_finished_jobs()

            finished_left = [
                j for j in eval_jobs._jobs.values()
                if j.get("status") in ("finished", "error")
            ]
            assert len(finished_left) == eval_jobs._MAX_FINISHED_JOBS
            assert "running1" in eval_jobs._jobs, "进行中的任务不得被淘汰"
            assert "old000" not in eval_jobs._jobs, "最旧的完成任务应被淘汰"
            assert "old059" in eval_jobs._jobs, "最新的完成任务应保留"
        finally:
            eval_jobs._jobs.clear()
            eval_jobs._jobs.update(saved)

    def test_prune_noop_below_cap(self):
        saved = dict(eval_jobs._jobs)
        try:
            eval_jobs._jobs.clear()
            for i in range(5):
                eval_jobs._jobs[f"j{i}"] = {
                    "status": "finished",
                    "started_at": f"2026-01-01T00:0{i}:00+00:00",
                }
            eval_jobs._prune_finished_jobs()
            assert len(eval_jobs._jobs) == 5
        finally:
            eval_jobs._jobs.clear()
            eval_jobs._jobs.update(saved)
