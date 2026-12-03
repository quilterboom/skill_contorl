"""任务状态机与冲突裁决。所有并发控制都收口在这里。"""
import json
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .cron import (
    CronParseError,
    fire_times_between,
    interval_times_between,
    next_fire_time,
)
from .models import ApiProfile, Runner, Schedule, Skill, TaskRun

logger = logging.getLogger(__name__)


def parse_params(raw):
    """解析参数 JSON，失败时返回空字典并记录日志。"""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
        logger.warning("参数 JSON 不是对象: %s", raw[:100])
        return {}
    except (ValueError, TypeError) as exc:
        logger.warning("参数 JSON 解析失败: %s (%s)", raw[:100], exc)
        return {}


def _can_admit(mutex_group):
    """检查全局并发上限与互斥组锁。调用方需持有事务。"""
    running_count = TaskRun.objects.filter(status=TaskRun.STATUS_RUNNING).count()
    if running_count >= settings.MAX_CONCURRENT_RUNS:
        return False, "全局并发已满"
    if mutex_group:
        conflict = TaskRun.objects.filter(
            mutex_group=mutex_group,
            status__in=[TaskRun.STATUS_PENDING, TaskRun.STATUS_RUNNING],
        ).exists()
        if conflict:
            return False, "互斥组有未完成的任务"
    return True, ""


def create_task(skill, *, schedule=None, trigger=TaskRun.TRIGGER_MANUAL, params=None,
                mutex_group="", timeout_seconds=None, max_retries=0, retry_of=None, attempt=0):
    """创建任务。返回 (task, None) 或 (None, 拒绝原因)。"""
    mutex_group = (mutex_group or "").strip() or f"skill:{skill_id(skill)}"
    params = params or {}
    with transaction.atomic():
        ok, reason = _can_admit(mutex_group)
        if not ok:
            return None, reason
        task = TaskRun.objects.create(
            skill=skill,
            schedule=schedule,
            trigger=trigger,
            mutex_group=mutex_group,
            params_json=json.dumps(params, ensure_ascii=False),
            timeout_seconds=timeout_seconds or (schedule.timeout_seconds if schedule else 3600),
            max_retries=max_retries if retry_of is None else 0,
            retry_of=retry_of,
            attempt=attempt,
        )
        return task, None


def skill_id(skill):
    return skill.pk


def fire_schedule(schedule, now=None):
    """触发一次定时任务。返回 (task, error_message)。"""
    now = now or timezone.now()
    params = parse_params(schedule.params_json)
    group = schedule.effective_mutex_group()
    task, reason = create_task(
        schedule.skill,
        schedule=schedule,
        trigger=TaskRun.TRIGGER_SCHEDULE,
        params=params,
        mutex_group=group,
        timeout_seconds=schedule.timeout_seconds,
        max_retries=schedule.max_retries,
    )
    if task is None:
        # 互斥/并发冲突时本次触发跳过，不重试堆积
        logger.info("定时任务 %s 本次跳过: %s", schedule.name, reason)
        return None, reason

    schedule.last_run_at = now
    schedule.next_run_at = compute_next_run(schedule, now)
    if schedule.kind == Schedule.KIND_ONCE:
        schedule.enabled = False
    schedule.save(update_fields=["last_run_at", "next_run_at", "enabled"])
    return task, None


def compute_next_run(schedule, now=None):
    """计算下次触发时间（aware datetime）。"""
    now = now or timezone.now()
    local_now = timezone.localtime(now)
    if schedule.kind == Schedule.KIND_ONCE:
        return schedule.run_at
    if schedule.kind == Schedule.KIND_INTERVAL:
        if schedule.interval_seconds < 1:
            raise CronParseError("间隔秒数必须 >= 1")
        return now + timedelta(seconds=schedule.interval_seconds)
    naive_next = next_fire_time(schedule.cron_expr, after=local_now.replace(tzinfo=None))
    try:
        return timezone.make_aware(naive_next, timezone.get_current_timezone())
    except Exception:
        return naive_next


MAX_TIMELINE_PER_SCHEDULE = 48
MAX_TIMELINE_TOTAL = 200


def today_timeline(schedules=None, now=None):
    """展开今天（本地时区）的所有定时触发点，按时间升序返回。

    返回 (events, truncated)。每个 event 含 schedule/skill/time/past/is_next。
    """
    now = now or timezone.now()
    local_now = timezone.localtime(now)
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    naive_start = day_start.replace(tzinfo=None)
    naive_end = day_end.replace(tzinfo=None)

    if schedules is None:
        schedules = Schedule.objects.select_related("skill", "skill__runner").all()

    raw = []
    for schedule in schedules:
        try:
            if schedule.kind == Schedule.KIND_CRON:
                times = fire_times_between(schedule.cron_expr, naive_start, naive_end)
            elif schedule.kind == Schedule.KIND_INTERVAL:
                anchor = (
                    timezone.localtime(schedule.next_run_at).replace(tzinfo=None)
                    if schedule.next_run_at else naive_start
                )
                times = interval_times_between(
                    anchor, schedule.interval_seconds, naive_start, naive_end
                )
            elif schedule.kind == Schedule.KIND_ONCE and schedule.run_at:
                run_at = timezone.localtime(schedule.run_at).replace(tzinfo=None)
                times = [run_at] if naive_start <= run_at < naive_end else []
            else:
                times = []
        except (CronParseError, ValueError, TypeError):
            times = []
        for item in times[:MAX_TIMELINE_PER_SCHEDULE]:
            raw.append((item, schedule))

    raw.sort(key=lambda pair: pair[0])
    truncated = len(raw) > MAX_TIMELINE_TOTAL
    raw = raw[:MAX_TIMELINE_TOTAL]

    events = []
    next_marked = False
    for naive, schedule in raw:
        try:
            aware = timezone.make_aware(naive, timezone.get_current_timezone())
        except Exception:
            aware = naive
        past = aware <= now
        is_next = False
        if not past and schedule.enabled and not next_marked:
            is_next = True
            next_marked = True
        events.append({
            "time": aware,
            "schedule": schedule,
            "skill": schedule.skill,
            "past": past,
            "is_next": is_next,
        })
    return events, truncated


def refresh_next_runs():
    """启动时或配置变更后，为启用的定时任务补齐 next_run_at。"""
    count = 0
    for schedule in Schedule.objects.filter(enabled=True):
        if schedule.kind == Schedule.KIND_ONCE and not schedule.run_at:
            logger.warning("单次任务 %s 未设置执行时间，跳过", schedule.name)
            continue
        # 只在从未设置过时补齐；已过期但未执行的任务交给 tick 立即触发
        if schedule.next_run_at is None:
            try:
                schedule.next_run_at = compute_next_run(schedule)
                schedule.save(update_fields=["next_run_at"])
                count += 1
            except Exception as exc:
                logger.warning("任务 %s 计算下次触发失败: %s", schedule.name, exc)
    return count


def run_scheduler_tick():
    """单次调度循环：扫描到期任务并触发。"""
    now = timezone.now()
    due = Schedule.objects.filter(enabled=True, next_run_at__isnull=False, next_run_at__lte=now)
    for schedule in due:
        try:
            fire_schedule(schedule, now)
        except Exception as exc:
            logger.exception("触发任务 %s 异常: %s", schedule.name, exc)
            # 异常时推进时间，避免每分钟重复报错
            try:
                schedule.next_run_at = compute_next_run(schedule, now)
                schedule.save(update_fields=["next_run_at"])
            except Exception:
                schedule.enabled = False
                schedule.save(update_fields=["enabled"])
    return due.count()


@transaction.atomic
def claim_task(runner_name):
    """Runner 原子领取一个任务。

    用条件 UPDATE 实现 CAS：只有 status=pending 且 runner 为空/自身时才能被领取。
    """
    try:
        runner = Runner.objects.select_for_update().get(name=runner_name, enabled=True)
    except Runner.DoesNotExist:
        return None, "Runner 不存在或已禁用"

    running = TaskRun.objects.filter(status=TaskRun.STATUS_RUNNING).count()
    if running >= settings.MAX_CONCURRENT_RUNS:
        return None, "全局并发已满"

    candidates = TaskRun.objects.filter(status=TaskRun.STATUS_PENDING).filter(
        # 退避中的重试任务不可领取
        Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=timezone.now())
    ).order_by("created_at")
    for task in candidates:
        if task.mutex_group:
            conflict = TaskRun.objects.filter(
                mutex_group=task.mutex_group, status=TaskRun.STATUS_RUNNING
            ).exists()
            if conflict:
                continue
        now = timezone.now()
        updated = TaskRun.objects.filter(
            pk=task.pk, status=TaskRun.STATUS_PENDING
        ).update(
            status=TaskRun.STATUS_RUNNING,
            runner=runner,
            started_at=now,
            attempt=task.attempt + 1,
        )
        if updated:
            task.refresh_from_db()
            return task, None
    return None, "暂无待执行任务"


def finish_task(run_id, *, exit_code=0, log_text="", error="", timed_out=False):
    """Runner 上报完成。失败时按退避生成重试任务。"""
    try:
        task = TaskRun.objects.get(run_id=run_id, status=TaskRun.STATUS_RUNNING)
    except TaskRun.DoesNotExist:
        return None, "任务不存在或状态不是执行中"

    now = timezone.now()
    status = TaskRun.STATUS_SUCCESS if exit_code == 0 and not timed_out else (
        TaskRun.STATUS_TIMEOUT if timed_out else TaskRun.STATUS_FAILED
    )
    task.status = status
    task.exit_code = exit_code
    task.log_text = (log_text or "")[:500000]
    task.error = (error or "")[:20000]
    task.finished_at = now
    task.save(update_fields=["status", "exit_code", "log_text", "error", "finished_at"])

    if status != TaskRun.STATUS_SUCCESS and task.attempt < task.max_retries:
        delay = settings.RETRY_BASE_DELAY * (2 ** (task.attempt - 1))
        retry, reason = create_task(
            task.skill,
            schedule=task.schedule,
            trigger=task.trigger,
            params=parse_params(task.params_json),
            mutex_group=task.mutex_group,
            timeout_seconds=task.timeout_seconds,
            max_retries=task.max_retries,
            retry_of=task,
            attempt=task.attempt,
        )
        if retry:
            retry.next_retry_at = now + timedelta(seconds=delay)
            retry.save(update_fields=["next_retry_at"])
            logger.info("任务 %s 失败，%s 秒后重试 #%s", task.id, delay, retry.id)
        else:
            logger.warning("任务 %s 重试被拒绝: %s", task.id, reason)
    return task, None


def cancel_task(task):
    """取消待执行或执行中的任务。"""
    if task.status not in (TaskRun.STATUS_PENDING, TaskRun.STATUS_RUNNING):
        return False
    task.status = TaskRun.STATUS_CANCELLED
    task.finished_at = timezone.now()
    task.save(update_fields=["status", "finished_at"])
    return True


def check_timeouts():
    """调度循环调用：把超时的 running 任务标记为 timeout 并触发重试。"""
    now = timezone.now()
    timed_out = 0
    for task in TaskRun.objects.filter(status=TaskRun.STATUS_RUNNING, started_at__isnull=False):
        elapsed = (now - task.started_at).total_seconds()
        if elapsed > task.timeout_seconds:
            finish_task(task.run_id, exit_code=-1, error="执行超时", timed_out=True)
            timed_out += 1
    # 到期的重试任务才能被领取
    ready = TaskRun.objects.filter(
        status=TaskRun.STATUS_PENDING, next_retry_at__isnull=False, next_retry_at__lte=now
    ).update(next_retry_at=None)
    return timed_out, ready


def active_api_profile():
    """返回当前启用的默认 AI 配置。"""
    profile = ApiProfile.objects.filter(enabled=True, is_default=True).first()
    if profile:
        return profile
    return ApiProfile.objects.filter(enabled=True).order_by("-updated_at").first()


def discover_skills(runner, payload):
    """Runner 上报 skill 清单，增量更新。返回新增/更新数量。"""
    created = updated = 0
    with transaction.atomic():
        seen = set()
        for item in payload:
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            try:
                root_index = max(0, int(item.get("root_index", 0)))
            except (ValueError, TypeError):
                root_index = 0
            seen.add((name, root_index))
            rel_path = str(item.get("path", name)).strip()
            values = dict(
                description=str(item.get("description", ""))[:5000],
                rel_path=rel_path,
                root_index=root_index,
                entry_command=str(item.get("command", ""))[:1000],
                entry_source=str(item.get("entry_source", Skill.ENTRY_CONVENTION))[:20],
                last_seen_at=timezone.now(),
                enabled=True,
            )
            obj, was_created = Skill.objects.update_or_create(
                runner=runner, name=name, root_index=root_index, defaults=values
            )
            if was_created:
                created += 1
            else:
                updated += 1
        # 本次未上报的 skill 标记为软下线（禁用），避免误触发
        if seen:
            stale = Skill.objects.filter(runner=runner)
            for name, root_index in seen:
                stale = stale.exclude(name=name, root_index=root_index)
            stale.update(enabled=False)
    return created, updated
