from app.core.settings import Settings

from .engines.vector.engine import VectorMemoryEngine
from .extraction.llm import LLMMemoryExtractor
from .repository import SQLiteMemoryRepository
from .service import MemoryService


def create_memory(settings: Settings, request_model) -> MemoryService | None:
    engines = {"vector": VectorMemoryEngine}
    if settings.memory_engine not in engines:
        raise ValueError(f"Unsupported MEMORY_ENGINE: {settings.memory_engine!r}")
    if not (request_model and settings.memory_enabled and settings.chat_memory_path):
        return None
    return MemoryService(SQLiteMemoryRepository(settings.chat_memory_path), engines[settings.memory_engine](),
                         LLMMemoryExtractor(request_model, settings.llm_alias),
                         scope=settings.memory_recall_scope, recall_limit=settings.memory_recall_limit,
                         max_per_user=settings.memory_max_per_user, max_total=settings.memory_max_total)
