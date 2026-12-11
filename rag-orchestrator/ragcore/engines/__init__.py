"""RAG エンジンのレジストリ。

- 組み込みエンジン（標準ライブラリのみで動作）: graphrag / graphrag-zero（試作。取り込み・検索で LLM 0 回）/
  graphrag-zlearning（試作。Zero の関連の判定を強い LLM の採点から学ぶ）/
  vector / bm25 / hybrid / decision / combo（選んだ方式を RRF で統合。各エンジンの構築済みインデックスを使う）
- 外部実装アダプタ（pip で導入すると有効化）:
  nano-graphrag / LightRAG / MiniRAG / HippoRAG 2 / RAG-Anything
"""
from __future__ import annotations

from .base import Engine
from .bm25 import BM25Engine
from .combo import ComboEngine
from .decision import DecisionRAGEngine
from .external import (HippoRAGEngine, LightRAGEngine, MiniRAGEngine,
                       NanoGraphRAGEngine, RAGAnythingEngine)
from .graphrag import GraphRAGEngine
from .graphrag_zero import GraphRAGZeroEngine
from .graphrag_zlearning import GraphRAGZlearningEngine
from .hybrid import HybridEngine
from .vector import VectorEngine

_ENGINES: list[Engine] = [
    GraphRAGEngine(),
    GraphRAGZeroEngine(),
    GraphRAGZlearningEngine(),
    VectorEngine(),
    BM25Engine(),
    HybridEngine(),
    DecisionRAGEngine(),
    ComboEngine(),
    NanoGraphRAGEngine(),
    LightRAGEngine(),
    MiniRAGEngine(),
    HippoRAGEngine(),
    RAGAnythingEngine(),
]


def all_engines() -> list[Engine]:
    return list(_ENGINES)


def get_engine(engine_id: str) -> Engine | None:
    for eng in _ENGINES:
        if eng.id == engine_id:
            return eng
    return None
