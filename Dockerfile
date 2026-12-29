# Stat Check, all of it: analysis, food and the app server. See main.py.
FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py kept.py locked.py alerts.py wearables.py garmin_key.py ultrahuman.py phone_health.py scale.py backup.py collector.py demo/generate_demo_data.py api/*.py food/*.py server/*.py ./
COPY api/statcheck ./statcheck

# uid 1000 is also garmin-grafana's appuser, which owns its token files: the
# optional R-R extractor reads them through a read-only mount.
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app && mkdir /data /db /garmin && chown app /data /db /garmin && chmod 700 /garmin
USER app
ENV FASTMCP_HOME=/data PYTHONUNBUFFERED=1

EXPOSE 8011 8016 8018
HEALTHCHECK --interval=30s --timeout=20s --start-period=60s CMD python main.py check
CMD ["python", "main.py"]
