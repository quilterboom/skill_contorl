"""核心逻辑单元测试：python manage.py test core"""
import importlib.util
import io
import json
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path

from django.test import Client, TestCase
from django.utils import timezone

from .cron import (
    CronParseError,
    fire_times_between,
    interval_times_between,
    next_fire_time,
    validate_cron,
)
from .models import ApiProfile, Runner, Schedule, Skill, TaskRun
from .services import (
    claim_task,
    create_task,
    discover_skills,
    finish_task,
    fire_schedule,
    today_timeline,
)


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


class FolderPickerTests(TestCase):
    def test_list_dirs_including_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / ".workbuddy").mkdir()
            (base / "normal").mkdir()
            (base / "a_file.txt").write_text("x", encoding="utf-8")
            resp = Client().get("/api/fs/dirs/", {"path": tmp})
            data = resp.json()
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(data["ok"])
            names = [d["name"] for d in data["dirs"]]
            self.assertIn(".workbuddy", names)
            self.assertIn("normal", names)
            self.assertNotIn("a_file.txt", names)

    def test_invalid_path_returns_error(self):
        resp = Client().get("/api/fs/dirs/", {"path": "/definitely/not/a/real/folder/xyz"})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()["ok"])

    def test_runner_page_has_picker(self):
        resp = Client().get("/runners/")
        html = resp.content.decode("utf-8")
        self.assertEqual(resp.status_code, 200)
        self.assertIn('id="folderPicker"', html)
        self.assertIn('data-folder-picker="skills_roots"', html)


class TimelineTests(TestCase):
    def setUp(self):
        self.runner = Runner.objects.create(name="timeline-runner")
        self.skill = Skill.objects.create(
            name="timeline-skill", runner=self.runner, rel_path="timeline"
        )

    def test_cron_range(self):
        times = fire_times_between(
            "0,30 9-10 * * *",
            datetime(2026, 12, 3, 0, 0),
            datetime(2026, 12, 4, 0, 0),
        )
        self.assertEqual(len(times), 4)
        self.assertEqual(times[0], datetime(2026, 12, 3, 9, 0))
        self.assertEqual(times[-1], datetime(2026, 12, 3, 10, 30))

    def test_interval_range(self):
        times = interval_times_between(
            datetime(2026, 12, 3, 8, 0),
            3600,
            datetime(2026, 12, 3, 9, 10),
            datetime(2026, 12, 3, 11, 0),
        )
        self.assertEqual(times, [
            datetime(2026, 12, 3, 10, 0),
        ])

    def test_schedules_page_has_no_legacy_table(self):
        schedule = Schedule.objects.create(
            name="明天的单次任务", skill=self.skill, kind=Schedule.KIND_ONCE,
            run_at=timezone.now() + timedelta(days=1), enabled=True,
        )
        html = Client().get("/schedules/").content.decode("utf-8")
        self.assertNotIn("已有任务", html)
        self.assertIn("今日时间线", html)
        self.assertIn(f"/schedules/{schedule.pk}/delete/", html)
        self.assertIn("今天没有触发点", html)

    def test_today_timeline_order_and_next(self):
        Schedule.objects.create(
            name="早上九点", skill=self.skill, kind=Schedule.KIND_CRON,
            cron_expr="0 9 * * *", enabled=True,
        )
        Schedule.objects.create(
            name="八点半", skill=self.skill, kind=Schedule.KIND_CRON,
            cron_expr="30 8 * * *", enabled=True,
        )
        now = timezone.make_aware(
            datetime(2026, 12, 3, 7, 0), timezone.get_current_timezone()
        )
        events, truncated = today_timeline(now=now)
        self.assertFalse(truncated)
        self.assertEqual(len(events), 2)
        self.assertLess(events[0]["time"], events[1]["time"])
        self.assertFalse(events[0]["past"])
        self.assertTrue(events[0]["is_next"])
        self.assertFalse(events[1]["is_next"])


class CliTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        path = Path(__file__).resolve().parent.parent / "skillctl.py"
        spec = importlib.util.spec_from_file_location("skillctl_under_test", path)
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def run_cli(self, argv):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = self.cli.main(argv)
        return code, json.loads(buffer.getvalue())

    def test_list_and_create_schedule(self):
        runner = Runner.objects.create(name="cli-test-runner")
        skill = Skill.objects.create(
            name="cli-test-skill", runner=runner, rel_path="cli-test"
        )
        code, result = self.run_cli(["--compact", "list", "skills"])
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["count"], 1)

        code, result = self.run_cli([
            "--compact", "schedule", "add",
            "--name", "CLI测试任务", "--skill", "cli-test-skill",
            "--cron", "0 9 * * 1-5", "--params", '{"a":1}',
        ])
        self.assertEqual(code, 0)
        created = result["data"]["created"]
        self.assertEqual(created["cron_expr"], "0 9 * * 1-5")
        self.assertEqual(created["params_json"], '{"a": 1}')
        self.assertEqual(Schedule.objects.count(), 1)

    def test_manual_run_and_error(self):
        runner = Runner.objects.create(name="cli-test-runner-2")
        skill = Skill.objects.create(
            name="cli-test-skill-2", runner=runner, rel_path="cli-test-2"
        )
        code, result = self.run_cli([
            "task", "run", "--skill", str(skill.pk), "--params", '{"x":1}'
        ])
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["created"]["trigger"], TaskRun.TRIGGER_API)
        code, result = self.run_cli(["schedule", "add", "--name", "x", "--skill", "不存在"])
        self.assertEqual(code, 2)
        self.assertFalse(result["ok"])
