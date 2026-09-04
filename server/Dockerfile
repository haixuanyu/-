# Compatibility location for deployments that still pass
# ``-f server/Dockerfile``. Build from the repository root:
#   docker build -f server/Dockerfile .
FROM python:3.12.11-slim-bookworm

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SERVER_HOST=0.0.0.0 \
    SERVER_PORT=8765

COPY server/requirements.txt /app/server/requirements.txt
RUN python -m pip install --no-cache-dir \
    --index-url https://mirrors.aliyun.com/pypi/simple/ \
    --trusted-host mirrors.aliyun.com \
    -r /app/server/requirements.txt

COPY server /app/server
COPY app /app/app
COPY .env.example /app/.env.example

EXPOSE 8765
CMD ["python", "-m", "server.main"]
