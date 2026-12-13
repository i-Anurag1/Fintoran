FROM python:3.11-slim

WORKDIR /app

# System deps: build tools needed for native wheels (chromadb/pysqlite3-binary/bcrypt)
# plus curl for the container healthcheck.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

# Persisted at runtime via docker-compose volumes
ENV DB_PATH=/app/database/financial_agent.db
ENV CHROMA_PERSIST_DIR=/app/data/chroma_db
ENV CHROMA_DOCUMENTS_DIR=/app/data/document_chroma
ENV PRIVATE_DOCUMENT_DIR=/app/data/private_documents
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Run as a non-root user and ensure persisted data directories are writable
RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /app/database /app/data/chroma_db /app/data/document_chroma /app/data/private_documents \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -f http://localhost:8501/_stcore/health || exit 1

CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
