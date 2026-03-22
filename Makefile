.PHONY: install test lint serve dashboard demo clean

install:
	pip install -e ".[dev]"
	pre-commit install

test:
	pytest tests/unit/ -v --cov=src/dataops_agent --cov-report=term-missing

lint:
	ruff check src/ tests/

serve:
	uvicorn src.dataops_agent.serving.app:app --reload --host 0.0.0.0 --port 8000

dashboard:
	streamlit run src/dataops_agent/dashboard/app.py --server.port 8501

# Run a synthetic failure scenario (no external APIs needed)
demo:
	python -m dataops_agent.demo $(SCENARIO)

# Available: dbt_null_failure | airflow_dag_failure | data_freshness | schema_drift | row_count_anomaly
demo-dbt:
	python -m dataops_agent.demo --scenario dbt_null_failure

demo-airflow:
	python -m dataops_agent.demo --scenario airflow_dag_failure

docker-up:
	docker compose -f docker/docker-compose.yml up --build

docker-down:
	docker compose -f docker/docker-compose.yml down -v

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null; true
	rm -rf .pytest_cache htmlcov .coverage build dist
