FROM python:3.12-slim
WORKDIR /app
ENV PYTHONPATH=/app
RUN pip install --no-cache-dir 'fastapi>=0.115,<1' 'uvicorn[standard]>=0.32,<1' 'sqlalchemy[asyncio]>=2.0,<3' 'aiosqlite>=0.20,<1' 'asyncpg>=0.30,<1' 'greenlet>=3.0' \
    && useradd --uid 10001 --create-home editor \
    && mkdir -p /data \
    && chown editor:editor /data
COPY scripts/management_relay.py ./scripts/management_relay.py
COPY src/management_web ./src/management_web
COPY web/management ./web/management
USER editor
EXPOSE 8765
CMD ["python", "scripts/management_relay.py", "--host", "0.0.0.0", "--port", "8765"]
