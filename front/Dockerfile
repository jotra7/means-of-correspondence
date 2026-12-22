FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN useradd --system --create-home --uid 10001 moc && mkdir /data /sites && chown moc /data /sites

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY moc_front ./moc_front

USER moc
EXPOSE 8000
# Only Caddy may set forwarded headers. Compose gives caddy the fixed address
# 10.213.71.2 on the moc network. uvicorn compares the client IP with this
# address and does not resolve hostnames. The access log is off because invite
# links carry a secret token in the URL path.
CMD ["uvicorn", "moc_front.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "10.213.71.2"]
