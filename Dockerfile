FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=7860 \
    HERE_CACHE_DIR=/tmp/cache_here

WORKDIR /app

# Buat user non-root (uid 1000 sesuai standar Hugging Face Spaces)
RUN useradd -m -u 1000 user

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user simulasi/ ./simulasi/

USER user

EXPOSE 7860

CMD ["python3", "simulasi/server.py"]
