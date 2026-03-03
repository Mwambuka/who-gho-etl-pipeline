# ── Build stage ──────────────────────────────────────────────────────────────
FROM python:3.11-slim AS base

# Prevents .pyc files and enables unbuffered stdout/stderr for clean Docker logs
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies in a separate layer (cached unless requirements.txt changes)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY src/ ./src/

WORKDIR /app/src

# Default: run the pipeline (can be overridden with docker run args)
ENTRYPOINT ["python", "main.py"]
