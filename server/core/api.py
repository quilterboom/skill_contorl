"""Runner 调用的内部 API（无鉴权，仅内网）。全部返回 JSON。"""
import json
import logging

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import ApiProfile, Runner, TaskRun
from .services import active_api_profile, claim_task, discover_skills, finish_task

logger = logging.getLogger(__name__)


def _body(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"请求体不是合法 JSON: {exc}")


def _ok(**kwargs):
    return JsonResponse({"ok": True, **kwargs})


def _err(message, status=400, **kwargs):
    return JsonResponse({"ok": False, "error": message, **kwargs}, status=status)


@csrf_exempt
@require_POST
def heartbeat(request):
    """Runner 心跳：上报状态并自动注册。"""
    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    name = str(data.get("name", "")).strip()
    if not name:
        return _err("name 不能为空")
    runner, created = Runner.objects.update_or_create(
        name=name,
        defaults={
            "machine_id": str(data.get("machine_id", ""))[:200],
            "skills_root": str(data.get("skills_root", ""))[:500],
            "last_heartbeat": timezone.now(),
            "status": Runner.STATUS_ONLINE,
        },
    )
    return _ok(created=created, server_time=timezone.now().isoformat())


@csrf_exempt
@require_POST
def report_skills(request):
    """Runner 上报发现的 skill 清单（增量）。"""
    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    name = str(data.get("runner", "")).strip()
    skills = data.get("skills", [])
    if not name:
        return _err("runner 不能为空")
    if not isinstance(skills, list):
        return _err("skills 必须是数组")
    try:
        runner = Runner.objects.get(name=name)
    except Runner.DoesNotExist:
        return _err("Runner 未注册，请先心跳", status=404)
    runner.last_heartbeat = timezone.now()
    runner.status = Runner.STATUS_ONLINE
    runner.save(update_fields=["last_heartbeat", "status"])
    created, updated = discover_skills(runner, skills)
    return _ok(created=created, updated=updated)


@csrf_exempt
@require_POST
def claim(request):
    """Runner 原子领取一个任务。"""
    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    name = str(data.get("runner", "")).strip()
    if not name:
        return _err("runner 不能为空")
    task, error = claim_task(name)
    if task is None:
        return _ok(task=None, reason=error or "暂无任务")
    return _ok(task={
        "run_id": str(task.run_id),
        "skill_name": task.skill.name,
        "skill_path": task.skill.rel_path,
        "entry_command": task.skill.effective_command(),
        "params": json.loads(task.params_json or "{}"),
        "timeout_seconds": task.timeout_seconds,
        "attempt": task.attempt,
    })


@csrf_exempt
@require_POST
def finish(request):
    """Runner 上报执行结果。"""
    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    run_id = str(data.get("run_id", "")).strip()
    if not run_id:
        return _err("run_id 不能为空")
    try:
        exit_code = int(data.get("exit_code", 0))
    except (TypeError, ValueError):
        exit_code = -1
    task, error = finish_task(
        run_id,
        exit_code=exit_code,
        log_text=str(data.get("log_text", "")),
        error=str(data.get("error", "")),
        timed_out=bool(data.get("timed_out", False)),
    )
    if task is None:
        return _err(error or "上报失败", status=409)
    # 刷新心跳
    name = str(data.get("runner", "")).strip()
    if name:
        Runner.objects.filter(name=name).update(last_heartbeat=timezone.now(), status=Runner.STATUS_ONLINE)
    return _ok(status=task.status, retry_scheduled=bool(task.next_retry_at))


@csrf_exempt
@require_POST
def append_log(request):
    """Runner 增量追加日志（可选，用于 Web 端实时查看）。"""
    try:
        data = _body(request)
    except ValueError:
        return _ok()
    run_id = str(data.get("run_id", "")).strip()
    chunk = str(data.get("chunk", ""))
    if not run_id or not chunk:
        return _ok()
    from django.db.models import F, Value
    from django.db.models.functions import Concat

    TaskRun.objects.filter(run_id=run_id).update(
        log_text=Concat(F("log_text"), Value(chunk))
    )
    return _ok()


def ai_config(request):
    """Runner 拉取当前 AI 配置（密钥通过环境变量名或内嵌值下发）。"""
    profile = active_api_profile()
    if not profile:
        return _ok(config=None, reason="未配置 AI API")
    return _ok(config={
        "name": profile.name,
        "protocol": profile.protocol,
        "base_url": profile.base_url,
        "api_key": profile.resolve_key(),
        "api_key_env": profile.api_key_env,
        "model": profile.model,
    })


@csrf_exempt
@require_POST
def manual_run(request):
    """Web UI 手动触发：创建指定 skill 的一次性任务。"""
    from .services import create_task
    from .models import Skill

    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    try:
        skill = Skill.objects.get(pk=int(data.get("skill_id", 0)))
    except (Skill.DoesNotExist, ValueError):
        return _err("Skill 不存在", status=404)
    task, reason = create_task(
        skill,
        trigger=TaskRun.TRIGGER_MANUAL,
        params=data.get("params", {}),
    )
    if task is None:
        return _err(reason or "创建失败", status=409)
    return _ok(task_id=task.id, run_id=str(task.run_id))


@csrf_exempt
@require_POST
def cancel(request):
    """取消任务：Runner 侧检查取消标记。"""
    from .services import cancel_task

    try:
        data = _body(request)
    except ValueError as exc:
        return _err(str(exc))
    try:
        task = TaskRun.objects.get(pk=int(data.get("task_id", 0)))
    except (TaskRun.DoesNotExist, ValueError):
        return _err("任务不存在", status=404)
    if not cancel_task(task):
        return _err("任务状态不允许取消", status=409)
    return _ok()
