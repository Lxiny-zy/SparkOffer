FROM python:3.11-slim-bookworm

WORKDIR /app

COPY requirements.txt .
COPY constraints.runtime.txt .
RUN pip install --no-cache-dir -r requirements.txt -c constraints.runtime.txt

ARG APP_GIT_SHA=unknown
ENV APP_GIT_SHA=${APP_GIT_SHA}

COPY backend/ backend/
COPY scripts/ scripts/
# /app/data is bind-mounted by Compose, so an image-time copy there would be
# hidden at runtime. Keep an immutable fallback dataset outside that mount.
COPY data/eval/rag_queries.json backend/eval/data/rag_queries.json

EXPOSE 8000

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "15"]
