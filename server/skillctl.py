#!/usr/bin/env python3
"""Skill 控制台 CLI：供其他 AI / 脚本获取与配置任务。

所有输出为 JSON：成功 {"ok": true, "data": ...}，失败 {"ok": false, "error": ...}。
退出码：0 成功，1 运行时错误，2 参数/校验错误。

示例：
    python skillctl.py list schedules
    python skillctl.py schedule add --name 日报 --skill wechat-copy-illustrator --cron "0 9 * * 1-5"
    python skillctl.py task run --skill wechat-copy-illustrator --params '{"topic":"AI"}'
    python skillctl.py task logs <run_id>
"""
import argparse
import json
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402
from django.utils.dateparse import parse_datetime  # noqa: E402

from core.cron import CronParseError, validate_cron  # noqa: E402
from core.models import ApiProfile, Runner, Schedule, Skill, TaskRun  # noqa: E402
from core.services import (  # noqa: E402
    cancel_task,
    compute_next_run,
    create_task,
    fire_schedule,
)

COMPACT = False


class CliError(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def emit(payload):
    if COMPACT:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    print(text)


def iso(value):
    return value.isoformat() if value else None


def serialize_skill(s):
    return {
        "id": s.pk,
        "name": s.name,
        "runner": s.runner.name,
        "runner_id": s.runner_id,
        "root_index": s.root_index,
        "rel_path": s.rel_path,
        "description": s.description,
        "command": s.effective_command(),
        "entry_source": s.entry_source,
        "enabled": s.enabled,
    }


def serialize_runner(r):
    return {
        "id": r.pk,
        "name": r.name,
        "machine_id": r.machine_id,
        "skills_roots": r.root_list(),
        "status": r.status,
        "enabled": r.enabled,
        "last_heartbeat": iso(r.last_heartbeat),
    }


def serialize_schedule(s):
    return {
        "id": s.pk,
        "name": s.name,
        "skill_id": s.skill_id,
        "skill": s.skill.name,
        "runner": s.skill.runner.name,
        "kind": s.kind,
        "cron_expr": s.cron_expr,
        "interval_seconds": s.interval_seconds,
        "run_at": iso(s.run_at),
        "params_json": s.params_json,
        "mutex_group": s.effective_mutex_group(),
        "max_retries": s.max_retries,
        "timeout_seconds": s.timeout_seconds,
        "enabled": s.enabled,
        "last_run_at": iso(s.last_run_at),
        "next_run_at": iso(s.next_run_at),
    }


def serialize_task(t):
    return {
        "id": t.pk,
        "run_id": str(t.run_id),
        "skill_id": t.skill_id,
        "skill": t.skill.name,
        "schedule_id": t.schedule_id,
        "status": t.status,
        "trigger": t.trigger,
        "mutex_group": t.mutex_group,
        "params_json": t.params_json,
        "attempt": t.attempt,
        "max_retries": t.max_retries,
        "exit_code": t.exit_code,
        "error": t.error,
        "created_at": iso(t.created_at),
        "started_at": iso(t.started_at),
        "finished_at": iso(t.finished_at),
    }


def serialize_api(p):
    return {
        "id": p.pk,
        "name": p.name,
        "protocol": p.protocol,
        "base_url": p.base_url,
        "masked_key": p.masked_key(),
        "api_key_env": p.api_key_env,
        "model": p.model,
        "enabled": p.enabled,
        "is_default": p.is_default,
    }


def resolve_skill(value, runner_name=None):
    qs = Skill.objects.select_related("runner").all()
    if runner_name:
        qs = qs.filter(runner__name=runner_name)
    value = str(value)
    if value.isdigit():
        obj = qs.filter(pk=int(value)).first()
    else:
        matches = list(qs.filter(name=value))
        if len(matches) > 1:
            ids = ", ".join(str(s.pk) for s in matches)
            raise CliError(f"Skill 名称「{value}」有多条记录（id: {ids}），请用 id 或 --runner 指定")
        obj = matches[0] if matches else None
    if not obj:
        raise CliError(f"Skill 不存在：{value}")
    return obj


def resolve_schedule(value):
    try:
        return Schedule.objects.select_related("skill", "skill__runner").get(pk=int(value))
    except (Schedule.DoesNotExist, ValueError, TypeError):
        raise CliError(f"定时任务不存在：{value}")


def resolve_task(value):
    value = str(value)
    if value.isdigit():
        task = TaskRun.objects.filter(pk=int(value)).first()
    else:
        task = TaskRun.objects.filter(run_id=value).first()
    if not task:
        raise CliError(f"任务不存在：{value}")
    return task


def parse_params(raw):
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise CliError(f"参数不是合法 JSON：{exc}")
    if not isinstance(value, dict):
        raise CliError("参数必须是 JSON 对象")
    return value


def parse_naive_or_aware(raw):
    value = parse_datetime(raw)
    if not value:
        raise CliError(f"时间格式无效：{raw}（示例 2026-12-04T09:00:00+08:00）")
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return value


def apply_schedule_fields(schedule, args, creating=False):
    """把命令行参数写入 Schedule；只处理显式传入的字段。"""
    def given(name):
        return creating or getattr(args, name, None) is not None

    if given("name"):
        schedule.name = args.name
    if given("skill"):
        schedule.skill = resolve_skill(args.skill, getattr(args, "runner", None))
    if given("kind"):
        schedule.kind = args.kind
    if given("cron_expr"):
        schedule.cron_expr = args.cron_expr
    if given("interval_seconds"):
        schedule.interval_seconds = args.interval_seconds
    if given("run_at"):
        schedule.run_at = parse_naive_or_aware(args.run_at) if args.run_at else None
    if given("mutex_group"):
        schedule.mutex_group = args.mutex_group or ""
    if given("max_retries"):
        schedule.max_retries = args.max_retries
    if given("timeout_seconds"):
        schedule.timeout_seconds = args.timeout_seconds
    if given("params_json"):
        params = parse_params(args.params_json) if args.params_json is not None else {}
        schedule.params_json = json.dumps(params or {}, ensure_ascii=False)
    if getattr(args, "enabled", None) is not None:
        schedule.enabled = args.enabled

    if schedule.kind == Schedule.KIND_CRON:
        try:
            validate_cron(schedule.cron_expr)
        except CronParseError as exc:
            raise CliError(f"cron 表达式无效：{exc}")
    elif schedule.kind == Schedule.KIND_INTERVAL:
        if schedule.interval_seconds < 1:
            raise CliError("间隔秒数必须 >= 1")
    elif schedule.kind == Schedule.KIND_ONCE:
        if not schedule.run_at:
            raise CliError("单次任务必须提供 --run-at")
    else:
        raise CliError(f"未知调度类型：{schedule.kind}")

    try:
        schedule.next_run_at = compute_next_run(schedule) if schedule.enabled else None
    except (CronParseError, ValueError) as exc:
        raise CliError(f"计算下次触发失败：{exc}")
    schedule.save()


def add_schedule_fields(p, creating=False):
    if creating:
        p.add_argument("--name", required=True)
        p.add_argument("--skill", required=True, help="Skill id 或名称")
    else:
        p.add_argument("--name")
        p.add_argument("--skill", help="Skill id 或名称")
    p.add_argument("--runner", help="按 Runner 名称限定 Skill")
    p.add_argument("--kind", choices=[k for k, _ in Schedule.KIND_CHOICES],
                   default=Schedule.KIND_CRON if creating else None)
    p.add_argument("--cron", dest="cron_expr", help="cron 表达式（分 时 日 月 周）")
    p.add_argument("--interval", dest="interval_seconds", type=int, help="间隔秒数")
    p.add_argument("--run-at", dest="run_at", help="单次执行时间，ISO 8601")
    p.add_argument("--params", dest="params_json", help="参数 JSON 对象")
    p.add_argument("--mutex", dest="mutex_group", help="互斥组")
    p.add_argument("--retries", dest="max_retries", type=int, help="最大重试次数")
    p.add_argument("--timeout", dest="timeout_seconds", type=int, help="超时秒数")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    group.add_argument("--disabled", dest="enabled", action="store_false")


def command_list(args):
    limit = max(1, min(args.limit, 1000))
    if args.resource == "skills":
        qs = Skill.objects.select_related("runner").all()
        if args.enabled is not None:
            qs = qs.filter(enabled=args.enabled)
        if args.skill:
            qs = qs.filter(name__icontains=args.skill)
        data = [serialize_skill(s) for s in qs[:limit]]
    elif args.resource == "schedules":
        qs = Schedule.objects.select_related("skill", "skill__runner").all()
        if args.enabled is not None:
            qs = qs.filter(enabled=args.enabled)
        if args.skill:
            qs = qs.filter(skill__name__icontains=args.skill)
        data = [serialize_schedule(s) for s in qs[:limit]]
    elif args.resource == "tasks":
        qs = TaskRun.objects.select_related("skill").all()
        if args.status:
            qs = qs.filter(status=args.status)
        if args.skill:
            qs = qs.filter(skill__name__icontains=args.skill)
        data = [serialize_task(t) for t in qs[:limit]]
    elif args.resource == "runners":
        data = [serialize_runner(r) for r in Runner.objects.all()[:limit]]
    elif args.resource == "apis":
        data = [serialize_api(p) for p in ApiProfile.objects.all()[:limit]]
    else:
        raise CliError(f"不支持的资源：{args.resource}")
    return {"resource": args.resource, "count": len(data), "items": data}


def command_schedule(args):
    if args.action == "add":
        schedule = Schedule()
        apply_schedule_fields(schedule, args, creating=True)
        return {"created": serialize_schedule(schedule)}
    if args.action == "update":
        schedule = resolve_schedule(args.id)
        apply_schedule_fields(schedule, args)
        return {"updated": serialize_schedule(schedule)}
    if args.action == "delete":
        schedule = resolve_schedule(args.id)
        snapshot = serialize_schedule(schedule)
        schedule.delete()
        return {"deleted": snapshot}
    if args.action == "toggle":
        schedule = resolve_schedule(args.id)
        schedule.enabled = not schedule.enabled
        schedule.next_run_at = compute_next_run(schedule) if schedule.enabled else None
        schedule.save(update_fields=["enabled", "next_run_at"])
        return {"updated": serialize_schedule(schedule)}
    if args.action == "run":
        schedule = resolve_schedule(args.id)
        task, reason = fire_schedule(schedule)
        if task is None:
            raise CliError(reason or "触发失败", 409)
        return {"triggered": serialize_schedule(schedule), "task": serialize_task(task)}
    raise CliError(f"未知定时任务操作：{args.action}")


def command_task(args):
    if args.action == "run":
        skill = resolve_skill(args.skill, args.runner)
        params = parse_params(args.params) or {}
        task, reason = create_task(
            skill,
            trigger=TaskRun.TRIGGER_API,
            params=params,
            mutex_group=args.mutex or "",
            timeout_seconds=args.timeout,
            max_retries=args.retries or 0,
        )
        if task is None:
            raise CliError(reason or "创建任务失败", 409)
        return {"created": serialize_task(task)}
    if args.action == "cancel":
        task = resolve_task(args.id)
        if not cancel_task(task):
            raise CliError("任务状态不允许取消", 409)
        return {"cancelled": serialize_task(task)}
    if args.action == "logs":
        task = resolve_task(args.id)
        return {
            "id": task.pk,
            "run_id": str(task.run_id),
            "status": task.status,
            "exit_code": task.exit_code,
            "error": task.error,
            "log_text": task.log_text,
        }
    raise CliError(f"未知任务操作：{args.action}")


def command_skill(args):
    skill = resolve_skill(args.id, args.runner)
    if args.action == "command":
        if args.clear:
            skill.command_override = ""
        else:
            if not args.command:
                raise CliError("需要 --command 或 --clear")
            skill.command_override = args.command
        skill.save(update_fields=["command_override"])
    else:
        skill.enabled = args.action == "enable"
        skill.save(update_fields=["enabled"])
    return {"updated": serialize_skill(skill)}


def command_runner(args):
    roots = ""
    if getattr(args, "roots", None):
        roots = "\n".join(
            part.strip() for part in args.roots.replace("|", "\n").splitlines() if part.strip()
        )
    if args.action == "add":
        if not args.name:
            raise CliError("新建 Runner 需要 --name")
        runner = Runner(name=args.name, skills_roots=roots)
        runner.save()
        return {"created": serialize_runner(runner)}
    runner = Runner.objects.filter(pk=args.id).first()
    if not runner:
        raise CliError(f"Runner 不存在：{args.id}")
    if args.name:
        runner.name = args.name
    if roots:
        runner.skills_roots = roots
    if getattr(args, "enabled", None) is not None:
        runner.enabled = args.enabled
    runner.save()
    return {"updated": serialize_runner(runner)}


def command_api(args):
    if args.action == "add":
        if not args.name or not args.base_url:
            raise CliError("新建 AI 配置需要 --name 和 --base-url")
        profile = ApiProfile(name=args.name, base_url=args.base_url)
    else:
        profile = ApiProfile.objects.filter(pk=args.id).first()
        if not profile:
            raise CliError(f"AI 配置不存在：{args.id}")
    if getattr(args, "name", None) and args.action == "update":
        profile.name = args.name
    if getattr(args, "base_url", None):
        profile.base_url = args.base_url
    if getattr(args, "key", None):
        profile.api_key = args.key
    if getattr(args, "env", None) is not None:
        profile.api_key_env = args.env
    if getattr(args, "model", None):
        profile.model = args.model
    if getattr(args, "enabled", None) is not None:
        profile.enabled = args.enabled
    if getattr(args, "default", False):
        profile.is_default = True
    profile.save()
    return {"saved": serialize_api(profile)}


def build_parser():
    parser = argparse.ArgumentParser(
        prog="skillctl",
        description="Skill 控制台 CLI（JSON 输出，供 AI / 脚本调用）",
    )
    parser.add_argument("--compact", action="store_true", help="输出单行紧凑 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="列出资源")
    p.add_argument("resource", choices=["skills", "schedules", "tasks", "runners", "apis"])
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--status", help="任务状态过滤（tasks）")
    p.add_argument("--enabled", type=lambda x: x.lower() in ("1", "true", "yes"),
                   default=None, help="启用状态过滤（skills/schedules）")
    p.add_argument("--skill", help="Skill 名称关键字过滤")
    p.set_defaults(handler=command_list)

    ps = sub.add_parser("schedule", help="定时任务管理")
    ss = ps.add_subparsers(dest="action", required=True)
    add = ss.add_parser("add", help="新建定时任务")
    add_schedule_fields(add, creating=True)
    add.set_defaults(
        cron_expr="0 9 * * *",
        interval_seconds=3600,
        params_json="{}",
        mutex_group="",
        max_retries=2,
        timeout_seconds=3600,
        enabled=True,
    )
    add.set_defaults(handler=command_schedule)
    upd = ss.add_parser("update", help="修改定时任务")
    upd.add_argument("id", type=int)
    add_schedule_fields(upd)
    upd.set_defaults(handler=command_schedule)
    for action, help_text in (
        ("delete", "删除定时任务"), ("toggle", "启用/禁用切换"), ("run", "立即触发一次")
    ):
        item = ss.add_parser(action, help=help_text)
        item.add_argument("id", type=int)
        item.set_defaults(handler=command_schedule)

    pt = sub.add_parser("task", help="执行记录与手动触发")
    st = pt.add_subparsers(dest="action", required=True)
    run = st.add_parser("run", help="手动触发 Skill")
    run.add_argument("--skill", required=True, help="Skill id 或名称")
    run.add_argument("--runner", help="按 Runner 名称限定 Skill")
    run.add_argument("--params", help="参数 JSON 对象")
    run.add_argument("--mutex", help="互斥组")
    run.add_argument("--retries", type=int, default=0)
    run.add_argument("--timeout", type=int)
    run.set_defaults(handler=command_task)
    for action, help_text in (("cancel", "取消任务"), ("logs", "查看执行日志")):
        item = st.add_parser(action, help=help_text)
        item.add_argument("id", help="任务 id 或 run_id")
        item.set_defaults(handler=command_task)

    pk = sub.add_parser("skill", help="Skill 配置")
    sk = pk.add_subparsers(dest="action", required=True)
    cmd = sk.add_parser("command", help="设置执行命令覆盖")
    cmd.add_argument("id", help="Skill id 或名称")
    cmd.add_argument("--runner", help="按 Runner 名称限定 Skill")
    cmd.add_argument("--command", help="覆盖命令；留空使用自动探测")
    cmd.add_argument("--clear", action="store_true", help="清除覆盖，恢复自动探测")
    cmd.set_defaults(handler=command_skill)
    for action in ("enable", "disable"):
        item = sk.add_parser(action, help="启用/禁用 Skill")
        item.add_argument("id", help="Skill id 或名称")
        item.add_argument("--runner", help="按 Runner 名称限定 Skill")
        item.set_defaults(handler=command_skill)

    pr = sub.add_parser("runner", help="Runner 配置")
    sr = pr.add_subparsers(dest="action", required=True)
    add = sr.add_parser("add", help="新建 Runner")
    add.add_argument("--name", required=True)
    add.add_argument("--roots", help="Skill 根目录，多个用 | 分隔")
    add.set_defaults(handler=command_runner)
    edit = sr.add_parser("edit", help="修改 Runner")
    edit.add_argument("id", type=int)
    edit.add_argument("--name")
    edit.add_argument("--roots", help="Skill 根目录，多个用 | 分隔")
    group = edit.add_mutually_exclusive_group()
    group.add_argument("--enabled", dest="enabled", action="store_true", default=None)
    group.add_argument("--disabled", dest="enabled", action="store_false")
    edit.set_defaults(handler=command_runner)

    pa = sub.add_parser("api", help="AI 配置")
    sa = pa.add_subparsers(dest="action", required=True)
    for action, help_text in (("add", "新建 AI 配置"), ("update", "修改 AI 配置")):
        item = sa.add_parser(action, help=help_text)
        if action == "update":
            item.add_argument("id", type=int)
        item.add_argument("--name")
        item.add_argument("--base-url")
        item.add_argument("--key", help="API 密钥（留空保持原值）")
        item.add_argument("--env", help="密钥环境变量名")
        item.add_argument("--model")
        item.add_argument("--default", action="store_true")
        group = item.add_mutually_exclusive_group()
        group.add_argument("--enabled", dest="enabled", action="store_true", default=None)
        group.add_argument("--disabled", dest="enabled", action="store_false")
        item.set_defaults(handler=command_api)

    return parser


def main(argv=None):
    global COMPACT
    parser = build_parser()
    argv = list(argv if argv is not None else sys.argv[1:])
    # --compact 允许出现在任意位置
    if "--compact" in argv:
        argv.remove("--compact")
        argv.insert(0, "--compact")
    args = parser.parse_args(argv)
    COMPACT = args.compact
    try:
        data = args.handler(args)
        emit({"ok": True, "command": args.command, "data": data})
        return 0
    except CliError as exc:
        emit({"ok": False, "error": str(exc)})
        return exc.code
    except Exception as exc:  # noqa: BLE001 - CLI 需要把所有异常结构化返回
        emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
