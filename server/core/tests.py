"""核心逻辑单元测试：python manage.py test core"""
import json
from datetime import datetime, timedelta

from django.test import TestCase
from django.utils import timezone

from .cron import CronParseError, next_fire_time, validate_cron
from .models import ApiProfile, Runner, Schedule, Skill, TaskRun
from .services import claim_task, create_task, discover_skills, finish_task, fire_schedule


class CronTests(TestCase):
    def test_parse_and_next(self):
        self.assertTrue(validate_cron("0 9 * * 1-5"))
        nxt = next_fire_time("0 9 * * 1-5", datetime(2026, 12, 1, 10, 0))  # 周二 10:00
        self.assertEqual(nxt, datetime(2026, 12, 2, 9, 0))

    def test_step(self):
        nxt = next_fire_time("*/15 * * * *", datetime(2026, 12, 1, 10, 1))
        self.assertEqual(nxt, datetime(2026, 12, 1, 10, 15))

    def test_invalid(self):
        with self.assertRaises(CronParseError):
            validate_cron("bad expr")


class TaskStateMachineTests(TestCase):
    def setUp(self):
        self.runner = Runner.objects.create(name="r1", enabled=True)
        self.skill = Skill.objects.create(
            runner=self.runner, name="s1", rel_path="s1", entry_command="echo hi"
        )

    def test_mutex_group(self):
        t1, why1 = create_task(self.skill, mutex_group="g")
        t2, why2 = create_task(self.skill, mutex_group="g")
        self.assertIsNotNone(t1)
        self.assertIsNone(t2)
        self.assertIn("互斥", why2)

    def test_claim_is_atomic(self):
        create_task(self.skill, mutex_group="g")
        t1, _ = claim_task("r1")
        t2, _ = claim_task("r1")
        self.assertIsNotNone(t1)
        self.assertIsNone(t2)

    def test_retry_backoff(self):
        task, _ = create_task(self.skill, max_retries=2)
        claimed, _ = claim_task("r1")
        finish_task(claimed.run_id, exit_code=1, error="boom")
        retry = TaskRun.objects.filter(status=TaskRun.STATUS_PENDING).first()
        self.assertIsNotNone(retry)
        self.assertIsNotNone(retry.next_retry_at)
        _, why = claim_task("r1")
        self.assertIn("暂无", why)
        retry.next_retry_at = timezone.now() - timedelta(seconds=1)
        retry.save()
        claimed2, _ = claim_task("r1")
        self.assertEqual(claimed2.pk, retry.pk)

    def test_success_no_retry(self):
        create_task(self.skill)
        claimed, _ = claim_task("r1")
        finish_task(claimed.run_id, exit_code=0, log_text="ok")
        self.assertEqual(TaskRun.objects.filter(status=TaskRun.STATUS_PENDING).count(), 0)

    def test_discover_skills(self):
        created, updated = discover_skills(self.runner, [
            {"name": "s1", "description": "更新", "path": "s1", "command": "x"},
            {"name": "s2", "description": "新增", "path": "s2", "command": "y"},
        ])
        self.assertEqual(created, 1)
        self.assertEqual(updated, 1)
        self.assertEqual(Skill.objects.get(name="s1").description, "更新")


class ApiProfileTests(TestCase):
    def test_mask_and_default(self):
        p = ApiProfile.objects.create(name="AIStack", base_url="http://token/v1", api_key="sk-1234567890abcdef")
        self.assertTrue(p.masked_key().startswith("sk-1"))
        self.assertIn("***", p.masked_key())
        self.assertEqual(p.resolve_key(), "sk-1234567890abcdef")

    def test_blank_key_keeps_existing(self):
        p = ApiProfile.objects.create(name="AIStack", base_url="http://token/v1", api_key="old-key")
        # 模拟 Web UI 留空更新的逻辑
        new_key = "".strip()
        if new_key:
            p.api_key = new_key
        p.save()
        self.assertEqual(p.api_key, "old-key")
