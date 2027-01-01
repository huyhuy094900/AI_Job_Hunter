FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Ho_Chi_Minh

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

ARG UID=1000
ARG GID=1000

RUN groupadd -o -g "${GID}" app \
    && useradd -o -m -u "${UID}" -g "${GID}" -s /usr/sbin/nologin app \
    && mkdir -p /app/data /app/private \
    && chown -R "${UID}:${GID}" /app

COPY --chown=${UID}:${GID} main.py config.yaml ./
COPY --chown=${UID}:${GID} src ./src

USER app

CMD ["python", "main.py", "bot", "--schedule", "--confirm-services"]
