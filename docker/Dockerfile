FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    langgraph langchain langchain-google-genai langsmith \
    google-generativeai \
    apache-airflow-client sqlalchemy psycopg2-binary \
    PyGithub slack-sdk httpx tenacity \
    fastapi "uvicorn[standard]" \
    pydantic pydantic-settings python-dotenv loguru

COPY src/ ./src/
COPY pyproject.toml .

RUN adduser --disabled-password appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:8000/v1/health || exit 1

CMD ["uvicorn", "src.dataops_agent.serving.app:app", \
     "--host", "0.0.0.0", "--port", "8000"]
