FROM python:3.12-slim

WORKDIR /srv
COPY pyproject.toml ./
COPY app ./app
COPY domain ./domain
COPY store ./store
COPY evidence ./evidence
COPY agents ./agents
COPY workflows ./workflows
COPY infra ./infra
COPY scripts ./scripts
RUN pip install --no-cache-dir .[tracing]

ENV PORT=8080
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
