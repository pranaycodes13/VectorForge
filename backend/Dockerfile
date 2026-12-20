# syntax=docker/dockerfile:1

FROM python:3.13.18-slim-trixie@sha256:493c6c74ffc9a9c235ac232846b1fef2820e08dcdf3ac3218b31a9ca074ff66d AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.prod.txt /build/requirements.prod.txt
RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1 \
    && pip install --no-cache-dir -r /build/requirements.prod.txt \
    && pip check \
    && python -m pip uninstall -y pip


FROM python:3.13.18-slim-trixie@sha256:493c6c74ffc9a9c235ac232846b1fef2820e08dcdf3ac3218b31a9ca074ff66d AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip \
    && groupadd --gid 10001 vectorforge \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/vectorforge --shell /usr/sbin/nologin vectorforge

WORKDIR /app

COPY --from=builder --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root alembic.ini /app/alembic.ini
COPY --chown=root:root alembic /app/alembic
COPY --chown=root:root app /app/app
COPY --chown=root:root scripts /app/scripts

RUN chmod -R a+rX /app /opt/venv

USER 10001:10001

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=3); raise SystemExit(0 if r.status == 200 else 1)"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1", "--no-access-log", "--proxy-headers"]
