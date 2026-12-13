FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHAT_MEMORY_PATH=/var/lib/fintris/agent-memory.sqlite3

WORKDIR /app

COPY pyproject.toml .
# 라이브러리는 pyproject.toml [project].dependencies 한 곳에서만 관리한다 (여기에 따로 적지 않는다)
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY app ./app

# root로 실행하지 않음
RUN useradd --create-home --uid 10001 --user-group appuser \
    && install -d -m 0700 -o appuser -g appuser /var/lib/fintris
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
