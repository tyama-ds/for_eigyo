/-
  分析結果を読みやすい文章にする。
-/
import Lean.Data.Json
import PatentLean.Query
import PatentLean.ClaimText
import PatentLean.Spec
import PatentLean.Data

namespace PatentLean.Render
open Lean PatentLean PatentLean.Logic PatentLean.Logic.Expr PatentLean.Claims PatentLean.Data

def note : String :=
  "判定の論理（同値・包含・充足の引き継ぎ）は Lean で証明した手続きによります。" ++
  "語の一致や文の区切りは字面にもとづく目安で、法的な判断や検索サービスでの実際のヒットを保証するものではありません。"

private def joinNums (ns : List Nat) : String := "、".intercalate (ns.map toString)

/-! ### 検索式 -/

def hypLines (hyps : List (Atom × Atom)) : String :=
  if hyps.isEmpty then "" else
    "前提（条件どうしの関係）\n" ++
      String.join (hyps.map fun (a, b) => s!"  {a.show} に当たる特許は {b.show} にも当たる\n")

def inspectReport (r : Query.Report) : String := Id.run do
  let mut out := s!"式\n  {Query.render r.expr}\n\n"
  out := out ++ s!"条件の数  {r.atoms.length}\n"
  out := out ++ hypLines r.hyps ++ "\n点検\n"
  if r.neverHits then
    out := out ++ "  ✗ この式はどの特許にも当たりません（条件が矛盾しています）。\n"
    let clash := r.hyps.filter fun (a, b) =>
      -- 必須の語が、除外語を含んでいる
      match checkImplies (.const true) r.expr (.atom a), checkImplies (.const true) r.expr (.not (.atom b)) with
      | .valid, .valid => true
      | _, _ => false
    for (a, b) in clash do
      out := out ++ s!"    {a.show} を求めながら {b.show} を除いています。{a.show} を含む文は必ず {b.show} も含みます。\n"
  else if r.alwaysHits then
    out := out ++ "  ✗ この式はどの特許にも当たります（絞り込みになっていません）。\n"
  else
    out := out ++ "  ✓ 矛盾はありません。\n"
    if r.redundant.isEmpty then
      out := out ++ "  ✓ 外しても結果が変わらない条件はありません。\n"
    else
      out := out ++ "  △ 次の条件は、外しても検索結果が変わりません（それぞれ単独で外した場合）。\n"
      for c in r.redundant do
        out := out ++ s!"    {Query.render c}\n"
  return out

structure Score where
  total : Nat
  hit : Nat
  keepTotal : Nat
  keepHit : Nat
  excludeTotal : Nat
  excludeHit : Nat
  missedKeep : List String
  hitExclude : List String

def score (ps : List Patent) (e : Expr) : Score :=
  let hit := fun (p : Patent) => e.eval (sat p)
  let keep := ps.filter (·.label == "keep")
  let excl := ps.filter (·.label == "exclude")
  { total := ps.length, hit := (ps.filter hit).length
    keepTotal := keep.length, keepHit := (keep.filter hit).length
    excludeTotal := excl.length, excludeHit := (excl.filter hit).length
    missedKeep := ((keep.filter (!hit ·)).map (·.id)).take 10
    hitExclude := ((excl.filter hit).map (·.id)).take 10 }

def scoreLines (s : Score) : String := Id.run do
  let mut out := s!"  一致 {s.hit} / {s.total} 件\n"
  if s.keepTotal + s.excludeTotal > 0 then
    out := out ++ s!"  必要の捕捉 {s.keepHit} / {s.keepTotal}（{Text.percent s.keepHit s.keepTotal}）"
    out := out ++ s!"　不要の混入 {s.excludeHit} / {s.excludeTotal}（{Text.percent s.excludeHit s.excludeTotal}）\n"
    if !s.missedKeep.isEmpty then
      out := out ++ s!"  取りこぼした必要特許の例：{"、".intercalate s.missedKeep}\n"
    if !s.hitExclude.isEmpty then
      out := out ++ s!"  混入した不要特許の例：{"、".intercalate s.hitExclude}\n"
  return out

def relationLines (nameA nameB : String) (atoms : List Atom) (rel : Query.Relation) : String :=
  match rel with
  | .equivalent =>
    s!"結論　{nameA} と {nameB} は同値です。どんな特許の集まりでも、当たる特許は一致します。\n" ++
    "根拠　定理 equiv_sound\n"
  | .narrower w =>
    s!"結論　{nameA} は {nameB} より狭い式です。{nameA} に当たる特許は必ず {nameB} にも当たります。\n" ++
    "根拠　定理 implies_sound / hits_subset\n" ++
    s!"{nameB} だけに当たる例　{Query.describeWitness atoms w}\n"
  | .broader w =>
    s!"結論　{nameA} は {nameB} より広い式です。{nameB} に当たる特許は必ず {nameA} にも当たります。\n" ++
    "根拠　定理 implies_sound / hits_subset\n" ++
    s!"{nameA} だけに当たる例　{Query.describeWitness atoms w}\n"
  | .incomparable w₁ w₂ =>
    s!"結論　{nameA} と {nameB} に包含関係はありません（どちらか一方だけに当たる特許があり得ます）。\n" ++
    "根拠　定理 decide_counter_sound（下の例で実際に食い違います）\n" ++
    s!"{nameA} だけに当たる例　{Query.describeWitness atoms w₁}\n" ++
    s!"{nameB} だけに当たる例　{Query.describeWitness atoms w₂}\n"
  | .unknown => "結論　判定を打ち切りました。\n"

def compareReport (a b : Expr) (ps : Option (List Patent)) : String := Id.run do
  let hyps := Query.hypFor [a, b]
  let atoms := Query.dedupAtoms (atoms a ++ atoms b)
  let rel := Query.compare (Query.hypExpr hyps) a b
  let mut out := s!"式 A\n  {Query.render a}\n式 B\n  {Query.render b}\n\n"
  out := out ++ hypLines hyps
  out := out ++ "\n" ++ relationLines "A" "B" atoms rel
  match ps with
  | none => pure ()
  | some ps =>
    let ha := (hits ps a).map (·.id)
    let hb := (hits ps b).map (·.id)
    let onlyA := ha.filter (!hb.contains ·)
    let onlyB := hb.filter (!ha.contains ·)
    out := out ++ s!"\n取り込んだ {ps.length} 件での一致\n"
    out := out ++ s!"  A {ha.length} 件　B {hb.length} 件　A だけ {onlyA.length} 件　B だけ {onlyB.length} 件\n"
    if !onlyA.isEmpty then out := out ++ s!"  A だけに当たる特許：{"、".intercalate (onlyA.take 10)}\n"
    if !onlyB.isEmpty then out := out ++ s!"  B だけに当たる特許：{"、".intercalate (onlyB.take 10)}\n"
  return out

def atlasReport (proj : Project) : String := Id.run do
  let ps := proj.patents
  let keep := (ps.filter (·.label == "keep")).length
  let excl := (ps.filter (·.label == "exclude")).length
  let mut out := s!"Patent Atlas プロジェクト\n  特許 {ps.length} 件（必要 {keep} / 不要 {excl} / 未判定 {ps.length - keep - excl}）　保存式 {proj.queries.length} 本\n"
  if proj.queries.isEmpty then
    return out ++ "\n保存された検索式がありません。Patent Atlas で式を作ってから書き出してください。\n"
  let mut prev : Option (String × Expr) := none
  for q in proj.queries do
    let name := s!"v{q.version}"
    out := out ++ s!"\n━━ 保存式 {name}（{q.kind}）━━\n"
    match q.expr with
    | .error e => out := out ++ s!"  読み取れません：{e}\n"
    | .ok e =>
      out := out ++ inspectReport (Query.inspect e)
      out := out ++ "\n取り込み済みの特許での採点\n" ++ scoreLines (score ps e)
      match prev with
      | none => pure ()
      | some (pname, pe) =>
        let hyps := Query.hypFor [pe, e]
        let atoms := Query.dedupAtoms (atoms pe ++ atoms e)
        out := out ++ s!"\n前の式 {pname} との関係\n"
        out := out ++ relationLines name pname atoms (Query.compare (Query.hypExpr hyps) e pe)
      prev := some (name, e)
  out := out ++ "\n採点は取り込み済みの特許に対する再計算で、検索母集団全体の再現率・適合率ではありません。\n"
  return out

/-! ### 請求項 -/

/-- 木に描くときの親。複数の請求項を引用する従属項は、いちばん若い番号の下に描く。 -/
private def primaryParent (c : Claim) : Option Nat :=
  (c.parents.filter (· < c.num)).foldl
    (fun (m : Option Nat) p => match m with
      | some x => some (min x p)
      | none => some p) none

private def children (cs : List Claim) (n : Nat) : List Claim :=
  cs.filter fun c => primaryParent c == some n

partial def tree (cs : List Claim) (c : Claim) (indent : String) (last : Bool) (root : Bool) : String :=
  let head := if root then "  " else indent ++ (if last then "└ " else "├ ")
  let kids := children cs c.num
  let next := if root then "  " else indent ++ (if last then "  " else "│ ")
  let others := c.parents.filter fun p => some p != primaryParent c
  let also := if others.isEmpty then "" else s!"（請求項{joinNums others} も引用。択一）"
  let lines := (List.range kids.length).map fun i => tree cs kids[i]! next (i + 1 == kids.length) false
  s!"{head}請求項{c.num}{also}\n" ++ String.join lines

def claimsReport (cs : List Claim) : String := Id.run do
  if cs.isEmpty then return "請求項が見つかりません。【請求項1】… の形か、行頭に「請求項1」と書いた文章を渡してください。\n"
  let roots := cs.filter fun c => (primaryParent c).isNone
  let indep := cs.filter (·.parents.isEmpty)
  let mut out := s!"請求項 {cs.length} 項（独立項 {indep.length}・従属項 {cs.length - indep.length}）\n\n引用関係\n"
  for c in roots do
    out := out ++ tree cs c "" true true
  out := out ++ "\n構成要件\n"
  for c in cs do
    let total := (shortest cs c.num).length
    let dep := if c.parents.isEmpty then "独立項"
      else if c.parents.length == 1 then s!"請求項{joinNums c.parents} を引用"
      else s!"請求項{joinNums c.parents} のいずれかを引用"
    let incl := if c.parents.isEmpty then "" else s!"・引用先を含めて最少 {total}"
    out := out ++ s!"請求項{c.num}（{dep}、構成要件 {c.elements.length}{incl}）\n"
    for i in [0:c.elements.length] do
      out := out ++ s!"  {c.num}-{i + 1}  {c.elements[i]!}\n"
  let issues := ClaimText.referenceIssues cs ++ ClaimText.antecedentIssues cs
  out := out ++ "\n形式の点検\n"
  if issues.isEmpty then out := out ++ "  ✓ 引用関係と「前記」の先行詞に指摘はありません。\n"
  for i in issues do
    out := out ++ s!"  △ 請求項{i.claim}：{i.message}\n"
  return out

def claimsJson (cs : List Claim) : Json :=
  Json.mkObj [("claims", Json.arr (cs.map fun c =>
    Json.mkObj [("num", c.num), ("parents", Json.arr (c.parents.map (fun (n : Nat) => (n : Json))).toArray),
                ("elements", Json.arr (c.elements.map (fun (s : String) => (s : Json))).toArray),
                ("text", c.text)]).toArray)]

def claimsOfJson (text : String) : Except String (List Claim) := do
  let j ← (Json.parse text).mapError fun e => s!"JSON を読めません：{e}"
  let arr := jarr j "claims"
  if arr.isEmpty then throw "claims がありません。"
  return arr.toList.map fun c =>
    let nat := fun (x : Json) => match x with | .num n => n.mantissa.toNat | _ => 0
    { num := match c.getObjVal? "num" with | .ok x => nat x | _ => 0
      parents := (jarr c "parents").toList.map nat
      elements := jstrs c "elements"
      text := jstr c "text" }

/-! ### 人の判断による上書き -/

private def baseName (path : String) : String :=
  ((path.split fun c => c == '/' || c == '\\').toList.map (·.toString)).getLast?.getD path

/-- 上書きの `target` が、この対象を指しているか（空・* はすべての対象。ファイル名だけでも一致）。 -/
def overrideApplies (target : String) (o : ClaimText.Override) : Bool :=
  o.target.isEmpty || o.target == "*" || o.target == target || baseName o.target == baseName target

private def judgmentOf (j : Json) : Except String (Option Bool) :=
  match j with
  | .null => pure none
  | .bool b => pure (some b)
  | .str s =>
    let t := Text.trim (Text.normalize s)
    if ["あり", "有", "有り", "yes", "y", "true", "○", "〇", "充足", "開示あり"].contains t then pure (some true)
    else if ["なし", "無", "無し", "no", "n", "false", "×", "非充足", "開示なし"].contains t then pure (some false)
    else if ["", "auto", "自動", "未判断"].contains t then pure none
    else throw s!"判断「{s}」を読めません。「あり」か「なし」で書いてください。"
  | _ => throw "判断は「あり」か「なし」（または true / false）で書いてください。"

private def overrideOfJson (target : String) (j : Json) : Except String (Option ClaimText.Override) := do
  let id := jstr j "id"
  let judgment := match j.getObjVal? "judgment" with | .ok v => v | .error _ => Json.null
  match ← judgmentOf judgment with
  | none => return none
  | some v =>
    match ((Text.normalize id).splitOn "-").map (fun s => (Text.trim s).toNat?) with
    | [some c, some i] =>
      return some { target := target, claim := c, index := i, value := v, note := jstr j "note", text := jstr j "text" }
    | _ => throw s!"構成要件の番号「{id}」を読めません。「1-4」（請求項1 の 4 番目）のように書いてください。"

/-- 上書きのファイルを読む。次のどちらの形でもよい。
    ・`{"overrides": [{"target": "対象.txt", "id": "1-4", "judgment": "あり", "note": "…"}]}`
    ・`claims check --json` が書き出したチャート（`judgment` を書き換えたもの） -/
def overridesOfJson (text : String) : Except String (List ClaimText.Override) := do
  let j ← (Json.parse text).mapError fun e => s!"JSON を読めません：{e}"
  let flat ← (jarr j "overrides").toList.filterMapM fun o => overrideOfJson (jstr o "target") o
  let nested ← (jarr j "targets").toList.mapM fun t =>
    (jarr t "claims").toList.mapM fun c =>
      (jarr c "elements").toList.filterMapM fun e => overrideOfJson (jstr t "target") e
  if (j.getObjVal? "overrides").toOption.isNone && (j.getObjVal? "targets").toOption.isNone then
    throw "overrides も targets もありません。"
  return flat ++ nested.flatten.flatten

private def q (s : String) : String := (Json.str s).compress

/-- 編集できるチャート（JSON）。`judgment` を「あり」「なし」に書き換えて `--overrides` に渡す。 -/
def chartJson (threshold : Nat) (charts : List (String × List ClaimText.ClaimResult)) : String := Id.run do
  let mut out := "{\n"
  out := out ++ s!"  \"threshold\": {threshold},\n"
  out := out ++ "  \"how_to\": \"judgment を あり / なし に書き換え、note に根拠を書いて、claims check の --overrides に渡します。null は自動判定のまま。\",\n"
  out := out ++ "  \"targets\": [\n"
  let ts := charts.map fun (name, rs) =>
    let cs := rs.map fun r =>
      let es := r.elements.map fun e =>
        let jv := match e.override with
          | some true => "\"あり\""
          | some false => "\"なし\""
          | none => "null"
        let miss := ", ".intercalate (e.missing.map q)
        s!"        \{\"id\": {q e.id}, \"judgment\": {jv}, \"note\": {q e.note}, \"auto\": {e.auto}, \"missing\": [{miss}],\n         \"text\": {q e.element}}"
      s!"      \{\"num\": {r.claim.num}, \"satisfied\": {r.satisfied}, \"elements\": [\n" ++ ",\n".intercalate es ++ "\n      ]}"
    s!"    \{\"target\": {q name}, \"claims\": [\n" ++ ",\n".intercalate cs ++ "\n    ]}"
  out := out ++ ",\n".intercalate ts ++ "\n  ]\n}\n"
  return out

def chartReport (targetName : String) (rs : List ClaimText.ClaimResult) : String := Id.run do
  let word := fun (b : Bool) => if b then "あり" else "なし"
  let mut out := s!"━━ 対象：{targetName} ━━\n"
  for r in rs do
    let c := r.claim
    let own := (r.elements.filter (·.ok)).length
    let mark := if r.satisfied then "● 充足" else "○ 非充足"
    let changed := if r.satisfied != r.autoSatisfied then
      s!"　※人の判断により {if r.autoSatisfied then "充足 → 非充足" else "非充足 → 充足"}" else ""
    out := out ++ s!"請求項{c.num}　{mark}（自分の構成要件 {own} / {r.elements.length}）{changed}\n"
    if !c.parents.isEmpty then
      if r.parentsOk.isEmpty then
        let which := if c.parents.length == 1 then s!"請求項{joinNums c.parents} を" else s!"請求項{joinNums c.parents} のどれも"
        out := out ++ s!"  引用する{which}充足しないため、この請求項も充足しません（定理 not_judge_child）。\n"
      else
        out := out ++ s!"  引用する請求項のうち充足：請求項{joinNums r.parentsOk}\n"
    for e in r.elements do
      let m := if e.ok then "✓" else "✗"
      let miss := if e.missing.isEmpty then "" else s!"見つからない語：{"、".intercalate e.missing}"
      match e.override with
      | none =>
        out := out ++ s!"  {m} {e.id}  {e.element}{if miss.isEmpty then "" else "　" ++ miss}\n"
      | some v =>
        let autoPart := if v == e.auto then "自動判定と同じ"
          else s!"自動判定は「{word e.auto}」{if miss.isEmpty then "" else "。" ++ miss}"
        out := out ++ s!"  {m} {e.id}  {e.element}\n"
        out := out ++ s!"        人の判断：{word v}（{autoPart}）{if e.note.isEmpty then "" else "　メモ：" ++ e.note}\n"
        if e.stale then
          out := out ++ "        △ 上書きを書いたときから構成要件の文が変わっています。判断を見直してください。\n"
  let sat := rs.filter (·.satisfied)
  let overridden := rs.flatMap fun r => r.elements.filter (·.override.isSome)
  let flipped := rs.filter fun r => r.satisfied != r.autoSatisfied
  out := out ++ "\nまとめ\n"
  if sat.isEmpty then
    out := out ++ "  充足する請求項はありません（どの請求項にも、「なし」の構成要件があります）。\n"
  else
    out := out ++ s!"  全構成要件が「あり」の請求項：{joinNums (sat.map (·.claim.num))}\n"
  if !overridden.isEmpty then
    out := out ++ s!"  人の判断で上書きした構成要件：{overridden.length} 件（{"、".intercalate (overridden.map (·.id))}）\n"
    if flipped.isEmpty then
      out := out ++ "  上書きで結論が変わった請求項はありません。\n"
    else
      out := out ++ s!"  上書きで結論が変わった請求項：{"、".intercalate (flipped.map fun r =>
        s!"{r.claim.num}（{if r.satisfied then "非充足→充足" else "充足→非充足"}）")}\n"
  if !sat.isEmpty then
    out := out ++ "  新規性の検討ではこの文献が各構成要件を実際に開示しているか、侵害の検討では対象が各構成要件を実際に備えるかを、原文で確かめてください。\n"
  return out

def screenReport (cs : List Claim) (claimNum : Nat) (ps : List Patent) (top threshold : Nat) : String := Id.run do
  let all := shortest cs claimNum
  if all.isEmpty then return s!"請求項{claimNum} が見つかりません。\n"
  let allTerms := Text.dedup (all.flatMap Text.terms)
  let rows := ps.map fun p =>
    let t := Text.normChars (p.title ++ " " ++ p.abstract)
    let res := all.map (ClaimText.judgeElement t threshold)
    let found := allTerms.filter fun w => Text.containsChars t w.toList.toArray
    (p, (res.filter (·.ok)).length, found.length, allTerms.filter (!found.contains ·))
  let sorted := rows.toArray.qsort fun (_, a1, a2, _) (_, b1, b2, _) => a1 > b1 || (a1 == b1 && a2 > b2)
  let full := sorted.filter fun (_, m, _, _) => m == all.length
  let mut out := s!"請求項{claimNum} の先行文献スクリーニング（{ps.length} 件のタイトル＋要約と照合）\n"
  out := out ++ s!"  構成要件 {all.length}（引用先を含む）・照合する語 {allTerms.length}\n\n"
  out := out ++ s!"全構成要件が見つかった文献：{full.size} 件\n\n"
  out := out ++ "順位  構成要件  語      公報番号 / 名称\n"
  let mut i := 0
  for (p, m, f, missing) in sorted.toList.take top do
    i := i + 1
    out := out ++ s!"{Text.padRight (toString i) 4}  {Text.padRight s!"{m}/{all.length}" 8}  {Text.padRight s!"{f}/{allTerms.length}" 6}  {p.id}　{p.title}\n"
    if !missing.isEmpty then
      out := out ++ s!"                          見つからない語：{"、".intercalate (missing.take 8)}{if missing.length > 8 then " ほか" else ""}\n"
  out := out ++ "\n要約に書かれていない構成要件は「見つからない」と出ます。上位の文献は全文で確かめてください。\n"
  return out

/-! ### 全文 -/

def specReport (r : Spec.Report) : String := Id.run do
  let mut out := s!"明細書の全文分析\n  本文 {r.descriptionChars} 字・請求項 {r.claims.length} 項・実施例 {r.examples}・比較例 {r.comparatives}\n\n"
  out := out ++ "■ 記載項目\n"
  for s in r.sections do
    if s.heading != "" && s.heading != "書類名" && (Doc.claimNumber s.heading).isNone then
      out := out ++ s!"  {Text.padRight s.heading 34} {s.chars} 字 / {s.paras} 段落\n"
  if r.missingSections.isEmpty then out := out ++ "  ✓ 主な記載項目はそろっています。\n"
  for m in r.missingSections do
    out := out ++ s!"  △ 【{m}】が見当たりません。\n"
  out := out ++ "\n■ 請求項の語と明細書本文（サポートの一次チェック）\n"
  let missing := r.support.filter (·.count == 0)
  out := out ++ s!"  請求項の語 {r.support.length} 語のうち、本文に出てこない語 {missing.length} 語\n"
  for t in missing do
    out := out ++ s!"  ✗ {t.term}（請求項{joinNums t.claims}）\n"
  let rare := r.support.filter fun t => t.count == 1
  if !rare.isEmpty then
    out := out ++ s!"  △ 本文に 1 回しか出ない語：{"、".intercalate (rare.map fun t => t.term ++ (if t.firstPara.isEmpty then "" else s!"【{t.firstPara}】"))}\n"
  if missing.isEmpty then out := out ++ "  ✓ 請求項の語はすべて本文に出てきます。\n"
  out := out ++ "\n■ 請求項の形式\n"
  let issues := ClaimText.referenceIssues r.claims ++ ClaimText.antecedentIssues r.claims
  if issues.isEmpty then out := out ++ "  ✓ 引用関係と「前記」の先行詞に指摘はありません。\n"
  for i in issues do
    out := out ++ s!"  △ 請求項{i.claim}：{i.message}\n"
  out := out ++ "\n■ 符号\n"
  if r.signs.isEmpty then out := out ++ "  符号つきの名称は見つかりませんでした。\n"
  else
    out := out ++ s!"  符号つきの名称 {r.signs.length} 種\n"
    if r.signIssues.isEmpty then out := out ++ "  ✓ 符号の使い方に食い違いはありません。\n"
    for i in r.signIssues do
      out := out ++ s!"  △ {i.kind}　{i.message}\n"
  out := out ++ "\n■ 課題と効果\n"
  if r.problemTerms.isEmpty || r.effectTerms.isEmpty then
    out := out ++ "  課題か効果の記載が見当たらないため、対応を確認できません。\n"
  else
    out := out ++ s!"  課題の語 {r.problemTerms.length}・効果の語 {r.effectTerms.length}・共通 {r.sharedTerms.length}\n"
    if r.sharedTerms.isEmpty then
      out := out ++ "  △ 課題と効果に共通する語がありません。効果が課題に答えているか確かめてください。\n"
    else
      out := out ++ s!"  共通する語：{"、".intercalate (r.sharedTerms.take 12)}\n"
  out := out ++ "\n■ 頻出語（本文）\n"
  let maxV := r.topTerms.foldl (fun m (_, n) => max m n) 0
  for (t, n) in r.topTerms do
    out := out ++ s!"  {Text.padRight t 24} {Text.padRight (toString n) 4} {Text.bar n maxV 20}\n"
  return out

end PatentLean.Render
