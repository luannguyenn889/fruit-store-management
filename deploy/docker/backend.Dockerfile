FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/gateway gateway
COPY backend/services services
RUN mkdir -p services/catalog-service/storage/products && chown -R 10001:10001 services/catalog-service/storage
USER 10001:10001
CMD ["sh", "-ec", "if [ -f alembic.ini ]; then python -m alembic upgrade head; fi; exec python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1"]
