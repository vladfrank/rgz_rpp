# Сборка зависимостей в отдельном окружении для переноса в runtime.
FROM python:3.12 AS builder
WORKDIR /build
# Изменения в app и scripts не сбрасывают кэш установки пакетов.
COPY requirements.txt .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# В итоговом слое нет инструментов сборки из первого образа.
FROM python:3.12-slim AS runtime
# Python и uvicorn берутся из venv. Логи сразу видны в Docker.
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --create-home --uid 10001 bankapp
COPY --from=builder /opt/venv /opt/venv
COPY app/ app/
COPY scripts/ scripts/
# Рабочий процесс не получает привилегий root.
USER bankapp
EXPOSE 8000
# urllib входит в Python. При HTTP 503 команда выйдет с ошибкой.
HEALTHCHECK --interval=10s --timeout=6s --start-period=10s --retries=5 CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health',timeout=4).close()"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
