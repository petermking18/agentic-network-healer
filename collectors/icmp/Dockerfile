FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY collectors/icmp/requirements.txt ./
RUN python -m pip install --no-cache-dir --upgrade pip && \
    python -m pip install --no-cache-dir -r requirements.txt

COPY collectors/icmp ./icmp_collector
COPY shared ./shared

ENTRYPOINT ["python", "-m", "icmp_collector.probe_publisher"]