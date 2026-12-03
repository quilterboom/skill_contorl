"""Web UI 视图：Dashboard / Skill / 定时任务 / 执行记录 / AI 配置 / Runner。"""
from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .cron import CronParseError, validate_cron
from .models import ApiProfile, Runner, Schedule, Skill, TaskRun
from .services import compute_next_run, create_task, refresh_next_runs, today_timeline


def dashboard(request):
    stats = {
        "skills": Skill.objects.count(),
        "schedules": Schedule.objects.filter(enabled=True).count(),
        "runners_online": sum(1 for r in Runner.objects.all() if r.status == Runner.STATUS_ONLINE),
        "runners_total": Runner.objects.count(),
        "running": TaskRun.objects.filter(status=TaskRun.STATUS_RUNNING).count(),
        "pending": TaskRun.objects.filter(status=TaskRun.STATUS_PENDING).count(),
        "failed_today": TaskRun.objects.filter(
            status=TaskRun.STATUS_FAILED,
            created_at__date=timezone.localdate(),
        ).count(),
    }
    recent = TaskRun.objects.select_related("skill", "runner")[:20]
    return render(request, "core/dashboard.html", {
        "stats": stats,
        "recent": recent,
        "max_concurrent": settings.MAX_CONCURRENT_RUNS,
    })


def skills(request):
    items = Skill.objects.select_related("runner").order_by("name")
    return render(request, "core/skills.html", {"items": items})


@require_POST
def skill_toggle(request, pk):
    skill = get_object_or_404(Skill, pk=pk)
    skill.enabled = not skill.enabled
    skill.save(update_fields=["enabled"])
    messages.success(request, f"{skill.name} 已{'启用' if skill.enabled else '禁用'}")
    return redirect("skills")


@require_POST
def skill_override(request, pk):
    skill = get_object_or_404(Skill, pk=pk)
    skill.command_override = request.POST.get("command_override", "").strip()
    skill.save(update_fields=["command_override"])
    messages.success(request, f"{skill.name} 执行命令已更新")
    return redirect("skills")


@require_POST
def skill_run(request, pk):
    skill = get_object_or_404(Skill, pk=pk)
    task, reason = create_task(skill, trigger=TaskRun.TRIGGER_MANUAL)
    if task:
        messages.success(request, f"已创建执行任务 #{task.id}")
    else:
        messages.error(request, f"创建失败：{reason}")
    return redirect("tasks")


def schedules(request):
    items = Schedule.objects.select_related("skill", "skill__runner").all()
    form_skill = Skill.objects.filter(enabled=True).order_by("name")
    editing = None
    edit_pk = request.GET.get("edit", "").strip()
    if edit_pk:
        try:
            editing = Schedule.objects.get(pk=int(edit_pk))
        except (Schedule.DoesNotExist, ValueError):
            pass
    timeline, timeline_truncated = today_timeline(items)
    shown_ids = {event["schedule"].pk for event in timeline}
    orphans = [schedule for schedule in items if schedule.pk not in shown_ids]
    return render(request, "core/schedules.html", {
        "items": items,
        "skills": form_skill,
        "editing": editing,
        "timeline": timeline,
        "timeline_truncated": timeline_truncated,
        "orphans": orphans,
        "today": timezone.localdate(),
        "cron_help": "分 时 日 月 周，如 0 9 * * 1-5 表示工作日 9:00",
    })


@require_POST
def schedule_save(request):
    pk = request.POST.get("pk", "").strip()
    name = request.POST.get("name", "").strip()
    skill_id = request.POST.get("skill", "").strip()
    kind = request.POST.get("kind", Schedule.KIND_CRON)
    enabled = request.POST.get("enabled") == "on"
    if not name or not skill_id:
        messages.error(request, "任务名称和 Skill 必填")
        return redirect("schedules")

    try:
        skill = Skill.objects.get(pk=int(skill_id))
    except (Skill.DoesNotExist, ValueError):
        messages.error(request, "Skill 不存在")
        return redirect("schedules")

    defaults = dict(
        name=name,
        skill=skill,
        kind=kind,
        cron_expr=request.POST.get("cron_expr", "0 9 * * *").strip(),
        interval_seconds=int(request.POST.get("interval_seconds") or 3600),
        run_at=request.POST.get("run_at") or None,
        params_json=request.POST.get("params_json", "{}").strip() or "{}",
        mutex_group=request.POST.get("mutex_group", "").strip(),
        max_retries=int(request.POST.get("max_retries") or 0),
        timeout_seconds=int(request.POST.get("timeout_seconds") or 3600),
        enabled=enabled,
    )
    if defaults["kind"] == Schedule.KIND_CRON:
        try:
            validate_cron(defaults["cron_expr"])
        except CronParseError as exc:
            messages.error(request, f"Cron 表达式错误：{exc}")
            return redirect("schedules")

    try:
        if pk:
            obj = Schedule.objects.get(pk=int(pk))
            for key, value in defaults.items():
                setattr(obj, key, value)
            obj.next_run_at = None
            obj.save()
            messages.success(request, f"任务 {name} 已更新")
        else:
            obj = Schedule.objects.create(**defaults)
            try:
                obj.next_run_at = compute_next_run(obj)
                obj.save(update_fields=["next_run_at"])
            except Exception as exc:
                messages.warning(request, f"已创建，但下次触发时间计算失败：{exc}")
    except (ValueError, Schedule.DoesNotExist) as exc:
        messages.error(request, f"保存失败：{exc}")
    return redirect("schedules")


@require_POST
def schedule_toggle(request, pk):
    obj = get_object_or_404(Schedule, pk=pk)
    obj.enabled = not obj.enabled
    if obj.enabled:
        obj.next_run_at = None
    obj.save(update_fields=["enabled", "next_run_at"])
    messages.success(request, f"{obj.name} 已{'启用' if obj.enabled else '禁用'}")
    return redirect("schedules")


@require_POST
def schedule_delete(request, pk):
    obj = get_object_or_404(Schedule, pk=pk)
    name = obj.name
    obj.delete()
    messages.success(request, f"任务 {name} 已删除")
    return redirect("schedules")


@require_POST
def schedule_recalc(request):
    count = refresh_next_runs()
    messages.success(request, f"已刷新 {count} 个任务的触发时间")
    return redirect("schedules")


def tasks(request):
    status_filter = request.GET.get("status", "").strip()
    qs = TaskRun.objects.select_related("skill", "runner", "schedule")
    if status_filter:
        qs = qs.filter(status=status_filter)
    return render(request, "core/tasks.html", {
        "items": qs[:200],
        "status_choices": [
            (value, label, TaskRun.objects.filter(status=value).count())
            for value, label in TaskRun.STATUS_CHOICES
        ],
        "status_filter": status_filter,
    })


def task_detail(request, pk):
    task = get_object_or_404(TaskRun.objects.select_related("skill", "runner", "schedule"), pk=pk)
    return render(request, "core/task_detail.html", {"task": task})


@require_POST
def task_cancel(request, pk):
    from .services import cancel_task

    task = get_object_or_404(TaskRun, pk=pk)
    if cancel_task(task):
        messages.success(request, "任务已取消")
    else:
        messages.error(request, "任务状态不允许取消")
    return redirect("task_detail", pk=pk)


def api_profiles(request):
    editing = None
    edit_pk = request.GET.get("edit", "").strip()
    if edit_pk:
        try:
            editing = ApiProfile.objects.get(pk=int(edit_pk))
        except (ApiProfile.DoesNotExist, ValueError):
            pass
    return render(request, "core/api_profiles.html", {
        "items": ApiProfile.objects.all(),
        "protocol_choices": ApiProfile.PROTOCOL_CHOICES,
        "editing": editing,
    })


@require_POST
def api_profile_save(request):
    pk = request.POST.get("pk", "").strip()
    name = request.POST.get("name", "").strip()
    base_url = request.POST.get("base_url", "").strip()
    if not name or not base_url:
        messages.error(request, "显示名称和 Base URL 必填")
        return redirect("api_profiles")

    defaults = dict(
        name=name,
        protocol=request.POST.get("protocol", ApiProfile.PROTOCOL_OPENAI),
        base_url=base_url,
        api_key_env=request.POST.get("api_key_env", "").strip(),
        model=request.POST.get("model", "").strip(),
        enabled=request.POST.get("enabled") == "on",
        is_default=request.POST.get("is_default") == "on",
    )
    new_key = request.POST.get("api_key", "").strip()
    try:
        if pk:
            obj = ApiProfile.objects.get(pk=int(pk))
            for key, value in defaults.items():
                setattr(obj, key, value)
            # 留空表示保持当前密钥
            if new_key:
                obj.api_key = new_key
            obj.save()
            messages.success(request, f"AI 配置 {name} 已更新")
        else:
            obj = ApiProfile.objects.create(api_key=new_key, **defaults)
            messages.success(request, f"AI 配置 {name} 已创建")
    except (ValueError, ApiProfile.DoesNotExist) as exc:
        messages.error(request, f"保存失败：{exc}")
    return redirect("api_profiles")


@require_POST
def api_profile_delete(request, pk):
    obj = get_object_or_404(ApiProfile, pk=pk)
    name = obj.name
    obj.delete()
    messages.success(request, f"AI 配置 {name} 已删除")
    return redirect("api_profiles")


def runners(request):
    editing_id = request.GET.get("edit", "").strip()
    editing = None
    if editing_id.isdigit():
        editing = Runner.objects.filter(pk=int(editing_id)).first()
    # 已上报过的根目录，供选择器快速选取（远端 Runner 的路径也能点到）
    known_roots: list[str] = []
    for runner in Runner.objects.all():
        for root in runner.root_list():
            if root not in known_roots:
                known_roots.append(root)
    return render(request, "core/runners.html", {
        "items": Runner.objects.all(),
        "editing": editing,
        "timeout": settings.RUNNER_HEARTBEAT_TIMEOUT,
        "known_roots": known_roots,
    })


@require_POST
def runner_save(request):
    pk = request.POST.get("pk", "").strip()
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "Runner 名称不能为空")
        return redirect("runners")
    roots = request.POST.get("skills_roots", "").strip()
    if pk.isdigit():
        obj = get_object_or_404(Runner, pk=int(pk))
        old_name = obj.name
        obj.name = name
        obj.machine_id = request.POST.get("machine_id", "").strip()
        obj.skills_root = request.POST.get("skills_root", "").strip()
        obj.skills_roots = roots
        obj.enabled = request.POST.get("enabled") == "on"
        obj.save()
        if old_name != name:
            messages.success(request, f"Runner 已重命名：{old_name} → {name}（请同步修改 Runner 配置）")
        else:
            messages.success(request, f"Runner {name} 已更新")
    else:
        if Runner.objects.filter(name=name).exists():
            messages.error(request, f"Runner 名称「{name}」已存在")
            return redirect("runners")
        Runner.objects.create(
            name=name,
            machine_id=request.POST.get("machine_id", "").strip(),
            skills_root=request.POST.get("skills_root", "").strip(),
            skills_roots=roots,
            enabled=request.POST.get("enabled") == "on",
        )
        messages.success(request, f"Runner {name} 已创建")
    return redirect("runners")


@require_POST
def runner_toggle(request, pk):
    obj = get_object_or_404(Runner, pk=pk)
    obj.enabled = not obj.enabled
    obj.save(update_fields=["enabled"])
    messages.success(request, f"Runner {obj.name} 已{'启用' if obj.enabled else '禁用'}")
    return redirect("runners")
