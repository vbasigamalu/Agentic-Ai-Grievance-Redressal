#!/bin/sh
set -e

mkdir -p /app/storage /app/storage/chroma_db

echo "[HackFusion] Seeding SQLite database from /app/data..."
python -m app.db.seed

echo "[HackFusion] Ensuring ChromaDB multilingual vector index is ready..."
python -m app.services.rag

echo "[HackFusion] Starting FastAPI server on 0.0.0.0:8000..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
