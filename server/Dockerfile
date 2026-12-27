FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./

RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app
USER app

EXPOSE 8018
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://localhost:8018/health || exit 1
# No --proxy-headers: the guard needs the address that really connected.
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8018", "--no-proxy-headers"]
