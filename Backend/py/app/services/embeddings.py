"""
Text embeddings for the Knowledge Hub's meaning search, made on this server by fastembed (ONNX, CPU): no API
call, no cost, no rate limit.

  KNOWLEDGE_EMBED_MODEL   default BAAI/bge-small-en-v1.5 (English, 384 numbers a text). Changing it needs a
                          model with the same size, then `python -m app.services.knowledge_cli embed --all`.
  FASTEMBED_CACHE_PATH    where the model is kept (~65 MB, downloaded on first use); default ./.cache/fastembed

When fastembed is not installed or the model can't load, every call returns None and search uses words only.
"""
import asyncio
import os
import threading
from typing import Optional

from app.utils.logger import logger

DIM = 384

_model = None
_failed = False
_lock = threading.Lock()


def model_name() -> str:
    return os.getenv("KNOWLEDGE_EMBED_MODEL") or "BAAI/bge-small-en-v1.5"


def _load():
    """The model, loaded once (blocking: call in a thread). None when it can't be used."""
    global _model, _failed
    if _model is not None or _failed:
        return _model
    with _lock:
        if _model is None and not _failed:
            try:
                from fastembed import TextEmbedding

                cache = os.getenv("FASTEMBED_CACHE_PATH") or os.path.join(".cache", "fastembed")
                _model = TextEmbedding(model_name(), cache_dir=cache)
                logger.info(f"Embeddings: {model_name()} loaded")
            except Exception as error:  # noqa: BLE001
                _failed = True
                logger.warning(f"Embeddings unavailable ({error}); Knowledge Hub search uses words only")
    return _model


def _passages(texts: list[str]) -> Optional[list[list[float]]]:
    model = _load()
    if model is None:
        return None
    return [[float(x) for x in v] for v in model.passage_embed(texts)]


def _query(text: str) -> Optional[list[float]]:
    model = _load()
    if model is None:
        return None
    return [float(x) for x in next(iter(model.query_embed([text])))]


async def embed_passages(texts: list[str]) -> Optional[list[list[float]]]:
    """One embedding per text (document chunks), or None when embeddings are unavailable."""
    if not texts:
        return []
    try:
        return await asyncio.to_thread(_passages, texts)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Embeddings: could not embed {len(texts)} chunk(s): {error}")
        return None


async def embed_query(text: str) -> Optional[list[float]]:
    """The question's embedding (bge models add their query instruction), or None."""
    try:
        return await asyncio.to_thread(_query, text)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Embeddings: could not embed the question: {error}")
        return None


def to_pg(vector: Optional[list[float]]) -> Optional[str]:
    """pgvector's text form, '[0.1,0.2,…]', for a $n::vector parameter (asyncpg has no codec for the type)."""
    return None if vector is None else "[" + ",".join(f"{x:.6f}" for x in vector) + "]"
