FROM python:3.13-slim

WORKDIR /app

# Create non-root user for production hygiene
RUN useradd --create-home --shell /bin/bash squarrel

COPY . /app
RUN mkdir -p /app/data/backups && chown -R squarrel:squarrel /app

USER squarrel

ENV SQUARREL_HOST=0.0.0.0
ENV SQUARREL_PORT=8080
ENV SQUARREL_DB_PATH=/app/data/squarrel.db

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)" || exit 1

CMD ["python", "server.py"]
