"""Sparse, field-separated features for lightweight patent review."""

from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

from classification_symbols import parse_codes

KINDS = {"ipc": "IPC", "fi": "FI", "cpc": "CPC", "fterm": "F-term"}
DEFAULTS = dict(title=1.5, abstract=1, ipc=1, fi=1, cpc=1, fterm=1)
PURPOSES = {"precision": .6, "balanced": .5, "recall": .4}


def hierarchy(field, value):
    if isinstance(value, list):
        value = ";".join(item for item in value if isinstance(item, str))
    try:
        codes = parse_codes(KINDS[field], value or "")
    except ValueError:
        return []  # Never fall back to arbitrary text from malformed classification fields.
    tokens = set()
    for code in codes:
        if field == "fterm":
            tokens.update((code[:5], code[:7], code))
        else:
            tokens.update((code[:1], code[:3], code[:4]))
            if "/" in code:
                tokens.update((code.split("/")[0] + "/00", code.split(",")[0].split("@")[0],
                               code.split("@")[0], code))
    return sorted(tokens)


def normalize_options(options=None):
    options = {} if options is None else options
    if not isinstance(options, dict) or options.keys() - {"weights", "purpose", "hold_band", "review_order"}:
        raise ValueError("軽量学習の設定を確認してください。")
    weights = options.get("weights", {})
    if not isinstance(weights, dict) or weights.keys() - DEFAULTS.keys():
        raise ValueError("重みを指定する項目を確認してください。")
    weights = DEFAULTS | weights
    if not any(weights.values()) or any(type(w) not in (int, float) or not 0 <= w <= 5 for w in weights.values()):
        raise ValueError("重みは0〜5で指定し、少なくとも1項目を有効にしてください。")
    purpose = options.get("purpose", "balanced")
    order = options.get("review_order", "uncertainty")
    band = options.get("hold_band", .1)
    if not isinstance(purpose, str) or purpose not in PURPOSES or order not in ("uncertainty", "disagreement", "diversity"):
        raise ValueError("目的または確認順を確認してください。")
    if type(band) not in (int, float) or not 0 <= band <= .4:
        raise ValueError("保留幅は0〜0.4で指定してください。")
    return dict(weights=weights, purpose=purpose, threshold=PURPOSES[purpose], hold_band=float(band), review_order=order)


def fit_fields(rows, indices, y, cancelled, weights):
    blocks = {}
    for field, weight in weights.items():
        if not weight:
            continue
        if cancelled():
            raise ValueError("処理を停止しました。")
        if field in KINDS:
            docs = [hierarchy(field, row.get(field)) for row in rows]
            vectorizer = TfidfVectorizer(analyzer=iter, binary=True)
        else:
            docs = [(row.get(field) or "").strip()[:6000] for row in rows]
            n = 2 if any(len(docs[i]) >= 2 for i in indices) else 1
            vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(n, 4), max_features=16000, sublinear_tf=True)
        if any(docs[i] for i in indices):
            vectorizer.fit([docs[i] for i in indices])
            blocks[field] = vectorizer.transform(docs) * weight
    if not blocks:
        raise ValueError("学習に使えるタイトル・要約・分類がありません。")
    x = hstack(list(blocks.values()), format="csr")
    model = LogisticRegression(class_weight="balanced", max_iter=500, random_state=42).fit(x[indices], y)
    scores = model.predict_proba(x)[:, 1]
    votes = []
    for block in blocks.values():
        single = LogisticRegression(class_weight="balanced", max_iter=500, random_state=42).fit(block[indices], y)
        votes.append(single.predict_proba(block)[:, 1])
    disagreement = [max(column) - min(column) for column in zip(*votes)] if len(votes) > 1 else [0.] * len(rows)
    support = [sum(block[i].nnz for block in blocks.values()) for i in range(len(rows))]
    return scores, disagreement, support


def review_queue(rows, scores, disagreement, support, options):
    threshold, band = options["threshold"], options["hold_band"]
    items = []
    for i, row in enumerate(rows):
        if row.get("label") in ("keep", "exclude"):
            continue
        uncertainty = 1 - min(1., abs(float(scores[i]) - threshold) / .5)
        decision = "hold" if not support[i] or abs(float(scores[i]) - threshold) <= band else (
            "keep" if scores[i] > threshold else "exclude")
        items.append(dict(id=row["id"], relevance=round(float(scores[i]), 4), decision=decision,
                          uncertainty=round(uncertainty, 4), disagreement=round(float(disagreement[i]), 4),
                          family=row.get("family") or row.get("content_key") or row["id"]))
    key = options["review_order"]
    items.sort(key=lambda item: (-item[key] if key != "diversity" else 0, item["id"]))
    if key == "diversity":
        # Greedy family interleaving avoids spending the start of a review batch on near-duplicates.
        pending, items = items, []
        while pending:
            used = {item["family"] for item in items[-1:]}
            index = next((i for i, item in enumerate(pending) if item["family"] not in used), 0)
            items.append(pending.pop(index))
    return items
