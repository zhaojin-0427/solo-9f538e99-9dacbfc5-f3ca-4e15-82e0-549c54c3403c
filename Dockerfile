FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OCCULT_DB_PATH=/data/occult.db

WORKDIR /srv/occult

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY tools ./tools

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# 容器启动时自动确保表结构存在并灌入演示三站（已存在则跳过）
CMD ["sh", "-c", "python -m tools.seed_cli || true; exec gunicorn --bind 0.0.0.0:8000 --workers 2 --timeout 30 'app.flask_app:create_app()'"]
