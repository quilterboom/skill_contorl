# 控制端镜像。基础镜像需在内网预先导入：
#   docker load -i python-3.11-slim.tar
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 离线安装：将 wheel 放到 server/wheels/（从有网机器下载）
# 有网机器: pip download -r requirements.txt -d wheels/
# 内网构建: docker build 时自动使用本地 wheels/
COPY requirements.txt /app/
COPY wheels/ /app/wheels/
RUN pip install --no-cache-dir --no-index \
    --find-links=/app/wheels \
    -r /app/requirements.txt

COPY . /app

RUN python manage.py collectstatic --noinput && python manage.py migrate --noinput

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "120"]
