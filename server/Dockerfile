# 控制端镜像。基础镜像需在内网预先导入：
#   docker load -i python-3.11-slim.tar
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 离线安装：wheel 已预置在 server/wheels/，版本由 requirements.lock.txt 锁定
COPY requirements.lock.txt /app/requirements.lock.txt
COPY wheels/ /app/wheels/
RUN pip install --no-cache-dir --no-index \
    --find-links=/app/wheels \
    -r /app/requirements.lock.txt

COPY . /app

RUN python manage.py collectstatic --noinput && python manage.py migrate --noinput

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "120"]
