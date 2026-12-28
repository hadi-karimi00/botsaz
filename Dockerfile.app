# Platform app image (sales bot / provisioner / worker share one image).
# Build context: repository root. Run via docker-compose service commands.
FROM python:3.12-slim

RUN apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends curl ca-certificates mariadb-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY products/faoxima/src/version ./products/faoxima/src/version
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini .

ENV PYTHONUNBUFFERED=1
