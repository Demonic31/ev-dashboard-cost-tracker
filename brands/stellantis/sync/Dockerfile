# Image de la synchro. Contexte de build : racine du dépôt (voir Dockerfile.dockerignore), pour embarquer core/.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 TZ=Europe/Paris
WORKDIR /app
COPY brands/stellantis/sync/requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
COPY brands/stellantis/sync/psacc_sheets_sync.py .
COPY core/ core/
# Base SQLite, sur un volume Docker
RUN mkdir /db && chown 1000:1000 /db

# Utilisateur non root ; la config psacc est montée en lecture seule
USER 1000:1000
ENTRYPOINT ["python", "-I", "/app/psacc_sheets_sync.py"]
