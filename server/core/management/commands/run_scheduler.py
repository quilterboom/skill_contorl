"""独立调度进程：python manage.py run_scheduler。

与 Web 进程分离，避免多 worker 重复触发。用文件锁保证单实例。
"""
import atexit
import logging
import os
import signal
import sys
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from core.services import check_timeouts, refresh_next_runs, run_scheduler_tick

logger = logging.getLogger("scheduler")


class Command(BaseCommand):
    help = "运行定时调度循环（单实例）"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="只跑一次 tick 后退出（用于调试）")

    def handle(self, *args, **options):
        lock_path = Path(settings.BASE_DIR) / "data" / "scheduler.lock"
        if not lock_path.parent.exists():
            lock_path.parent.mkdir(parents=True)
        if lock_path.exists():
            pid = lock_path.read_text().strip()
            if pid and Path(f"/proc/{pid}").exists():
                self.stderr.write(f"调度器已在运行 (pid={pid})，退出。")
                return
            # macOS 无 /proc，退化为检查进程是否存在
            if pid and pid.isdigit() and _pid_alive(int(pid)):
                self.stderr.write(f"调度器已在运行 (pid={pid})，退出。")
                return

        lock_path.write_text(str(os.getpid()))

        def cleanup(*_):
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass

        atexit.register(cleanup)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        signal.signal(signal.SIGINT, lambda *_: sys.exit(0))

        refreshed = refresh_next_runs()
        self.stdout.write(self.style.SUCCESS(f"调度器启动，补齐 {refreshed} 个任务的触发时间"))

        if options["once"]:
            self._tick()
            return

        tick = settings.SCHEDULER_TICK
        last_cleanup = time.time()
        while True:
            try:
                self._tick()
                # 每 60 秒做一次心跳状态刷新
                if time.time() - last_cleanup > 60:
                    _refresh_runner_status()
                    last_cleanup = time.time()
            except Exception:
                logger.exception("调度循环异常")
            close_old_connections()
            time.sleep(tick)

    def _tick(self):
        timed_out, ready = check_timeouts()
        due = run_scheduler_tick()
        if due or timed_out or ready:
            logger.info("tick: 触发=%s 超时=%s 重试就绪=%s", due, timed_out, ready)


def _refresh_runner_status():
    """根据心跳时间刷新 Runner 在线状态。"""
    from core.models import Runner

    for runner in Runner.objects.all():
        expected = Runner.STATUS_ONLINE if runner.is_alive(settings.RUNNER_HEARTBEAT_TIMEOUT) else Runner.STATUS_OFFLINE
        if runner.status != expected:
            runner.status = expected
            runner.save(update_fields=["status"])


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
