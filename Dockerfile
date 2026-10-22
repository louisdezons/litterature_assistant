FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir -r requirements.lock
COPY pyproject.toml ./pyproject.toml
COPY reading-protocol.md ./reading-protocol.md
COPY src ./src
COPY scripts/fetch_katex.py ./scripts/fetch_katex.py
RUN python scripts/fetch_katex.py
RUN pip install --no-cache-dir --no-deps .

EXPOSE 8767
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8767/api/identity', timeout=3)"
ENTRYPOINT ["litterature-assistant"]
CMD ["--config", "/path/to/litterature_assistant/config.toml", "browse", "--host", "0.0.0.0", "--port", "8767", "--no-open"]
