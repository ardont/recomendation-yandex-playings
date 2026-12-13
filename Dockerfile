FROM python:3.13.5-slim-bookworm@sha256:4c2cf9917bd1cbacc5e9b07320025bdb7cdf2df7b0ceaccb55e9dd7e30987419

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 RECO_DB_PATH=/state/product.sqlite3
WORKDIR /app

COPY requirements-cpu.lock requirements.txt requirements-ml.txt ./
RUN python -m pip install --no-cache-dir -r requirements-cpu.lock && python -m pip check

COPY src ./src
COPY frontend ./frontend
COPY data/processed/catalog.json ./data/processed/
COPY data/fixtures/dev_catalog.json data/fixtures/product_catalog.json ./data/fixtures/
COPY data/fixtures/taxonomy_induction/taxonomy.json data/fixtures/taxonomy_induction/game_features.jsonl ./data/fixtures/taxonomy_induction/
COPY data/fixtures/recommendation_demo/game_features.jsonl ./data/fixtures/recommendation_demo/
COPY data/experiments/stage5/benchmark_snapshot.json ./data/experiments/stage5/
COPY data/experiments/stage6/summary.csv data/experiments/stage6/by_profile.csv ./data/experiments/stage6/
COPY data/fixtures/enrichment/handoff ./data/fixtures/enrichment/handoff
COPY data/fixtures/enrichment/demo_trace.json ./data/fixtures/enrichment/
COPY data/fixtures/carousel_demo/game_evidence.jsonl ./data/fixtures/carousel_demo/
COPY scripts/smoke_cpu.py scripts/smoke_carousels.py scripts/verify_stage7_snapshot.py ./scripts/

RUN mkdir /state && chown 10001:10001 /state
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
