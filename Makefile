.PHONY: install lint typecheck security test eval eval-live run-web run-cli run-a2a run-mcp tf-validate tf-plan deploy-agent-engine

install:
	uv sync --extra dev

lint:
	uv run ruff check delivery_pulse mcp_server tests deployment/agent_engine

format:
	uv run ruff format delivery_pulse mcp_server tests deployment/agent_engine

typecheck:
	uv run mypy delivery_pulse mcp_server

security:
	uv run bandit -r delivery_pulse mcp_server -ll

test:
	uv run pytest tests/unit tests/integration tests/eval/test_golden_dataset.py --cov=delivery_pulse --cov-report=term-missing

eval:
	uv run pytest tests/eval/test_golden_dataset.py -v

eval-live:
	RUN_LIVE_EVALS=1 uv run pytest tests/eval/test_adk_evaluator.py -v

eval-adk-cli:
	uv run adk eval delivery_pulse eval/evalsets/engagement_health_audit.evalset.json --config_file_path eval/test_config.json

run-web:
	uv run adk web . --port 8000

run-cli:
	uv run adk run delivery_pulse

run-a2a:
	uv run uvicorn delivery_pulse.a2a_server:app --host 0.0.0.0 --port 8080 --reload

run-mcp:
	uv run python -m mcp_server.psa_mcp_server --transport streamable-http --port 8081

tf-validate:
	terraform -chdir=deployment/terraform init -backend=false
	terraform -chdir=deployment/terraform validate

tf-plan:
	terraform -chdir=deployment/terraform plan -var-file=environments/dev.tfvars

deploy-agent-engine:
	uv run python deployment/agent_engine/deploy.py
