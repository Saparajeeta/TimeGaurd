.PHONY: dev backend frontend seed test lint openapi eval eval-ollama tamper-demo clean

PYTHON ?= python3

dev: seed
	@echo "Starting TimeGuard FastAPI (:8000) and React Vite UI (:5173)..."
	@trap 'kill 0' INT TERM EXIT; \
	(cd backend && uvicorn app.api.main:app --host 0.0.0.0 --port 8000) & \
	(cd frontend && npm run dev) & \
	wait

backend:
	cd backend && uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --reload

frontend:
	cd frontend && npm run dev

seed:
	$(PYTHON) scripts/seed_db.py

test:
	cd backend && pytest -v

lint:
	cd backend && ruff check app tests
	$(PYTHON) scripts/export_openapi.py --check

openapi:
	$(PYTHON) scripts/export_openapi.py

eval:
	$(PYTHON) scripts/generate_eval_data.py
	$(PYTHON) scripts/eval.py --provider both

eval-ollama:
	$(PYTHON) scripts/eval.py --provider both --require-ollama

tamper-demo:
	$(PYTHON) scripts/tamper_audit.py
