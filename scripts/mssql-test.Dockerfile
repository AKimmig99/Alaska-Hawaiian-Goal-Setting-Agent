# The image the Azure SQL tests run in (scripts/test-mssql.sh): the app's base, the same ODBC Driver 18 (docker/install-msodbc.sh), and the
# development requirements. Local macOS can't install msodbcsql18 (Homebrew's Microsoft tap is untrusted), and this way the tests and
# production use the same driver. Not shipped.
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG MSODBC_VERSION=18.7.2.1-1
ARG UNIXODBC_VERSION=2.3.12-2+deb13u1
COPY docker/install-msodbc.sh /tmp/install-msodbc.sh
RUN sh /tmp/install-msodbc.sh && rm -f /tmp/install-msodbc.sh
COPY backend/requirements.txt backend/requirements-dev.txt /tmp/
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r /tmp/requirements-dev.txt
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
