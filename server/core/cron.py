"""轻量 5 段 cron 解析器：分 时 日 月 周。

支持 *、逗号列表、范围 a-b、步长 */n、a-b/n。
不引入第三方依赖，便于离线部署。
"""
from datetime import datetime, time, timedelta


class CronParseError(ValueError):
    pass


def _parse_field(expr, low, high, field_name):
    """返回允许值的集合。"""
    values = set()
    if not expr or not expr.strip():
        raise CronParseError(f"{field_name} 字段为空")
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            try:
                step = int(step_str)
            except ValueError:
                raise CronParseError(f"{field_name} 步长无效: {part}")
            if step < 1:
                raise CronParseError(f"{field_name} 步长必须 >= 1")
        else:
            base = part
        if base == "*":
            start, end = low, high
        elif "-" in base:
            left, right = base.split("-", 1)
            try:
                start, end = int(left), int(right)
            except ValueError:
                raise CronParseError(f"{field_name} 范围无效: {base}")
        else:
            try:
                start = end = int(base)
            except ValueError:
                raise CronParseError(f"{field_name} 数值无效: {base}")
        if start < low or end > high or start > end:
            raise CronParseError(f"{field_name} 超出范围 [{low},{high}]: {base}")
        values.update(range(start, end + 1, step))
    if not values:
        raise CronParseError(f"{field_name} 无有效值")
    return values


def parse_cron(expr):
    """解析 cron 表达式为 (minutes, hours, days, months, weekdays)。

    weekday: 0=周一 ... 6=周日；同时兼容 7=周日。
    """
    parts = expr.split()
    if len(parts) != 5:
        raise CronParseError("cron 表达式必须是 5 段: 分 时 日 月 周")
    minutes = _parse_field(parts[0], 0, 59, "分钟")
    hours = _parse_field(parts[1], 0, 23, "小时")
    days = _parse_field(parts[2], 1, 31, "日期")
    months = _parse_field(parts[3], 1, 12, "月份")
    weekdays = _parse_field(parts[4], 0, 7, "星期")
    if 7 in weekdays:
        weekdays.add(0)
        weekdays.discard(7)
    return minutes, hours, days, months, weekdays


def validate_cron(expr):
    parse_cron(expr)
    return True


def _day_matches(dt, days, weekdays):
    """cron 日/周字段语义：两者都限制时取 OR，否则取各自约束。"""
    dom_match = dt.day in days
    dow_match = dt.isoweekday() % 7 in weekdays
    dom_restricted = days != set(range(1, 32))
    dow_restricted = weekdays != set(range(0, 7))
    if dom_restricted and dow_restricted:
        return dom_match or dow_match
    if dom_restricted:
        return dom_match
    if dow_restricted:
        return dow_match
    return True


def _add_month(dt):
    """跳到下个月 1 号 00:00。"""
    if dt.month == 12:
        return dt.replace(year=dt.year + 1, month=1, day=1, hour=0, minute=0)
    return dt.replace(month=dt.month + 1, day=1, hour=0, minute=0)


def next_fire_time(expr, after=None):
    """返回 after 之后的下一个触发时间（naive，本地时区）。

    按 月 → 日 → 时 → 分 逐级跳跃，避免逐分钟空转。
    """
    minutes, hours, days, months, weekdays = parse_cron(expr)
    if after is None:
        after = datetime.now()
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    deadline = candidate.replace(year=candidate.year + 4)

    while candidate < deadline:
        if candidate.month not in months:
            candidate = _add_month(candidate)
            continue
        if not _day_matches(candidate, days, weekdays):
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if candidate.hour not in hours:
            next_hour = min((h for h in hours if h > candidate.hour), default=None)
            if next_hour is None:
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
            else:
                candidate = candidate.replace(hour=next_hour, minute=0)
            continue
        if candidate.minute not in minutes:
            next_min = min((m for m in minutes if m > candidate.minute), default=None)
            if next_min is None:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
            else:
                candidate = candidate.replace(minute=next_min)
            continue
        return candidate
    raise CronParseError("找不到满足条件的触发时间，请检查 cron 表达式")


def fire_times_between(expr, start, end):
    """返回 [start, end) 区间内的所有触发时间（naive，本地时区）。

    供当天时间线展示使用；按天/时/分直接展开，不逐分钟空转。
    """
    minutes, hours, days, months, weekdays = parse_cron(expr)
    results = []
    day = start.date()
    end_day = end.date()
    while day <= end_day:
        if day.month in months and _day_matches(
            datetime.combine(day, time.min), days, weekdays
        ):
            for hour in sorted(hours):
                for minute in sorted(minutes):
                    candidate = datetime.combine(day, time(hour, minute))
                    if start <= candidate < end:
                        results.append(candidate)
        day += timedelta(days=1)
    return results


def interval_times_between(anchor, interval_seconds, start, end):
    """返回 [start, end) 内按固定间隔触发的时间点（naive）。

    anchor 是间隔计算的基准点（通常用 schedule.next_run_at）。
    """
    if interval_seconds < 1:
        raise CronParseError("间隔秒数必须 >= 1")
    step = timedelta(seconds=interval_seconds)
    anchor = anchor.replace(second=0, microsecond=0)
    start = start.replace(second=0, microsecond=0)
    elapsed = (start - anchor).total_seconds()
    # 从 anchor 起的第 k 个间隔点，取第一个不早于 start 的
    k = max(0, int(elapsed // interval_seconds) + (1 if elapsed % interval_seconds else 0))
    current = anchor + k * step
    results = []
    while current < end:
        results.append(current)
        current += step
    return results
