"""実際の LLM の点検と、調査が LLM を呼んだ記録（v0.19.0・調査 第 4 段 4-1）。

- 記録: 調査ごとに LLM を呼んだ記録（何の仕事か・秒数・読み直し・送った字数と返った字数・形の崩れ）を
  research_calls に残す（research.Caller が書く）。報告書の「調査の記録」から見られる。
- 点検: フォルダを 1 つと標準のひな形（顧客・製品の比較・経緯。3 つ続けても可）を選び、深さ「浅い」で調査を流す。
  終わったら「点検の結果」のカードに、LLM 1 回の時間（中央値・最長）と深さごとの所要時間の見込み・形が崩れた回数・
  引用の確認で落ちた事実の割合と、そのうち近い引用だった割合・文の末尾に事実の番号を付けた割合・〔出典なし〕の文の数を
  まとめ、数字から設定の見直し（おすすめ）を出す。おすすめは押したときだけ設定を変える（自動では変えない）。
  点検で作った報告書はふつうの報告書として残る（題名の頭に「点検:」）。LLM の回数は浅い 1 テーマで 10〜12 回。
"""
from __future__ import annotations

import json
import statistics
import time

from . import db, folders
from . import research as R
from . import research_trace as trace
from .config import load_config, save_config
from .llm import LLM, THINK_METHODS, think_method

BUILTINS = ("customer", "compare", "timeline")       # 点検に使う標準のひな形
SLOW = 60.0             # 1 回の中央値がこれを超えたら「既定の深さを浅いに」「自動の更新は夜に」
NUMS_MIN = 0.5          # 事実の番号を付けた文がこれ未満なら「事実の番号を頼まない」
BROKEN_MAX = 0.2        # 形が崩れた呼び出しがこれを超えたら「1 回に渡す段落を減らす」
SMALL_BATCH = 3         # 「1 回に渡す段落を減らす」で使う段落の数
NIGHT = "21:00"         # 「自動の更新は夜に」の時刻
THINK_MIN = 300         # 計画・抜き出しの思考の字数の中央値がこれ以上なら「調査では思考を止める」（推論モデル）
THINK_RATIO = 0.3       # または、思考が答えとの合計のこの割合以上
DAY_FROM, DAY_TO = 6, 21  # この時間帯（6:00〜20:59）の自動の更新を夜に移す
KEEP = 10               # 一覧に返す点検の数

TASKS = {"research_plan": "計画", "research_plan_compare": "計画", "research_plan_timeline": "計画",
         "research_extract": "事実の抜き出し", "research_extract_compare": "事実の抜き出し",
         "research_extract_timeline": "事実の抜き出し", "research_section": "節の執筆", "research_target": "節の執筆",
         "research_period": "時期の流れ", "research_summary": "要旨", "research_compare_summary": "要旨",
         "research_timeline_summary": "要旨", "research_rewrite": "書き直し"}
SHAPES = {"salvaged": "途中まで取り出した", "cut": "上限で切れた", "unreadable": "JSON が読めない", "error": "呼べなかった"}
BROKEN = ("salvaged", "cut", "unreadable")
JSON_TASKS = ("research_plan", "research_extract")       # 形（JSON）で答えさせる仕事（崩れの割合はこの中で見る）


# ---------------------------------------------------------------- LLM を呼んだ記録

def _calls(rids: list[str]) -> list[dict]:
    if not rids:
        return []
    marks = ",".join("?" * len(rids))
    return [dict(r) for r in db.query(f"SELECT * FROM research_calls WHERE research_id IN ({marks}) "
                                      "ORDER BY at, rowid", tuple(rids))]


def _broken(c: dict) -> bool:
    return c["shape"] in BROKEN or int(c["retries"] or 0) > 0


def summarize(calls: list[dict]) -> dict:
    """呼び出しの記録のまとめ: 回数・秒数（合計・中央値・最長）・読み直し・形の崩れ・字数・仕事ごと。"""
    done = [c for c in calls if c["shape"] != "error"]
    secs = [float(c["seconds"]) for c in done]
    by: dict[str, dict] = {}
    for c in calls:
        x = by.setdefault(TASKS.get(c["task"], c["task"] or "その他"), {"n": 0, "seconds": 0.0, "broken": 0})
        x["n"] += 1
        x["seconds"] = round(x["seconds"] + float(c["seconds"]), 1)
        x["broken"] += int(_broken(c))
    shaped = [c for c in done if str(c["task"]).startswith(JSON_TASKS)]
    # 思考（v0.27.0）: 計画・抜き出し（JSON の呼び出し）の思考の字数。中央値・答えとの合計に占める割合・上限を広げた回数
    thinks = [int(c.get("think") or 0) for c in shaped]
    t_sum, g_sum = sum(thinks), sum(int(c["got"] or 0) for c in shaped)
    return {"n": len(calls), "errors": len(calls) - len(done), "seconds": round(sum(secs), 1),
            "think_median": int(statistics.median(thinks)) if thinks else 0,
            "think_ratio": round(t_sum / (t_sum + g_sum), 3) if t_sum + g_sum else 0.0,
            "think_calls": sum(1 for t in thinks if t > 0),
            "grown": sum(1 for c in calls if int(c.get("grown") or 0)),
            "shaped": len(shaped), "broken_shaped": sum(1 for c in shaped if _broken(c)),
            "median": round(statistics.median(secs), 1) if secs else 0.0, "max": round(max(secs), 1) if secs else 0.0,
            "retries": sum(int(c["retries"] or 0) for c in calls), "broken": sum(1 for c in done if _broken(c)),
            "sent": sum(int(c["sent"] or 0) for c in calls), "got": sum(int(c["got"] or 0) for c in calls),
            "tasks": [dict(v, label=k) for k, v in by.items()]}


def calls_of(rid: str) -> dict:
    """GET /api/research/{id}/calls: その調査が LLM を呼んだ記録（古い順）とまとめ。"""
    if not R.get(rid):
        raise LookupError("調査が見つかりません")
    rows = _calls([rid])
    return {"calls": [{"at": c["at"], "task": c["task"], "label": TASKS.get(c["task"], c["task"] or "その他"),
                       "seconds": c["seconds"], "retries": c["retries"], "sent": c["sent"], "got": c["got"],
                       "shape": c["shape"], "shape_label": SHAPES.get(c["shape"], ""), "note": c["note"],
                       "think": int(c.get("think") or 0), "grown": bool(c.get("grown")), "llm": c.get("llm") or ""}
                      for c in rows],
            "summary": summarize(rows)}


# ---------------------------------------------------------------- 点検を始める

def _template(key: str) -> dict:
    from . import research_auto as auto
    t = next((t for t in auto.list_templates() if t.get("builtin") == key), None)
    if not t:
        auto.restore_builtins()
        t = next((t for t in auto.list_templates() if t.get("builtin") == key), None)
    if not t:
        raise ValueError("標準のひな形が見つかりません")
    return t


def options() -> dict:
    """点検の画面: 選べるフォルダ（文書のあるもの）と標準のひな形（空欄つき）。"""
    tpls = []
    for key in BUILTINS:
        t = _template(key)
        tpls.append({"key": key, "name": t["name"], "form": t["form"], "blanks": t["blanks"]})
    return {"folders": [f for f in folders.tree() if f["count"]], "templates": tpls,
            "thresholds": {"slow": SLOW, "nums_min": NUMS_MIN, "broken_max": BROKEN_MAX}}


def _row(row) -> dict:
    d = dict(row)
    for k, empty in (("templates", []), ("research_ids", []), ("llm", {}), ("result", {}), ("applied", [])):
        try:
            d[k] = json.loads(d.get(k) or json.dumps(empty))
        except ValueError:
            d[k] = empty
    return d


def _running() -> dict | None:
    for row in db.query("SELECT * FROM research_selftests WHERE status='running' ORDER BY created_at DESC"):
        st = refresh(_row(row))
        if st["status"] == "running":
            return st
    return None


def start(body: dict) -> dict:
    """POST /api/research/selftest: {folder, templates: ["customer"|"compare"|"timeline", …], values: {key: {空欄: 言葉}},
    reread: 前に読んだ段落も読み直す}。ひな形ごとに浅い調査を作り、順番待ちに入れる（計画の確認は飛ばす）。
    2 回目からは前に読んだ段落を使い回すので抜き出しがほぼ 0 回になる（v0.26.0）。設定を変えて比べたいときは reread。"""
    folder = str(body.get("folder") or "")
    have = {f["path"]: f for f in folders.tree()}
    if folder not in have or not have[folder]["count"]:
        raise ValueError("文書のあるフォルダを選んでください")
    keys = body.get("templates")
    keys = [keys] if isinstance(keys, str) else keys if isinstance(keys, list) else []
    keys = [k for k in BUILTINS if k in {str(x) for x in keys}]
    if not keys:
        raise ValueError("ひな形を選んでください")
    if _running():
        raise ValueError("点検の途中です。終わってからお試しください")
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    reread = bool(body.get("reread"))
    cfg = load_config()
    llm = LLM(cfg)
    sid = db.new_id("st")
    made: list[str] = []
    from . import research_auto as auto
    try:
        for key in keys:
            t = _template(key)
            r = auto.use_template(t["id"], {"values": values.get(key) if isinstance(values.get(key), dict) else {},
                                            "scope": {"folders": [folder] if folder else []}, "depth": "shallow",
                                            "reread": reread})
            made.append(r["id"])
            R.update(r["id"], title=f"点検: {r['title']}"[:40], origin=dict(r["origin"], selftest=sid))
        for rid in made:
            R.start(rid)
    except (ValueError, LookupError):
        for rid in made:
            try:
                R.stop(rid)
            except (ValueError, LookupError):
                pass
            try:
                R.delete(rid)
            except (ValueError, LookupError):
                pass
        raise
    r0 = R.get(made[0]) or {}
    allowed, doc_sens = R.scope_docs(r0.get("scope") or {}, r0.get("mode") or "auto")
    prof = R.choose_profile(llm, r0.get("mode") or "auto", R.data_sensitivity(allowed, doc_sens)) or ""
    p = cfg["profiles"].get(prof) or {}
    info = {"profile": prof, "label": {"local": "ローカル", "cloud": "クラウド"}.get(prof, prof),
            "provider": p.get("provider") or "", "model": p.get("model") or "",
            "fact_nums": bool(cfg["research"].get("fact_nums", True)), "batch": R.batch_size(cfg), "reread": reread,
            "think": R.think_setting(cfg, prof) if prof else "",
            "think_method": think_method(p) if p else ""}
    db.write("INSERT INTO research_selftests(id,folder,templates,research_ids,llm,created_at) VALUES(?,?,?,?,?,?)",
             (sid, folder, json.dumps(keys), json.dumps(made), json.dumps(info, ensure_ascii=False), db.now()))
    for rid in made:
        R.log(rid, "点検", f"実際の LLM の点検として流します（{info['label']} LLM {info['model']}・浅い）")
    return get(sid)


# ---------------------------------------------------------------- 点検の結果

def _sentences(r: dict, facts: list[dict]) -> tuple[int, int]:
    """報告書の文のうち、LLM が事実の番号を付けた文と、付けずに出典から推定した文の数。"""
    llm = ref = 0
    for a in trace.annotate(r, facts).values():
        for s in a["sents"]:
            llm += s["how"] == "llm"
            ref += s["how"] == "ref"
    return llm, ref


def _no_source(r: dict) -> int:
    return sum((x.get("text") or "").count(R.NO_SOURCE) for x in (r.get("body") or {}).get("sections") or []
               if x["kind"] in trace.TEXT_KINDS)


def _estimates(median: float, cfg: dict) -> list[dict]:
    """深さごとの所要時間の見込み（観点の数は深さの既定・Web なし）。上限に当たる深さは上限の回数で見る。"""
    out = []
    for d, spec in R.DEPTHS.items():
        n = min(R.calls_needed(d, spec["aspects"]), R.budget_for(cfg, d))
        out.append({"depth": d, "label": spec["label"], "calls": n, "minutes": max(1, round(median * n / 60))})
    return out


def compute(st: dict) -> dict:
    """点検の数字とおすすめ。おすすめは {key, title, why, effect, applied}。"""
    cfg = load_config()
    rows, themes = [], []
    facts_n = dropped = near_used = near_shown = num_llm = num_ref = no_src = reused = 0
    for rid in st["research_ids"]:
        r = R.get(rid)
        if not r:
            continue
        r = R.ensure_body(r)
        cs = _calls([rid])
        rows += cs
        fs = R.facts_of(rid, verified=None, excluded=None)
        dr = [f for f in fs if not f["verified"] and not f.get("checked_at")]
        nu = sum(1 for f in fs if ((f.get("data") or {}).get("near") or {}).get("used"))
        ns = sum(1 for f in dr if (f.get("data") or {}).get("near"))
        a, b = _sentences(r, fs) if r.get("report") else (0, 0)
        ns_ = _no_source(r)
        facts_n += len(fs)
        dropped += len(dr)
        near_used += nu
        near_shown += ns
        num_llm += a
        num_ref += b
        no_src += ns_
        reused += int((r.get("stats") or {}).get("reused") or 0)      # 読み直さずに使った段落（v0.26.0）
        sm = summarize(cs)
        themes.append({"id": rid, "title": r["title"], "form": r["form"], "status": r["status"],
                       "status_label": r["status_label"], "calls": sm["n"], "seconds": sm["seconds"],
                       "facts": len(fs), "dropped": len(dr), "no_source": ns_, "error": r.get("error") or ""})
    sm = summarize(rows)
    done = [c for c in rows if c["shape"] != "error"]
    miss = dropped + near_used                    # 引用が本文にそのまま無かった事実（近い引用で使った分を含む）
    res = {"themes": themes, "calls": sm,
           "estimates": _estimates(sm["median"], cfg) if done else [],
           "broken_ratio": round(sm["broken_shaped"] / sm["shaped"], 3) if sm["shaped"] else 0.0,
           "facts": facts_n, "dropped": dropped, "near_used": near_used, "near_shown": near_shown,
           "dropped_ratio": round(dropped / facts_n, 3) if facts_n else 0.0,
           "near_ratio": round((near_used + near_shown) / miss, 3) if miss else 0.0,
           "sentences": num_llm + num_ref, "nums": num_llm,
           "nums_ratio": round(num_llm / (num_llm + num_ref), 3) if num_llm + num_ref else None,
           "no_source": no_src, "reused": reused, "reread": bool((st.get("llm") or {}).get("reread"))}
    res["recommend"] = _recommend(st, res, cfg)
    return res


def _recommend(st: dict, res: dict, cfg: dict) -> list[dict]:
    out = []
    sm = res["calls"]
    asked_nums = bool((st.get("llm") or {}).get("fact_nums", True))
    if asked_nums and res["nums_ratio"] is not None and res["sentences"] >= 4 and res["nums_ratio"] < NUMS_MIN:
        out.append({"key": "fact_nums", "title": "事実の番号を頼まない",
                    "why": f"文の末尾に事実の番号を付けた文が {round(res['nums_ratio'] * 100)}% でした（5 割未満）",
                    "effect": "節を書くときに番号を頼まず、文の出典の番号と字の重なりから根拠の事実を推定します。"
                              "プロンプトが短くなり、番号の付け損ないで文が崩れることもなくなります"})
    if sm["median"] > SLOW:
        est = {e["depth"]: e for e in res["estimates"]}
        std, sh = est.get("standard"), est.get("shallow")
        out.append({"key": "depth_shallow", "title": "既定の深さを「浅い」に",
                    "why": f"LLM 1 回が中央値 {sm['median']:.0f} 秒でした（60 秒超）",
                    "effect": (f"標準では約 {std['minutes']} 分、浅いでは約 {sh['minutes']} 分の見込みです。"
                               if std and sh else "") + "依頼の画面で深さを選べば、標準・深いも使えます"})
        out.append({"key": "auto_night", "title": "自動の更新は夜に",
                    "why": f"LLM 1 回が中央値 {sm['median']:.0f} 秒で、昼に更新すると相談の回答が待たされます",
                    "effect": f"自動の更新を付けるときの時刻を {NIGHT} にし、いまの予定のうち昼（6:00〜20:59）のものも "
                              f"{NIGHT} に移します"})
    info = st.get("llm") or {}
    method = info.get("think_method") or ""
    thinking = sm.get("think_calls", 0) and (sm.get("think_median", 0) >= THINK_MIN
                                             or sm.get("think_ratio", 0) >= THINK_RATIO)
    if thinking and info.get("think") != "off" and method != "none":
        grown = f"・思考で上限に達して上限を広げた呼び出しが {sm['grown']} 回" if sm.get("grown") else ""
        why = (f"計画・事実の抜き出しで、思考が中央値 {sm['think_median']:,} 字（答えとの合計の "
               f"{round(sm['think_ratio'] * 100)}%）でした{grown}")
        if method == "cannot":
            out.append({"key": "think_off", "title": "調査では思考を止める（このモデルでは止められません）", "why": why,
                        "effect": THINK_METHODS["cannot"] + "。速くするには、思考を止められるモデル（Qwen3 など）か"
                                  "思考の短いモデルに替えてください", "can_apply": False})
        else:
            out.append({"key": "think_off", "title": "調査では思考を止める", "why": why,
                        "effect": "計画・事実の抜き出しの呼び出しだけ、思考を止める指定を付けます（"
                                  + THINK_METHODS.get(method, "") + "）。節・要旨の執筆では止めません。"
                                  "点検をもう一度流すと、時間・事実の数・落ちた引用の割合を前と比べられます"})
    used_batch = int((st.get("llm") or {}).get("batch") or R.BATCH)
    if res["broken_ratio"] > BROKEN_MAX and used_batch > SMALL_BATCH:
        caps = _caps_for(SMALL_BATCH, cfg)
        out.append({"key": "batch", "title": "1 回に渡す段落を減らす",
                    "why": f"形が崩れた呼び出しが {round(res['broken_ratio'] * 100)}% でした（2 割超。JSON が読めない・"
                           "途中で切れた・やり直した）",
                    "effect": f"事実の抜き出し 1 回で渡す段落を {used_batch} → {SMALL_BATCH} にします"
                              + ("。回数が増えるので、上限も " + "・".join(
                                  f"{R.DEPTHS[d]['label']} {cfg['research'][f'calls_{d}']} → {n} 回"
                                  for d, n in caps.items() if n != cfg["research"][f"calls_{d}"]) + " に増やします"
                                 if any(n != cfg["research"][f"calls_{d}"] for d, n in caps.items()) else "")})
    return flags(out, st, cfg)


def flags(recs: list[dict], st: dict, cfg: dict) -> list[dict]:
    """おすすめに、押したか（applied）・設定がもうそうなっているか（done）を付ける。"""
    applied = set(st.get("applied") or [])
    done = {"fact_nums": not cfg["research"].get("fact_nums", True),
            "depth_shallow": cfg["research"].get("depth") == "shallow",
            "auto_night": cfg["research"].get("auto_time") == NIGHT and not _day_schedules(),
            "batch": R.batch_size(cfg) <= SMALL_BATCH,
            "think_off": R.think_setting(cfg, (st.get("llm") or {}).get("profile") or "") == "off"}
    return [{"can_apply": True, **x, "applied": x["key"] in applied, "done": done.get(x["key"], False)} for x in recs]


def _caps_for(batch: int, cfg: dict) -> dict[str, int]:
    """段落の数を batch にしたときの、深さごとの回数の上限（既定の観点の数で上限に当たらない回数。いまより減らさない）。"""
    out = {}
    for d, spec in R.DEPTHS.items():
        need = 1 + spec["aspects"] * (-(-spec["chunks"] // batch) + spec["followups"]) + R.writing_calls("overview",
                                                                                                     spec["aspects"])
        out[d] = max(int(cfg["research"][f"calls_{d}"]), need)
    return out


def _day_schedules() -> list[dict]:
    out = []
    for row in db.query("SELECT research_id, every, weekday, day, time FROM research_schedules"):
        try:
            h = int(str(row["time"]).split(":")[0])
        except ValueError:
            continue
        if DAY_FROM <= h < DAY_TO:
            out.append(dict(row))
    return out


def refresh(st: dict) -> dict:
    """走っている点検: 調査がすべて終わっていれば結果をまとめて保存する。"""
    if st["status"] != "running":
        return st
    rs = [R.get(rid) for rid in st["research_ids"]]
    if any(r and r["status"] in R.ACTIVE + ("plan",) for r in rs):
        return st
    res = compute(st)
    st.update(status="done", result=res, finished_at=db.now())
    db.write("UPDATE research_selftests SET status='done', result=?, finished_at=? WHERE id=?",
             (json.dumps(res, ensure_ascii=False), st["finished_at"], st["id"]))
    return st


def _view(st: dict) -> dict:
    st = refresh(st)
    out = {k: st[k] for k in ("id", "folder", "templates", "research_ids", "llm", "status", "created_at",
                              "finished_at", "applied")}
    if st["status"] == "done":
        res = dict(st["result"])
        res["recommend"] = flags(res.get("recommend") or [], st, load_config())   # 設定が変わっていれば「変えてあります」
        out["result"] = res
    else:
        rs = [R.get(rid) for rid in st["research_ids"]]
        out["progress"] = [{"id": r["id"], "title": r["title"], "status": r["status"], "status_label": r["status_label"],
                            "progress": R.progress_of(r), "calls": r["calls"], "budget": r["budget"]}
                           for r in rs if r]
    return out


def get(sid: str) -> dict:
    row = db.one("SELECT * FROM research_selftests WHERE id=?", (sid,))
    if not row:
        raise LookupError("点検が見つかりません")
    return _view(_row(row))


def list_all() -> dict:
    """GET /api/research/selftest: これまでの点検（新しい順）と、点検の画面の選択肢。"""
    rows = db.query("SELECT * FROM research_selftests ORDER BY created_at DESC LIMIT ?", (KEEP,))
    return {"selftests": [_view(_row(r)) for r in rows], **options()}


def measured_seconds() -> dict[str, float]:
    """最後に終わった点検の、LLM 1 回の時間の中央値（深さの見込みに使う）。{profile: 秒}"""
    out: dict[str, float] = {}
    for row in db.query("SELECT llm, result FROM research_selftests WHERE status='done' ORDER BY finished_at DESC"):
        try:
            llm, res = json.loads(row["llm"] or "{}"), json.loads(row["result"] or "{}")
        except ValueError:
            continue
        prof, med = llm.get("profile"), float(((res.get("calls") or {}).get("median")) or 0)
        if prof and med > 0 and prof not in out:
            out[prof] = med
    return out


# ---------------------------------------------------------------- おすすめを使う

def apply(sid: str, key: str) -> dict:
    """POST /api/research/selftest/{id}/apply {key}: おすすめの設定に変える（押したときだけ）。"""
    st = get(sid)
    if st["status"] != "done":
        raise ValueError("点検が終わってから使えます")
    rec = next((x for x in st["result"]["recommend"] if x["key"] == key), None)
    if not rec:
        raise ValueError("このおすすめはありません")
    cfg = load_config()
    note = ""
    if key == "fact_nums":
        save_config({"research": {"fact_nums": False}})
        note = "節を書くとき、事実の番号を頼まないようにしました"
    elif key == "depth_shallow":
        save_config({"research": {"depth": "shallow"}})
        note = "既定の深さを「浅い」にしました"
    elif key == "auto_night":
        save_config({"research": {"auto_time": NIGHT}})
        moved = _move_to_night()
        note = f"自動の更新の時刻を {NIGHT} にしました" + (f"（いまの予定 {moved} 件も移しました）" if moved else "")
    elif key == "think_off":
        prof = (st.get("llm") or {}).get("profile") or ""
        if not rec.get("can_apply", True) or prof not in cfg["profiles"]:
            raise ValueError("このモデルは思考を止められません")
        save_config({"profiles": {prof: {"research_think": "off"}}})
        note = (f"{'ローカル' if prof == 'local' else 'クラウド'} LLM の「調査での思考」を「止める」にしました"
                "（計画・事実の抜き出しだけ。執筆では止めません）")
    elif key == "batch":
        caps = _caps_for(SMALL_BATCH, cfg)
        save_config({"research": {"batch": SMALL_BATCH, **{f"calls_{d}": n for d, n in caps.items()}}})
        note = f"事実の抜き出し 1 回で渡す段落を {SMALL_BATCH} にし、回数の上限を増やしました"
    applied = list(dict.fromkeys(list(st["applied"]) + [key]))
    db.write("UPDATE research_selftests SET applied=? WHERE id=?", (json.dumps(applied), sid))
    out = get(sid)
    out["note"] = note
    return out


def _move_to_night() -> int:
    from . import research_auto as auto
    n = 0
    now = time.time()
    for s in _day_schedules():
        s = dict(s, time=NIGHT)
        db.write("UPDATE research_schedules SET time=?, next_at=?, updated_at=? WHERE research_id=?",
                 (NIGHT, auto.next_run(s, now), db.now(), s["research_id"]))
        R.log(s["research_id"], "自動の更新", f"点検のおすすめで、時刻を {NIGHT} に移しました（{auto.label_of(s)}）")
        n += 1
    return n
