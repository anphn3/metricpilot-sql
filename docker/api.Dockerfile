# The API, and the seed job of docker-compose.yml. On its own it answers from the DuckDB file made below:
#   docker run -p 8000:8000 metricpilot-api
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src:/app
WORKDIR /app

# Dependencies first: they change less often than the code. The package itself stays in /app/src, next to its configs.
# For the ONNX models: --build-arg EXTRAS=openai,anthropic,gemini,neural
ARG EXTRAS=openai,anthropic,gemini
COPY pyproject.toml constraints.txt README.md ./
RUN mkdir -p src/metricpilot && touch src/metricpilot/__init__.py \
 && pip install -c constraints.txt ".[${EXTRAS}]" \
 && pip uninstall -y metricpilot && rm -rf build src

COPY src src
COPY configs configs
COPY scripts scripts
COPY evals/__init__.py evals/__init__.py
COPY evals/reports evals/reports

RUN useradd --system --create-home app && mkdir -p data && python -m scripts.seed_warehouses && chown -R app data
USER app

EXPOSE 8000
CMD ["uvicorn", "metricpilot.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
