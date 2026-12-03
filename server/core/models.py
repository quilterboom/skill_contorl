"""数据模型：Runner / Skill / ApiProfile / Schedule / TaskRun。"""
import uuid

from django.db import models
from django.utils import timezone


class Runner(models.Model):
    """远端执行端。一个 Runner 对应一台内网机器上的 agent 实例。"""

    STATUS_ONLINE = "online"
    STATUS_OFFLINE = "offline"
    STATUS_CHOICES = [
        (STATUS_ONLINE, "在线"),
        (STATUS_OFFLINE, "离线"),
    ]

    name = models.CharField("名称", max_length=100, unique=True)
    machine_id = models.CharField("机器标识", max_length=200, blank=True, default="")
    skills_root = models.CharField("Skill 根目录（兼容单值）", max_length=500, blank=True, default="")
    skills_roots = models.TextField("Skill 根目录列表", blank=True, default="", help_text="每行一个目录，留空则使用单值根目录")
    status = models.CharField("状态", max_length=20, choices=STATUS_CHOICES, default=STATUS_OFFLINE)
    last_heartbeat = models.DateTimeField("最后心跳", null=True, blank=True)
    enabled = models.BooleanField("启用", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Runner"
        verbose_name_plural = "Runner"

    def __str__(self):
        return self.name

    def is_alive(self, timeout):
        if not self.last_heartbeat:
            return False
        return (timezone.now() - self.last_heartbeat).total_seconds() <= timeout

    @property
    def display_status(self):
        return self.STATUS_ONLINE if self.is_alive(_heartbeat_timeout()) else self.STATUS_OFFLINE

    def root_list(self):
        """返回配置的所有根目录（兼容旧的 skills_root 单值）。"""
        roots = [line.strip() for line in self.skills_roots.splitlines() if line.strip()]
        if roots:
            return roots
        return [self.skills_root.strip()] if self.skills_root.strip() else []


def _heartbeat_timeout():
    from django.conf import settings

    return settings.RUNNER_HEARTBEAT_TIMEOUT


class Skill(models.Model):
    """Runner 上报发现的 skill。name 取自 SKILL.md frontmatter 的 name。"""

    ENTRY_FRONTMATTER = "frontmatter"
    ENTRY_CONVENTION = "convention"
    ENTRY_OVERRIDE = "override"
    ENTRY_SOURCE_CHOICES = [
        (ENTRY_FRONTMATTER, "SKILL.md 声明"),
        (ENTRY_CONVENTION, "目录约定"),
        (ENTRY_OVERRIDE, "控制台覆盖"),
    ]

    runner = models.ForeignKey(Runner, on_delete=models.CASCADE, related_name="skills", verbose_name="所属 Runner")
    name = models.CharField("名称", max_length=200)
    description = models.TextField("描述", blank=True, default="")
    rel_path = models.CharField("相对路径", max_length=500, help_text="相对 skills_root 的目录名")
    root_index = models.PositiveIntegerField("根目录序号", default=0, help_text="多根目录时属于第几个（从 0 开始）")
    entry_command = models.CharField("执行命令", max_length=1000, blank=True, default="")
    entry_source = models.CharField("入口来源", max_length=20, choices=ENTRY_SOURCE_CHOICES, default=ENTRY_CONVENTION)
    command_override = models.CharField("命令覆盖", max_length=1000, blank=True, default="", help_text="留空则使用自动探测的入口")
    enabled = models.BooleanField("启用", default=True)
    discovered_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Skill"
        verbose_name_plural = "Skill"
        unique_together = [("runner", "name", "root_index")]

    def __str__(self):
        return f"{self.name} ({self.runner.name})"

    def effective_command(self):
        return self.command_override.strip() or self.entry_command.strip()


class ApiProfile(models.Model):
    """自定义 AI API 配置。密钥不回显：留空表示保持原值。"""

    PROTOCOL_OPENAI = "openai"
    PROTOCOL_CHOICES = [(PROTOCOL_OPENAI, "OpenAI 兼容 (Chat Completions)")]

    name = models.CharField("显示名称", max_length=100)
    protocol = models.CharField("协议", max_length=50, choices=PROTOCOL_CHOICES, default=PROTOCOL_OPENAI)
    base_url = models.CharField("Base URL", max_length=500, help_text="例如 http://token/inference/v1")
    api_key = models.CharField("API 密钥", max_length=1000, blank=True, default="", help_text="留空保持当前密钥")
    api_key_env = models.CharField("密钥环境变量名", max_length=100, blank=True, default="", help_text="若设置，Runner 优先从该环境变量取密钥")
    model = models.CharField("默认模型", max_length=200, blank=True, default="")
    enabled = models.BooleanField("启用", default=True)
    is_default = models.BooleanField("设为默认", default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "AI 配置"
        verbose_name_plural = "AI 配置"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if self.is_default:
            ApiProfile.objects.filter(is_default=True).exclude(pk=self.pk).update(is_default=False)
        super().save(*args, **kwargs)

    def masked_key(self):
        if not self.api_key:
            return "（未设置）"
        if len(self.api_key) <= 8:
            return "***"
        return self.api_key[:4] + "***" + self.api_key[-4:]

    def resolve_key(self):
        """实际注入 Runner 的密钥：环境变量优先，其次库内值。"""
        if self.api_key_env:
            import os

            env_value = os.environ.get(self.api_key_env, "").strip()
            if env_value:
                return env_value
        return self.api_key


class Schedule(models.Model):
    """定时任务定义。"""

    KIND_CRON = "cron"
    KIND_INTERVAL = "interval"
    KIND_ONCE = "once"
    KIND_CHOICES = [
        (KIND_CRON, "Cron 表达式"),
        (KIND_INTERVAL, "固定间隔"),
        (KIND_ONCE, "单次执行"),
    ]

    name = models.CharField("任务名称", max_length=200)
    skill = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="schedules", verbose_name="Skill")
    kind = models.CharField("类型", max_length=20, choices=KIND_CHOICES, default=KIND_CRON)
    cron_expr = models.CharField("Cron 表达式", max_length=100, blank=True, default="0 9 * * *", help_text="分 时 日 月 周，例如 0 9 * * 1-5")
    interval_seconds = models.PositiveIntegerField("间隔秒数", default=3600)
    run_at = models.DateTimeField("执行时间（单次）", null=True, blank=True)
    params_json = models.TextField("参数 JSON", blank=True, default="{}", help_text="以环境变量 SKILL_PARAMS 注入")
    mutex_group = models.CharField("互斥组", max_length=100, blank=True, default="", help_text="同组任务串行；留空则按 skill 串行")
    max_retries = models.PositiveIntegerField("最大重试次数", default=2)
    timeout_seconds = models.PositiveIntegerField("超时秒数", default=3600)
    enabled = models.BooleanField("启用", default=True)
    last_run_at = models.DateTimeField("上次触发", null=True, blank=True)
    next_run_at = models.DateTimeField("下次触发", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "定时任务"
        verbose_name_plural = "定时任务"
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def effective_mutex_group(self):
        return self.mutex_group.strip() or f"skill:{self.skill_id}"


class TaskRun(models.Model):
    """一次执行记录。所有冲突裁决都在这张表上完成。"""

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"
    STATUS_TIMEOUT = "timeout"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PENDING, "待执行"),
        (STATUS_RUNNING, "执行中"),
        (STATUS_SUCCESS, "成功"),
        (STATUS_FAILED, "失败"),
        (STATUS_TIMEOUT, "超时"),
        (STATUS_CANCELLED, "已取消"),
    ]

    TRIGGER_SCHEDULE = "schedule"
    TRIGGER_MANUAL = "manual"
    TRIGGER_API = "api"
    TRIGGER_CHOICES = [
        (TRIGGER_SCHEDULE, "定时"),
        (TRIGGER_MANUAL, "手动"),
        (TRIGGER_API, "API"),
    ]

    run_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    skill = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="runs", verbose_name="Skill")
    schedule = models.ForeignKey(Schedule, on_delete=models.SET_NULL, null=True, blank=True, related_name="runs")
    runner = models.ForeignKey(Runner, on_delete=models.SET_NULL, null=True, blank=True, related_name="runs")
    status = models.CharField("状态", max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    trigger = models.CharField("触发方式", max_length=20, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL)
    mutex_group = models.CharField("互斥组", max_length=100, blank=True, default="", db_index=True)
    params_json = models.TextField("参数 JSON", blank=True, default="{}")
    timeout_seconds = models.PositiveIntegerField("超时秒数", default=3600)
    max_retries = models.PositiveIntegerField("最大重试次数", default=0)
    retry_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="retries")
    attempt = models.PositiveIntegerField("第几次尝试", default=0)
    next_retry_at = models.DateTimeField("下次重试时间", null=True, blank=True)
    exit_code = models.IntegerField("退出码", null=True, blank=True)
    log_text = models.TextField("日志", blank=True, default="")
    error = models.TextField("错误", blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "执行记录"
        verbose_name_plural = "执行记录"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self):
        return f"{self.skill.name} #{self.id} [{self.get_status_display()}]"

    @property
    def duration(self):
        if not self.started_at:
            return None
        end = self.finished_at or timezone.now()
        return (end - self.started_at).total_seconds()
