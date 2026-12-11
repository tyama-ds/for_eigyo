"""GraphRAG-Zlearning（試作）: GraphRAG Zero の段落の関連の判定を、強い LLM の採点から学んだ重みで行う。

取り込み・検索は GraphRAG Zero と同じ（LLM 0 回。回答だけ 1 回）。違いは段落の関連の点数だけで、
Zero の固定の重み（0.45・0.35・0.20、基準 0.30）の代わりに、学習モード（ragcore/zlearn.py）で
教師の LLM の 0〜3 点の採点から学んだロジスティック回帰の重みとしきい値を使う。
重みは data/zlearn/weights.json（JSON。PC 間で書き出し・読み込みできる）。学習前は Zero と同じ判定。
"""
from __future__ import annotations

from .. import zlearn
from .graphrag_zero import GraphRAGZeroEngine


class GraphRAGZlearningEngine(GraphRAGZeroEngine):
    id = "graphrag-zlearning"
    name = "GraphRAG-Zlearning（組み込み・試作）"
    description = (
        "GraphRAG Zero と同じく取り込み・検索で LLM を呼ばない。段落の関連の判定だけを、強い LLM（教師）の "
        "0〜3 点の採点から学んだ重みで行う（学習タブ）。学んだ重みは JSON で別の PC へ持ち運べる。"
        "学習前は Zero と同じ判定"
    )

    def scorer(self) -> dict:
        doc = zlearn.active_weights()
        if doc is None:
            prior = zlearn.PRIOR
            return {"score": lambda f: zlearn.predict(prior, f), "threshold": prior["threshold"],
                    "label": "学習前（Zero と同じ判定）"}
        teacher = (doc.get("teacher") or {}).get("model") or "教師"
        date = (doc.get("trained") or {}).get("date", "")
        return {"score": lambda f: zlearn.predict(doc, f), "threshold": doc["threshold"],
                "label": f"学習した重み（{teacher}・{date}）"}

    def info(self, cfg: dict) -> dict:
        out = super().info(cfg)
        doc = zlearn.active_weights()
        out["zlearning"] = {"active": doc is not None,
                            "weights": doc["weights"] if doc else zlearn.PRIOR["weights"],
                            "bias": doc["bias"] if doc else zlearn.PRIOR["bias"],
                            "threshold": doc["threshold"] if doc else zlearn.PRIOR["threshold"],
                            "teacher": (doc or {}).get("teacher"), "trained": (doc or {}).get("trained")}
        return out
