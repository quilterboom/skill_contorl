from django.urls import path

from . import api, views

urlpatterns = [
    # Web UI
    path("", views.dashboard, name="dashboard"),
    path("skills/", views.skills, name="skills"),
    path("skills/<int:pk>/toggle/", views.skill_toggle, name="skill_toggle"),
    path("skills/<int:pk>/override/", views.skill_override, name="skill_override"),
    path("skills/<int:pk>/run/", views.skill_run, name="skill_run"),
    path("schedules/", views.schedules, name="schedules"),
    path("schedules/save/", views.schedule_save, name="schedule_save"),
    path("schedules/recalc/", views.schedule_recalc, name="schedule_recalc"),
    path("schedules/<int:pk>/toggle/", views.schedule_toggle, name="schedule_toggle"),
    path("schedules/<int:pk>/delete/", views.schedule_delete, name="schedule_delete"),
    path("tasks/", views.tasks, name="tasks"),
    path("tasks/<int:pk>/", views.task_detail, name="task_detail"),
    path("tasks/<int:pk>/cancel/", views.task_cancel, name="task_cancel"),
    path("api-profiles/", views.api_profiles, name="api_profiles"),
    path("api-profiles/save/", views.api_profile_save, name="api_profile_save"),
    path("api-profiles/<int:pk>/delete/", views.api_profile_delete, name="api_profile_delete"),
    path("runners/", views.runners, name="runners"),
    path("runners/save/", views.runner_save, name="runner_save"),
    path("runners/<int:pk>/toggle/", views.runner_toggle, name="runner_toggle"),

    # Runner 内部 API
    path("api/heartbeat/", api.heartbeat, name="api_heartbeat"),
    path("api/skills/report/", api.report_skills, name="api_skills_report"),
    path("api/tasks/claim/", api.claim, name="api_claim"),
    path("api/tasks/finish/", api.finish, name="api_finish"),
    path("api/tasks/log/", api.append_log, name="api_log"),
    path("api/ai-config/", api.ai_config, name="api_ai_config"),
    path("api/tasks/manual/", api.manual_run, name="api_manual_run"),
    path("api/tasks/cancel/", api.cancel, name="api_cancel"),

    # Web UI 目录选择器
    path("api/fs/dirs/", api.fs_dirs, name="api_fs_dirs"),
]
