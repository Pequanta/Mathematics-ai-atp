# Qualify a child of the deployed GNN runtime with its exact Lean installation.
ARG SERVING_BASE=mathematics-ai-atp-gnn:local
FROM ${SERVING_BASE}
COPY --chown=10001:10001 maths_ai/formal/frozen_runtime.py maths_ai/formal/frozen_backend.py maths_ai/formal/lean_imports.py /opt/atp/provider/maths_ai/formal/
COPY maths_ai/api/app.py /opt/atp/provider/maths_ai/api/app.py
COPY docker/frozen-gnn/*.json docker/frozen-gnn/qualify.py /opt/atp/frozen-gnn/
ARG PROVIDER_REVISION
LABEL org.opencontainers.image.revision=$PROVIDER_REVISION
ENV MATHS_AI_SERVICE_CONFIG="" MATHS_AI_ACCEPTED_GNN=0 \
    MATHS_AI_FROZEN_CONFIG=/opt/atp/frozen-gnn/service.json \
    MATHS_AI_FORMAL_DEPLOYMENTS=/opt/atp/frozen-gnn/deployments.json \
    MATHS_AI_FORMAL_STATE_DIR=/state/formal
ENTRYPOINT ["python", "-m", "uvicorn", "maths_ai.api.app:create_app", "--factory"]
CMD ["--host", "0.0.0.0", "--port", "8000"]
