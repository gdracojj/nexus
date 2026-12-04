FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system nexus && useradd --system --gid nexus --home-dir /app nexus

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY --chown=nexus:nexus app ./app
COPY --chown=nexus:nexus alembic ./alembic
COPY --chown=nexus:nexus alembic.ini ./alembic.ini
COPY --chown=nexus:nexus frontend ./frontend

USER nexus

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
