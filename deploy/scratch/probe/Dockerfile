# Scratch infra probe: the "hello world that connects to a database" placeholder, plus the Key Vault sign check.
# Build with `az acr build` from deploy/scratch/probe/ (deploy/scratch/README.md). Throwaway: not for Alaska.
# Python 3.13 (not the app's 3.14) because pyodbc 5.2.0 ships wheels for it; Debian 12 because msodbcsql18 is
# published for it.
FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl gnupg ca-certificates \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
 && curl -fsSL https://packages.microsoft.com/config/debian/12/prod.list -o /etc/apt/sources.list.d/mssql-release.list \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 unixodbc \
 && apt-get purge -y --auto-remove curl gnupg \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /probe/requirements.txt
RUN pip install -r /probe/requirements.txt
COPY probe.py /probe/probe.py
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin probe
USER 10001
ENTRYPOINT ["python", "/probe/probe.py"]
