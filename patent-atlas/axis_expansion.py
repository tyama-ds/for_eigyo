"""Read-only axis previews on the latest saved Boolean tree."""
from dataclasses import replace

from query_formats import (Node, build_tree, describe_tree, export_query, group,
                           tree_data, tree_from_data, walk_tree)
from query_scoring import score_tree


def axes(node, path="root"):
    """A pure text union is one axis. Never expose NOT's right subtree."""
    if node.op == "text" or (node.op == "or" and all(n.op in ("text", "or") for n in walk_tree(node))):
        yield path, [n.value for n in walk_tree(node) if n.op == "text"]
    else:
        for i, child in enumerate(node.children[:1] if node.op == "not" else node.children):
            yield from axes(child, f"{path}.{i}")


def preview_expansion(query, rows, body):
    if not query or not query.get("id") or query["id"] != body.get("query_id"):
        raise ValueError("最新の検索式を読み直してください。")
    base = build_tree(query)
    available = dict(axes(base))
    edits = {}
    items = body.get("expansions")
    if not isinstance(items, list) or not 1 <= len(items) <= len(available):
        raise ValueError("展開する軸を選んでください。")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("展開条件が不正です。")
        axis, mode, terms = item.get("axis"), item.get("mode"), item.get("terms")
        if not isinstance(axis, str) or axis not in available or axis in edits:
            raise ValueError("展開する軸を確認してください。")
        if mode not in ("optional", "required", "separate"):
            raise ValueError("展開方法を確認してください。")
        if not isinstance(terms, list) or not 1 <= len(terms) <= 24:
            raise ValueError("各軸の追加語は1〜24個です。")
        nodes = [tree_from_data(dict(op="text", value=t)) for t in terms]
        edits[axis] = mode, group("or", dict.fromkeys(nodes))

    ipc = body.get("ipc")
    classification = tree_from_data(dict(op="class", system="IPC", value=ipc)) if ipc else None
    first = next(iter(edits))

    def rewrite(node, kind, path="root"):
        if path in edits:
            mode, extra = edits[path]
            if kind == "classification":
                return classification if path == first else node
            if kind == "selected" and mode == "separate":
                return extra
            widen = kind == "broad" or (kind == "selected" and mode == "optional")
            return group("or" if widen else "and", [node, extra])
        return replace(node, children=tuple(rewrite(c, kind, f"{path}.{i}") for i, c in enumerate(node.children)))

    def proposal(kind):
        data = tree_data(rewrite(base, kind))
        tree = tree_from_data(data)
        draft = dict(query, boolean_tree=data)
        output = export_query(draft, "jplatpat", allow_unverified=body.get("allow_unverified", False))
        return dict(kind=kind, boolean_tree=data, expression=describe_tree(tree),
                    score=score_tree(tree, rows), export=output)

    kinds = ["broad", "narrow"] + (["classification"] if classification else [])
    return dict(selected=proposal("selected"), proposals=[proposal(k) for k in kinds])
