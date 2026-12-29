# Always-on research desk image. Runs on any small Linux host (VPS, home server,
# Raspberry Pi) with Docker. No wallet, no exchange keys, research only.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    TZ=Asia/Tehran

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x deploy/entrypoint.sh

# Data lives in the mounted volume so a container rebuild never loses history.
VOLUME ["/app/data"]

ENTRYPOINT ["deploy/entrypoint.sh"]
