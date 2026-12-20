FROM python:3.12.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml /app/
COPY src /app/src
RUN python -m pip install --no-cache-dir . && useradd --uid 10001 --create-home --shell /usr/sbin/nologin mcp
USER 10001:10001
EXPOSE 8000
CMD ["belasting-mcp"]
