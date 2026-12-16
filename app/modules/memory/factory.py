from app.core.settings import Settings

from .engines.vector.engine import VectorMemoryEngine
from .extraction.llm import LLMMemoryExtractor
from .repository import SQLiteMemoryRepository
from .service import MemoryService


def create_general_memory(settings: Settings, request_model=None, *, shared_encoder=None):
    if not settings.general_memory_enabled:
        return None
    from .general.consolidation import Consolidator
    from .general.embeddings import HashingEncoder, QwenEncoder
    from .general.repository import Repository
    from .general.service import GeneralMemoryService

    encoder = shared_encoder or (QwenEncoder(settings.memory_embedding_model, settings.memory_embedding_device,
                           settings.memory_embedding_revision)
               if settings.memory_embedding_provider == "qwen" else HashingEncoder())
    compare = (Consolidator(request_model, settings.llm_alias, settings.general_memory_consolidation_timeout)
               if request_model and settings.general_memory_consolidation_enabled and not settings.open_memory else None)
    return GeneralMemoryService(Repository(settings), encoder, comparison=compare,
                                consolidate=settings.general_memory_consolidation_enabled,
                                workers=settings.memory_db_pool_size, settings=settings)


def create_memory(settings: Settings, request_model) -> MemoryService | None:
    if settings.mindmap_enabled:
        if not request_model:
            return None
        from .engines.mindmap.service import MindMapService
        return MindMapService(settings, LLMMemoryExtractor(request_model, settings.llm_alias, mindmap=True))
    engines = {"vector": VectorMemoryEngine}
    if settings.memory_engine not in engines:
        raise ValueError(f"Unsupported MEMORY_ENGINE: {settings.memory_engine!r}")
    if not (request_model and settings.memory_enabled and settings.chat_memory_path):
        return None
    return MemoryService(SQLiteMemoryRepository(settings.chat_memory_path), engines[settings.memory_engine](),
                         LLMMemoryExtractor(request_model, settings.llm_alias),
                         scope=settings.memory_recall_scope, recall_limit=settings.memory_recall_limit,
                         max_per_user=settings.memory_max_per_user, max_total=settings.memory_max_total)
