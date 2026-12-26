# Built from the repository root: docker build -f food/Dockerfile .
FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY food/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY food/*.py api/db.py api/weight_goal.py ./

RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app && mkdir /data && chown app /data
USER app
ENV FASTMCP_HOME=/data

EXPOSE 8016
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://localhost:8016/health || exit 1
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8016", "--proxy-headers"]
