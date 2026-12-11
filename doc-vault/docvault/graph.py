"""ナレッジグラフ（取り込み時の抽出・文書横断のグラフ構築・検索）。

採用した手法と理由（文書管理用途向けの組み合わせ）:
  - 抽出: Microsoft GraphRAG / LightRAG と同じく、チャンクごとに LLM でエンティティ・関係を
    抽出し、加えて「上位概念キーワード」（LightRAG の high-level keys）も取る。
    **文書単位で保存**するので、文書の追加・削除がグラフ全体の再構築なしに反映される
    （LightRAG の増分更新の考え方。文書が増え続ける文書管理に必須）。
  - 関係の端点がエンティティ一覧に無いときは端点を補う（ローカル LLM で頻発する欠落対策）。
  - local 検索: HippoRAG 2 の Personalized PageRank。質問に出るエンティティを種に PPR を
    回し、エンティティのスコアをチャンクへ伝播させる（多段の関係をたどる質問に強い）。
  - global 検索: LazyGraphRAG の考え方で、コミュニティ要約は**取り込み時に作らず**、質問時に
    関連の高いコミュニティだけ要約してキャッシュする（取り込みコストを大幅に削減）。
  - コミュニティ検出は依存なしのラベル伝播法（本家の Leiden 法の軽量代替）。
  - 抽出の方式（設定の graph_mode・文書ごとに選べる）:
      standard … LLM がエンティティ・関係・説明を書く（上記）
      fast     … LLM に名前・種別と関係の組だけを書かせる（説明を書かせない。出力が数分の1になり速い）
      terms    … LLM を使わない語の共起グラフ（terms.py。LazyGraphRAG の名詞句グラフの軽量版）
  - 抽出結果は「読み込み結果」（readings.py）ごとに保存し、文書ごとに使用中の結果だけでグラフを作る。
"""
from __future__ import annotations

import bisect
import hashlib
import math
import re
import threading
import unicodedata
from collections import Counter, defaultdict

from . import db, entitydict
from .textutil import BM25Index, as_str_list, parse_score

# 標準の種別（利用者が種別の一覧を決めていないとき。決めた一覧は entitydict.entity_types）
ENTITY_TYPES = "組織 / 人物 / 製品 / 技術 / 設備 / 工程 / 材料 / 規格・法令 / 場所 / 日付・イベント / 指標 / 文書 / 概念"

EXTRACT_SYSTEM = ("あなたはナレッジグラフ構築のための情報抽出器です。"
                  "指示された JSON だけを出力し、他の文章は書かないでください。")

EXTRACT_PROMPT = """[TASK:graph_extract]
以下は文書「{title}」（{locator}）の一部です。重要なエンティティと、エンティティ間の関係、
この部分の主題を表す上位概念キーワードを抽出してください。

出力は次の JSON のみ:
{{"entities": [{{"name": "名称", "type": "種別", "description": "本文に基づく1〜2文の説明"}}],
 "relations": [{{"source": "名称", "target": "名称", "description": "関係の説明", "strength": 5}}],
 "keywords": ["上位概念キーワード（3〜6個）"]}}

- 種別は次から選ぶ: {types}
- name は本文中の表記をそのまま使う（略称と正式名があれば正式名）
- relations の source / target は entities の name と一致させる
- strength は関係の強さ（1〜10 の整数）
- 本文に無いことは書かない
- エンティティは重要なものから最大 15 件、関係は最大 20 件。description は 60 字以内
- 同じエンティティ・関係を繰り返し書かない。JSON を閉じたら、それ以上何も書かない

# テキスト
{text}
"""

COMMUNITY_PROMPT = """[TASK:community_summary]
以下はナレッジグラフで互いに関連の強いエンティティ群（コミュニティ）です。
何についてのまとまりか、タイトルと要約を作ってください。

出力は次の JSON のみ:
{{"title": "短いタイトル", "summary": "エンティティと関係を踏まえた5文以内の要約"}}

# エンティティ
{entities}

# 関係
{relations}
"""

FAST_PROMPT = """[TASK:graph_extract_fast]
以下は文書「{title}」（{locator}）の一部です。重要なエンティティと、エンティティ間の関係を抽出してください。
説明文は書かず、名前だけを短く書きます。

出力は次の JSON のみ:
{{"entities": [["名称", "種別"]], "relations": [["名称", "名称"]], "keywords": ["上位概念キーワード（3〜5個）"]}}

- 種別は次から選ぶ: {types}
- name は本文中の表記をそのまま使う。relations の名称は entities の名称と一致させる
- エンティティは重要なものから最大 12 件、関係は最大 15 件
- 同じものを繰り返し書かない。JSON を閉じたら、それ以上何も書かない

# テキスト
{text}
"""

# 法人格などの接頭・接尾辞（表記ゆれでエンティティが分断されるのを防ぐ）
_CORP_RE = re.compile(
    r"^(?:株式会社|有限会社|合同会社|合資会社|一般社団法人|公益財団法人|\(株\)|㈱|\(有\))"
    r"|(?:株式会社|有限会社|合同会社|合資会社|\(株\)|㈱|\(有\)"
    r"|inc\.?|corp\.?|co\.,?\s*ltd\.?|ltd\.?|k\.k\.)$")


def norm_key(name: str) -> str:
    """エンティティ名の照合キー（NFKC + 空白除去 + 小文字化 + 法人格除去）。"""
    base = "".join(unicodedata.normalize("NFKC", str(name)).split()).casefold()
    s, prev = base, None
    while prev != s:
        prev = s
        s = _CORP_RE.sub("", s).strip("・,、。.-　 「」『』\"'")
    return s or base


# ---------------------------------------------------------------- 抽出（取り込み時）

def extract_chunk(llm, profile: str, sensitivity: str, title: str, chunk: dict,
                  on_progress=None, *, mode: str = "standard",
                  timeout: float | None = None) -> tuple[dict | None, dict]:
    """1チャンクからエンティティ・関係・キーワードを抽出する。(結果 or None, 情報) を返す。

    打ち切り・思考の抑制・切れた JSON の復元は llm.chat_json 側。取り出せなかったら、理由に応じて
    1回だけやり直す（以前は温度 0 の同じ呼び出しを繰り返し、上限で切れる出力に時間が倍かかっていた）:
      - 文章が返った → 「JSON のみ」を念押しして再出力
      - 同じ内容の繰り返しに入った → 温度を上げてもう一度
      - 思考・出力が上限で切れた → ここではやり直さない（思考だけで切れたときは chat_json が上限を広げて 1 回やり直す）
    mode="fast" は説明を書かせない短いプロンプト（出力トークンが少なく速い）。
    timeout は1回の待ち時間（取り込み側が、やり直すたびに長くする）。
    """
    template = FAST_PROMPT if mode == "fast" else EXTRACT_PROMPT
    max_tokens = 2048 if mode == "fast" else 4096
    prompt = template.format(title=title[:80], locator=chunk.get("locator") or "",
                             text=chunk["text"][:3500], types=entitydict.types_prompt())
    data, info = llm.chat_json(profile, prompt, sensitivity=sensitivity, system=EXTRACT_SYSTEM,
                               max_tokens=max_tokens, purpose="ingest", on_progress=on_progress,
                               timeout=timeout)
    if not isinstance(data, dict) and info["finish"] != "length":
        first = info
        if info["finish"] == "repetition":
            again_prompt, temperature = prompt, 0.5
        else:
            again_prompt = (prompt + "\n\n【再出力】前回の出力は JSON として解析できませんでした。"
                            "指示した JSON のみを出力してください。")
            temperature = None
        data, info = llm.chat_json(profile, again_prompt, sensitivity=sensitivity, system=EXTRACT_SYSTEM,
                                   max_tokens=max_tokens, purpose="ingest", temperature=temperature,
                                   on_progress=on_progress, timeout=timeout)
        info["seconds"] = round(info["seconds"] + first["seconds"], 1)
        if not isinstance(data, dict):
            info["reason"] = f"{first['reason']} → やり直しも失敗: {info['reason']}"
    return (_clean_extraction(data) if isinstance(data, dict) else None), info


def _clean_extraction(data: dict) -> dict:
    ents, rels = [], []
    for e in data.get("entities") or []:
        if isinstance(e, str):
            e = {"name": e}
        elif isinstance(e, list) and e:                  # 高速モードの ["名称", "種別"]
            e = {"name": e[0], "type": e[1] if len(e) > 1 else ""}
        if not isinstance(e, dict):
            continue
        name = str(e.get("name", "")).strip()
        if not name or len(name) > 80:
            continue
        ents.append({"name": name, "type": str(e.get("type", "")).strip()[:20] or "概念",
                     "description": str(e.get("description", "")).strip()[:400]})
    known = {norm_key(e["name"]) for e in ents}
    for r in data.get("relations") or []:
        if isinstance(r, list) and len(r) >= 2:          # 高速モードの ["名称", "名称"]
            r = {"source": r[0], "target": r[1], "description": r[2] if len(r) > 2 else ""}
        if not isinstance(r, dict):
            continue
        src, tgt = str(r.get("source", "")).strip(), str(r.get("target", "")).strip()
        if not src or not tgt or norm_key(src) == norm_key(tgt) or len(src) > 80 or len(tgt) > 80:
            continue
        rels.append({"source": src, "target": tgt,
                     "description": str(r.get("description", "")).strip()[:300],
                     "strength": parse_score(r.get("strength"), default=5, lo=1, hi=10)})
        for side in (src, tgt):           # 端点の補完
            if norm_key(side) not in known:
                known.add(norm_key(side))
                ents.append({"name": side, "type": "概念", "description": ""})
    return {"entities": ents, "relations": rels,
            "keywords": as_str_list(data.get("keywords"), limit=8, maxlen=40)}


def mention_rows(doc_id: str, chunk_id: str, data: dict, reading_id: str) -> tuple[list, list]:
    """抽出結果 → entity_mentions / relation_mentions の行。"""
    em = [(norm_key(e["name"]), e["name"], e["type"], e["description"], doc_id, chunk_id, reading_id)
          for e in data["entities"]]
    rm = []
    for r in data["relations"]:
        a, b = norm_key(r["source"]), norm_key(r["target"])
        if a > b:
            a, b = b, a
        rm.append((a, b, r["description"], r["strength"], doc_id, chunk_id, reading_id))
    return em, rm


def save_extraction(doc_id: str, chunk_id: str, data: dict, reading_id: str | None = None) -> None:
    """1チャンクの抽出結果を保存する。reading_id を省くと、その文書の「手動」の読み込み結果に入れる。"""
    from . import readings
    if reading_id is None:
        r = readings.find(doc_id, "graph", "manual")
        if r is None:
            r = readings.start(doc_id, "graph", {"profile": "", "provider": "manual", "model": "手動",
                                                 "endpoint": ""}, restart=False)
            db.write("UPDATE readings SET llm_key='manual', label='手動で登録', status='done' WHERE id=?",
                     (r["id"],))
            readings.set_active(r["id"])
        reading_id = r["id"]
    readings.save_chunk(reading_id, doc_id, chunk_id, "done", data=data)


# ---------------------------------------------------------------- グラフ（検索時）

class KnowledgeGraph:
    """entity_mentions / relation_mentions から作る文書横断グラフ（許可された文書だけ）。"""

    def __init__(self, allowed_docs: set[str] | None, doc_sens: dict[str, str]):
        self.entities: dict[str, dict] = {}
        self.relations: dict[tuple[str, str], dict] = {}
        self.adj: dict[str, dict[str, float]] = defaultdict(dict)
        self.chunk_entities: dict[str, set[str]] = defaultdict(set)
        # エンティティ辞書と手直し（別名をまとめる・外す・種別・関係の追加と削除）をここで当てる
        rules = self.rules = entitydict.load_rules()
        names: dict[str, Counter] = defaultdict(Counter)
        types: dict[str, Counter] = defaultdict(Counter)
        match = bool(rules.match_entries)        # 本文から探す辞書の語があるときだけ、文の照合用に表記を集める
        surfaces: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for r in db.query("SELECT entity_key,name,type,description,doc_id,chunk_id FROM entity_mentions "
                          "WHERE reading_id IN (SELECT id FROM readings WHERE active=1 AND stage='graph')"):
            if allowed_docs is not None and r["doc_id"] not in allowed_docs:
                continue
            key = rules.canon(r["entity_key"])
            if rules.excluded(r["entity_key"], key):
                continue
            ent = self._entity(key, r["name"], r["doc_id"], r["chunk_id"], doc_sens)
            names[key][r["name"]] += 1
            types[key][rules.map_type(r["type"])] += 1
            if r["description"] and r["description"] not in ent["descs"] and len(ent["descs"]) < 6:
                ent["descs"].append(r["description"])
            if match:
                surfaces[r["chunk_id"]][key].add(r["name"])
        # 「本文から探す」辞書の語: LLM が拾わなかったチャンクにも足す
        found: dict[str, dict[str, list]] = {}
        hits = entitydict.text_hits(rules) if match else {}
        for cid, (doc_id, text, spans_of) in hits.items():
            if allowed_docs is not None and doc_id not in allowed_docs:
                continue
            for key, spans in spans_of.items():
                if key in rules.excludes:
                    continue
                ent = self.entities.get(key)
                if ent is not None and cid in ent["chunks"]:
                    continue                       # LLM もこのチャンクで拾っている
                ent = self._entity(key, rules.entries[key]["name"], doc_id, cid, doc_sens)
                ent["found"] += 1
                if not ent["first"]:
                    s0 = spans[0][0]
                    ent["first"] = next((text[a:b].strip() for a, b in entitydict.sentence_spans(text)
                                         if a <= s0 < b), "")[:200]
                found.setdefault(cid, {})[key] = spans
        for key, ent in self.entities.items():
            entry = rules.entries.get(key)
            ent["name"] = entry["name"] if entry else (names[key].most_common(1)[0][0] if names[key] else ent["name"])
            ent["type"] = rules.map_type((entry and entry["type"]) or
                                         (types[key].most_common(1)[0][0] if types[key] else "") or "概念")
            descs = ent.pop("descs") or ([ent["first"]] if ent["first"] else [])
            if entry and entry["description"]:
                descs.insert(0, entry["description"])
            ent["description"] = " / ".join(descs)[:600]
            ent["dict"] = entry is not None
            ent["aliases"] = list(entry["aliases"]) if entry else []
            del ent["first"]
        for r in db.query("SELECT source,target,description,strength,doc_id,chunk_id FROM relation_mentions "
                          "WHERE reading_id IN (SELECT id FROM readings WHERE active=1 AND stage='graph')"):
            if allowed_docs is not None and r["doc_id"] not in allowed_docs:
                continue
            self._add_relation(r["source"], r["target"], r["description"], int(r["strength"] or 5), r["chunk_id"])
        # 辞書の語を本文から足したチャンク: 同じ文に出てくるエンティティと弱く結ぶ（LLM の関係が無いので）。
        # 文ごとに出てくるエンティティをまとめてから、足した語の文だけを見る（組み合わせを総当たりしない）
        extracted = set(self.relations)
        for cid, spans_of in found.items():
            _, text, all_spans = hits[cid]
            starts = [a for a, _ in entitydict.sentence_spans(text)]
            sid = lambda pos: bisect.bisect_right(starts, pos) - 1  # noqa: E731
            in_sent: dict[int, set[str]] = defaultdict(set)
            for key, spans in all_spans.items():
                if key in self.entities:
                    for a, _ in spans:
                        in_sent[sid(a)].add(key)
            low = text.casefold()
            for key, names_ in surfaces[cid].items():
                for surf in names_:
                    needle = entitydict.norm_text(surf).casefold()
                    i = low.find(needle) if needle else -1
                    while i != -1:
                        in_sent[sid(i)].add(key)
                        i = low.find(needle, i + 1)
            done: set[tuple[str, str]] = set()           # 1 チャンクで同じ組は 1 回だけ数える
            for key, spans in spans_of.items():
                others = set().union(*(in_sent[sid(a)] for a, _ in spans)) - {key}
                for other in sorted(others):
                    pair = (key, other) if key <= other else (other, key)
                    if pair not in extracted and pair not in done:
                        done.add(pair)
                        self._add_relation(key, other, "同じ文に出てくる（辞書の語を本文から検出）", 3, cid,
                                           canon=False)
        for rel in rules.relations:                # 手で足した関係
            self._add_relation(rel["source"], rel["target"], rel["description"], int(rel["strength"]), "",
                               canon=False, manual=True)
        for (a, b), rel in self.relations.items():
            rel["description"] = " / ".join(rel.pop("descs"))[:400]
            w = rel["strength"] * (1 + math.log(max(1, rel["count"])))
            self.adj[a][b] = w
            self.adj[b][a] = w
        self._ent_index: BM25Index | None = None

    def _entity(self, key: str, name: str, doc_id: str, chunk_id: str, doc_sens: dict[str, str]) -> dict:
        ent = self.entities.setdefault(key, {"key": key, "name": name, "type": "", "descs": [], "docs": set(),
                                             "chunks": set(), "sensitivity": "public", "found": 0, "first": ""})
        ent["docs"].add(doc_id)
        ent["chunks"].add(chunk_id)
        if doc_sens.get(doc_id, "internal") != "public":
            ent["sensitivity"] = "internal"
        self.chunk_entities[chunk_id].add(key)
        return ent

    def _add_relation(self, a: str, b: str, description: str, strength: int, chunk_id: str, *,
                      canon: bool = True, manual: bool = False) -> None:
        if canon:
            a, b = self.rules.canon(a), self.rules.canon(b)
        if a == b or a not in self.entities or b not in self.entities:
            return
        pair = (a, b) if a <= b else (b, a)
        if pair in self.rules.hidden:
            return
        rel = self.relations.setdefault(pair, {"source": pair[0], "target": pair[1], "descs": [], "strength": 0,
                                               "chunks": set(), "count": 0, "manual": False})
        if description and description not in rel["descs"] and len(rel["descs"]) < 3:
            if manual:
                rel["descs"].insert(0, description)
            else:
                rel["descs"].append(description)
        rel["strength"] = max(rel["strength"], strength)
        if chunk_id:
            rel["chunks"].add(chunk_id)
        rel["count"] += 1
        rel["manual"] = rel["manual"] or manual

    # -------------------------------------------------- 種エンティティ
    def entity_index(self) -> BM25Index:
        if self._ent_index is None:
            idx = BM25Index()
            for key, e in self.entities.items():
                idx.add(key, f"{e['name']} {e['name']} {' '.join(e['aliases'])} {e['type']} {e['description'][:200]}")
            self._ent_index = idx
        return self._ent_index

    def seed_entities(self, question: str, keywords: list[str]) -> dict[str, float]:
        """質問・キーワードに対応するエンティティ（PPR の種）とその重み。"""
        seeds: dict[str, float] = defaultdict(float)
        q = norm_key(question)
        for key, e in self.entities.items():
            if len(key) >= 2 and key in q:
                seeds[key] += 2.0 + min(1.0, len(key) / 10)
        for akey, key in self.rules.alias.items():          # 辞書の別名で聞かれても正式名のエンティティへ
            if key in self.entities and len(akey) >= 2 and akey in q:
                seeds[key] += 2.0 + min(1.0, len(akey) / 10)
        for kw in keywords:
            k = self.rules.canon(norm_key(kw))
            if len(k) < 2:
                continue
            if k in self.entities:
                seeds[k] += 1.5
                continue
            for key in self.entities:
                if len(key) >= 2 and (k in key or key in k):
                    seeds[key] += 0.6
        for key, score in self.entity_index().search(" ".join([question, *keywords]), k=6):
            seeds[key] += min(1.0, score / 8)
        return dict(sorted(seeds.items(), key=lambda t: -t[1])[:12])

    # -------------------------------------------------- Personalized PageRank
    def ppr(self, seeds: dict[str, float], *, damping: float = 0.8, iters: int = 30) -> dict[str, float]:
        if not seeds:
            return {}
        total = sum(seeds.values())
        p = {k: v / total for k, v in seeds.items()}
        rank = dict(p)
        out_w = {n: sum(nb.values()) for n, nb in self.adj.items()}
        for _ in range(iters):
            nxt: dict[str, float] = defaultdict(float)
            for k, v in p.items():
                nxt[k] += (1 - damping) * v
            dangling = 0.0
            for node, r in rank.items():
                nbrs = self.adj.get(node)
                if not nbrs:
                    dangling += r
                    continue
                share = damping * r / out_w[node]
                for nb, w in nbrs.items():
                    nxt[nb] += share * w
            for k, v in p.items():            # 行き止まりの質量は種へ戻す
                nxt[k] += damping * dangling * v
            delta = sum(abs(nxt.get(k, 0) - rank.get(k, 0)) for k in set(nxt) | set(rank))
            rank = dict(nxt)
            if delta < 1e-6:
                break
        return rank

    def explain_chunks(self, seeds: dict[str, float], rank: dict[str, float], chunk_ids,
                       *, top: int = 3, max_hops: int = 4) -> dict[str, dict]:
        """根拠マップ用: 段落ごとに、点数に効いたエンティティ（上位 top 件）と、質問の種のエンティティから
        そこまでの関係の道（名前の列。種 → … → エンティティ）を返す。

        PPR は確率の伝播なので「この道を通った」とは言い切れないが、種から最短でつながる道を示す
        （画面では「関係をたどって」と表示する）。種からの探索は 1 回だけ（複数の種から同時に幅優先）。
        """
        prev: dict[str, str | None] = {s: None for s in seeds if s in self.entities}
        frontier = list(prev)
        for _ in range(max_hops):
            nxt = []
            for node in frontier:
                for nb in sorted(self.adj.get(node, {}), key=lambda x: -self.adj[node][x]):
                    if nb not in prev:
                        prev[nb] = node
                        nxt.append(nb)
            frontier = nxt
            if not frontier:
                break
        out: dict[str, dict] = {}
        for cid in chunk_ids:
            keys = [k for k in self.chunk_entities.get(cid, ()) if rank.get(k, 0) > 0]
            if not keys:
                continue
            keys.sort(key=lambda k: (-rank[k] / math.log(2 + len(self.entities[k]["chunks"])), k))
            best = keys[0]
            path, node = [], best if best in prev else None
            while node is not None:
                path.append(self.entities[node]["name"])
                node = prev[node]
            out[cid] = {"entities": [self.entities[k]["name"] for k in keys[:top]],
                        "path": path[::-1] or [self.entities[best]["name"]]}
        return out

    def rank_chunks(self, rank: dict[str, float], k: int = 20) -> list[tuple[str, float]]:
        """エンティティの PPR スコアをチャンクへ伝播（出現エンティティの和、頻出語は割引）。"""
        scores: dict[str, float] = defaultdict(float)
        for key, r in rank.items():
            ent = self.entities.get(key)
            if not ent or r <= 0:
                continue
            damp = 1.0 / math.log(2 + len(ent["chunks"]))
            for cid in ent["chunks"]:
                scores[cid] += r * damp
        return sorted(scores.items(), key=lambda t: (-t[1], t[0]))[:k]

    def context(self, rank: dict[str, float], *, n_ent: int = 10, n_rel: int = 16) -> dict:
        top = [k for k, _ in sorted(rank.items(), key=lambda t: -t[1])
               if k in self.entities][:n_ent]
        tops = set(top)
        rels = [r for (a, b), r in self.relations.items() if a in tops or b in tops]
        rels.sort(key=lambda r: -(r["strength"] * (2 if (r["source"] in tops and r["target"] in tops) else 1)))
        return {"entities": [self.entities[k] for k in top], "relations": rels[:n_rel]}

    # -------------------------------------------------- コミュニティ
    def communities(self) -> list[dict]:
        nodes = sorted(self.entities)
        labels = label_propagation(nodes, self.adj)
        groups: dict[int, list[str]] = defaultdict(list)
        for n in nodes:
            groups[labels[n]].append(n)
        out = []
        for i, members in enumerate(sorted(groups.values(), key=lambda m: (-len(m), m[0]))):
            sens = "internal" if any(self.entities[m]["sensitivity"] != "public" for m in members) \
                else "public"
            out.append({"id": f"C{i + 1}", "members": members, "size": len(members),
                        "sensitivity": sens,
                        "signature": hashlib.sha1("\n".join(members).encode("utf-8")).hexdigest()})
        return out

    def community_text(self, com: dict, *, limit: int = 30) -> tuple[str, str]:
        members = sorted(com["members"], key=lambda k: -len(self.adj.get(k, {})))[:limit]
        mset = set(com["members"])
        ent_lines = "\n".join(f"- {self.entities[k]['name']}（{self.entities[k]['type']}）: "
                              f"{self.entities[k]['description'][:200]}" for k in members)
        rel_lines = "\n".join(
            f"- {self.entities[r['source']]['name']} — {self.entities[r['target']]['name']}: "
            f"{r['description'][:150]}"
            for (a, b), r in self.relations.items() if a in mset and b in mset)[:3500]
        return ent_lines[:4000], rel_lines or "（なし）"

    def to_payload(self, *, limit: int = 300, group_of: dict[str, str] | None = None) -> dict:
        """GUI のグラフ表示用（graphview.js の形式）。

        group_of（文書 → フォルダ）を渡すと、各エンティティに folder（出てくる文書が最も多いフォルダ）と
        folders（出てくるフォルダの一覧。2件以上なら画面で輪を描く）を付ける（フォルダで色分けする用）。
        """
        coms = self.communities()
        com_of = {m: c["id"] for c in coms for m in c["members"]}
        deg = {k: len(self.adj.get(k, {})) for k in self.entities}
        keep = sorted(self.entities, key=lambda k: (-deg[k], k))[:limit]
        kset = set(keep)
        titles = {d["id"]: d["title"] for d in db.list_docs()}
        nodes = [{"id": k, "name": self.entities[k]["name"], "type": self.entities[k]["type"],
                  "degree": deg[k], "community": com_of.get(k, ""),
                  "description": self.entities[k]["description"][:300],
                  "docs": [titles.get(d, d) for d in sorted(self.entities[k]["docs"])][:8],
                  "doc_ids": sorted(self.entities[k]["docs"])[:8],
                  "dict": self.entities[k]["dict"], "aliases": self.entities[k]["aliases"][:20],
                  "found": self.entities[k]["found"]}
                 for k in keep]
        if group_of is not None:
            for node in nodes:
                counts = Counter(group_of.get(d, "") for d in self.entities[node["id"]]["docs"])
                ranked = sorted(counts, key=lambda g: (-counts[g], g))
                node["folder"] = folder_label(ranked[0]) if ranked else folder_label("")
                node["folders"] = [folder_label(g) for g in ranked]
        edges = [{"source": a, "target": b, "strength": r["strength"],
                  "description": r["description"][:200], "manual": r["manual"]}
                 for (a, b), r in self.relations.items() if a in kset and b in kset]
        cached = {row["signature"]: row for row in db.query(
            "SELECT signature,title,summary FROM community_cache")}
        communities = []
        for c in coms:
            hit = cached.get(c["signature"])
            names = [self.entities[m]["name"] for m in c["members"][:3]]
            communities.append({"id": c["id"], "size": c["size"],
                                "title": hit["title"] if hit else "・".join(names)[:80],
                                "summary": hit["summary"] if hit else
                                ("メンバー: " + "、".join(self.entities[m]["name"] for m in c["members"][:10])
                                 if c["size"] >= 2 else "")})
        return {"nodes": nodes, "edges": edges, "communities": communities,
                "total_nodes": len(self.entities), "total_edges": len(self.relations),
                "truncated": len(self.entities) > limit}


def folder_label(path: str) -> str:
    return path or "（フォルダなし）"


def folder_group(folder: str, base: str = "", depth: int = 0) -> str:
    """文書のフォルダを、表示するまとまりにする。base（絞り込み中のフォルダ）から depth 階層下までで切る。

    depth=0 はフォルダそのまま。例: folder="社内/品質/2026", base="社内", depth=1 → "社内/品質"
    """
    folder = (folder or "").strip("/")
    if depth <= 0:
        return folder
    base = (base or "").strip("/")
    if base and not (folder == base or folder.startswith(base + "/")):
        return folder
    rest = folder[len(base):].strip("/") if base else folder
    parts = [x for x in rest.split("/") if x][:depth]
    return "/".join([base] + parts if base else parts) if parts else base


def group_payload(g: KnowledgeGraph, group_of: dict[str, str], *, kind: str, names: dict[str, str] | None = None,
                  color_of: dict[str, str] | None = None, parent_of: dict[str, str] | None = None,
                  limit: int = 300, max_edges_per_node: int = 8) -> dict:
    """フォルダ（または文書）を丸、共通のエンティティを線にした全体図（graphview.js の形式）。

    group_of: 文書 → まとまり（フォルダのパス、または文書 ID）。color_of: まとまり → 色分けの名前
    （フォルダの全体図は1つ上の階層、文書の全体図は文書のフォルダ）。線の強さは共通のエンティティの
    IDF の和（多くのまとまりに出てくるありふれたエンティティほど軽く数える）。線は各丸の強い順に
    max_edges_per_node 本まで（毛玉にならないように）。
    """
    names = names or {}
    color_of = color_of or {}
    parent_of = parent_of or {}
    members: dict[str, set[str]] = defaultdict(set)      # まとまり → エンティティ
    docs_of: dict[str, set[str]] = defaultdict(set)
    for doc_id, grp in group_of.items():
        docs_of[grp].add(doc_id)
    for key, ent in g.entities.items():
        for d in ent["docs"]:
            if d in group_of:
                members[group_of[d]].add(key)
    groups = sorted(docs_of, key=lambda x: (-len(members.get(x, ())), x))
    truncated = len(groups) > limit
    groups = groups[:limit]
    gset = set(groups)
    df: Counter = Counter()
    for grp in groups:
        for key in members.get(grp, ()):
            df[key] += 1
    n_groups = max(1, len(groups))
    idf = {key: math.log(1 + n_groups / c) for key, c in df.items()}
    inverted: dict[str, list[str]] = defaultdict(list)
    for grp in groups:
        for key in members.get(grp, ()):
            inverted[key].append(grp)
    cap = max(20, n_groups // 2)                          # ほぼ全部に出る語は線の計算から外す（速さのため）
    pair_score: dict[tuple[str, str], float] = defaultdict(float)
    pair_shared: dict[tuple[str, str], list[str]] = defaultdict(list)
    for key, grps in inverted.items():
        if len(grps) < 2 or len(grps) > cap:
            continue
        grps = sorted(grps)
        for i, a in enumerate(grps):
            for b in grps[i + 1:]:
                pair_score[(a, b)] += idf[key]
                pair_shared[(a, b)].append(key)
    best: dict[str, list[tuple[float, tuple[str, str]]]] = defaultdict(list)
    for pair, score in pair_score.items():
        best[pair[0]].append((score, pair))
        best[pair[1]].append((score, pair))
    keep_pairs: set[tuple[str, str]] = set()
    for grp, lst in best.items():
        for _, pair in sorted(lst, key=lambda t: (-t[0], t[1]))[:max_edges_per_node]:
            keep_pairs.add(pair)
    top = max((pair_score[p] for p in keep_pairs), default=1.0) or 1.0
    titles = {d["id"]: d["title"] for d in db.list_docs()}
    deg = Counter()
    edges = []
    for a, b in sorted(keep_pairs, key=lambda p: -pair_score[p]):
        shared = sorted(pair_shared[(a, b)], key=lambda k: (-idf[k], k))
        deg[a] += 1
        deg[b] += 1
        edges.append({"source": f"g:{a}", "target": f"g:{b}",
                      "strength": max(1, min(10, round(1 + 9 * pair_score[(a, b)] / top))),
                      "shared": len(shared),
                      "description": f"共通のエンティティ {len(shared)} 件: "
                                     + "・".join(g.entities[k]["name"] for k in shared[:8])
                                     + ("…" if len(shared) > 8 else "")})
    unit = "フォルダ" if kind == "folder" else "文書"
    nodes = []
    for grp in groups:
        ents = members.get(grp, set())
        # そのまとまりで目立つエンティティ: そこでの出現が多く、ほかのまとまりに少ないもの
        local = Counter()
        for key in ents:
            local[key] = sum(1 for d in g.entities[key]["docs"] if group_of.get(d) == grp)
        main = sorted(ents, key=lambda k: (-(local[k] * idf.get(k, 0)), k))[:8]
        doc_ids = sorted(docs_of[grp], key=lambda d: titles.get(d, d))
        label = names.get(grp) or (folder_label(grp) if kind == "folder" else titles.get(grp, grp))
        nodes.append({
            "id": f"g:{grp}", "key": grp, "kind": kind, "name": label, "type": unit,
            "size": len(ents), "degree": deg[grp], "degLabel": f"つながる{unit}",
            "community": parent_of.get(grp, ""), "folder": color_of.get(grp) or folder_label(grp),
            "description": (f"文書 {len(doc_ids)} 件・エンティティ {len(ents)} 件。"
                            + ("主なエンティティ: " + "・".join(g.entities[k]["name"] for k in main) if main
                               else "グラフのある文書がありません")),
            "entities": [g.entities[k]["name"] for k in main],
            "docs": [titles.get(d, d) for d in doc_ids][:8], "doc_ids": doc_ids[:8], "doc_count": len(doc_ids),
        })
    return {"view": "folders" if kind == "folder" else "docs", "nodes": nodes, "edges": edges, "communities": [],
            "total_nodes": len(docs_of), "total_edges": len(pair_score), "truncated": truncated}


def label_propagation(nodes: list[str], adj: dict[str, dict[str, float]],
                      *, max_iter: int = 20) -> dict[str, int]:
    """決定論的なラベル伝播法（ソート順に走査・タイは最小ラベル）。"""
    labels = {n: i for i, n in enumerate(nodes)}
    for _ in range(max_iter):
        changed = False
        for n in nodes:
            nbrs = adj.get(n)
            if not nbrs:
                continue
            weight: dict[int, float] = defaultdict(float)
            for m, w in nbrs.items():
                if m in labels:
                    weight[labels[m]] += w
            if not weight:
                continue
            best_w = max(weight.values())
            best = min(lbl for lbl, w in weight.items() if w == best_w)
            if best != labels[n]:
                labels[n] = best
                changed = True
        if not changed:
            break
    return labels


def summarize_community(llm, profile: str, graph: KnowledgeGraph, com: dict) -> dict:
    """コミュニティ要約（キャッシュ優先。無ければ LLM で作って保存）。"""
    row = db.one("SELECT title,summary FROM community_cache WHERE signature=?", (com["signature"],))
    if row:
        return {"title": row["title"], "summary": row["summary"]}
    ent_lines, rel_lines = graph.community_text(com)
    title = "・".join(graph.entities[m]["name"] for m in com["members"][:3])[:80]
    summary = ""
    if llm is not None and profile:
        data, _ = llm.chat_json(profile, COMMUNITY_PROMPT.format(entities=ent_lines, relations=rel_lines),
                                sensitivity=com["sensitivity"], system=EXTRACT_SYSTEM,
                                max_tokens=2048, purpose="ingest")
        if isinstance(data, dict):
            title = str(data.get("title") or title).strip()[:80]
            summary = str(data.get("summary") or "").strip()[:1500]
    if not summary:
        return {"title": title, "summary": ent_lines[:800]}
    db.write("INSERT OR REPLACE INTO community_cache(signature,title,summary,sensitivity,created_at) "
             "VALUES(?,?,?,?,?)", (com["signature"], title, summary, com["sensitivity"], db.now()))
    return {"title": title, "summary": summary}


# ---------------------------------------------------------------- キャッシュ

_cache_lock = threading.Lock()
_cache: dict[tuple, KnowledgeGraph] = {}


def get_graph(allowed_docs: set[str] | None, doc_sens: dict[str, str]) -> KnowledgeGraph:
    """リビジョン（文書・辞書）× 許可文書集合 ごとにグラフをキャッシュする。"""
    key = (db.revision(), entitydict.revision(), str(db.DATA_DIR),
           hashlib.sha1("\n".join(sorted(allowed_docs)).encode()).hexdigest()
           if allowed_docs is not None else "*",
           hashlib.sha1(repr(sorted(doc_sens.items())).encode()).hexdigest())
    with _cache_lock:
        g = _cache.get(key)
        if g is None:
            if len(_cache) > 8:
                _cache.clear()
            g = KnowledgeGraph(allowed_docs, doc_sens)
            _cache[key] = g
        return g
