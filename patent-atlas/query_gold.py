"""Retrospective query evaluation, independent from the working labels."""
from common import normalize_publication_id
from query_formats import build_tree
from query_scoring import evaluate, row_codes


def family(row):
    value = row.get("family") or row.get("family_id")
    return ("family", value) if value else ("id", normalize_publication_id(row["id"]))


def freeze_gold(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5000:
        raise ValueError("評価用公報は1〜5000件の配列で指定してください。")
    result, ids, labels = [], set(), {}
    size = 0
    for number, record in enumerate(rows, 1):
        if not isinstance(record, dict):
            raise ValueError("各公報をオブジェクトで指定してください。")
        row = {}
        for field in ("id", "gold", "family", "family_id", "title", "abstract", "ipc", "fi", "fterm", "cpc"):
            value = record.get(field, "")
            if not isinstance(value, str) or len(value) > (256 if field in ("id", "family", "family_id") else 50000):
                raise ValueError(f"評価データ{number}件目の {field} は規定の長さの文字列で指定してください。")
            size += len(value.encode("utf-8"))
            row[field] = value.strip()
        if size > 20 * 1024 * 1024:
            raise ValueError("固定評価セットの上限は20 MBです。")
        codes = row_codes(row)
        for kind, parsed in codes.items():
            field = kind.lower().replace("-", "")
            if row[field] and not parsed:
                raise ValueError(f"評価データ{number}件目の {field} を解析できません。")
        publication = normalize_publication_id(row["id"])
        if not any(c.isalnum() for c in publication) or publication in ids or not (row["title"] or row["abstract"]):
            raise ValueError("重複のないIDと、名称または要約が必要です。")
        if row["family"] and row["family_id"] and row["family"] != row["family_id"]:
            raise ValueError("ファミリーIDが矛盾しています。")
        label = row["gold"]
        if label not in ("keep", "hard_negative") or labels.setdefault(family(row), label) != label:
            raise ValueError("同一ファミリーのgoldをkeepまたはhard_negativeに統一してください。")
        ids.add(publication)
        result.append(row)
    return result


def score_gold(query, gold, current):
    tree = build_tree(query)
    groups, by_id, hits = {}, {}, {}
    for row in gold:
        key = family(row)
        groups.setdefault(key, row)
        by_id[normalize_publication_id(row["id"])] = key
        if evaluate(tree, row):
            hits.setdefault(key, row["id"])
    present, overlap, new = set(), set(), set()
    for row in current:
        key = by_id.get(normalize_publication_id(row["id"]), family(row))
        present.add(key)
        if key in groups and row.get("label") in ("keep", "exclude"):
            overlap.add(key)
        if key not in groups and evaluate(tree, row):
            new.add(key)
    keep = [k for k, r in groups.items() if r["gold"] == "keep"]
    negatives = [k for k, r in groups.items() if r["gold"] == "hard_negative"]
    missed = [groups[k]["id"] for k in keep if k not in hits]
    mixed = [hits[k] for k in negatives if k in hits]
    captured = len(keep) - len(missed)
    return dict(keep_total=len(keep), keep_hit=captured, missed_keep_ids=missed,
                keep_capture=captured / len(keep) if keep else None,
                hard_negative_total=len(negatives), hard_negative_hit=len(mixed), hard_negative_hit_ids=mixed,
                hard_negative_rate=len(mixed) / len(negatives) if negatives else None,
                missing_ids=[r["id"] for k, r in groups.items() if k not in present],
                training_overlap_count=len(overlap), new_family_count=len(new))
