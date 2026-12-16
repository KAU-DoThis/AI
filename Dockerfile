FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false \
    OMP_NUM_THREADS=4 \
    PYTHONUNBUFFERED=1 \
    CHAT_MEMORY_PATH=/var/lib/fintris/agent-memory.sqlite3 \
    MEMORY_DB_PATH=/var/lib/fintris/general-memory.sqlite3

WORKDIR /app

COPY pyproject.toml .
# 라이브러리는 pyproject.toml [project].dependencies 한 곳에서만 관리한다 (여기에 따로 적지 않는다)
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['optional-dependencies']['qwen']))" > /tmp/encoder.txt \
    && pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "$(head -n 1 /tmp/encoder.txt)" \
    && pip install --no-cache-dir -r /tmp/requirements.txt -r /tmp/encoder.txt \
    && python -c "import torch, transformers; assert torch.version.cuda is None" \
    && rm /tmp/encoder.txt \
    && rm /tmp/requirements.txt

COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic

# root로 실행하지 않음
RUN useradd --create-home --uid 10001 --user-group appuser \
    && install -d -m 0700 -o appuser -g appuser /var/lib/fintris
USER appuser

# Validate the packaged character file with the same permissions as the server.
RUN python -c "from app.character.profile import PROFILE"

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health',timeout=3).read()"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
