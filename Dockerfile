# The image for Netprobe v2, with the code inside it
#
#     docker build -t plaintextpackets/netprobe:test .
#
FROM python:3.11-slim-trixie

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=on

WORKDIR /app
COPY requirements.txt .

# Without ca-certificates, every web connection would fail
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y setuptools wheel

COPY LICENSE .
COPY netprobe netprobe
RUN chmod -R a+rX /app && python -m compileall -q netprobe

# Prometheus and Grafana wait for this before their first start
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD ["test", "-f", "/tmp/netprobe-ready"]

# The user's folder is only read for its settings. It may be a copy of v1, whose code mustn't be used
ENTRYPOINT ["python", "-m", "netprobe", "/config"]
