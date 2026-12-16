/-
  明細書全文の分析。請求項だけでなく、明細書本文とのつながりを点検する。
  ・請求項の語が明細書本文に出てくるか（サポート要件の一次チェック）
  ・符号の使い方がそろっているか（同じ符号に別の名称、符号の説明との食い違い）
  ・記載項目がそろっているか、課題と効果が対応しているか
  ・頻出語、実施例・比較例の数
  いずれも字面にもとづく点検で、指摘は「人が確かめる候補」である。
-/
import Std.Data.HashMap
import PatentLean.Text
import PatentLean.Doc
import PatentLean.ClaimText

namespace PatentLean.Spec
open PatentLean PatentLean.Doc PatentLean.Claims

structure SectionInfo where
  heading : String
  part : Part
  chars : Nat
  paras : Nat

/-- 請求項の語が明細書本文のどこに出るか。 -/
structure TermSupport where
  term : String
  count : Nat
  firstPara : String
  claims : List Nat      -- その語を使う請求項

structure SignUse where
  sign : String
  name : String
  count : Nat

structure SignIssue where
  kind : String
  message : String

structure Report where
  sections : Array SectionInfo
  missingSections : List String
  claims : List Claim
  support : List TermSupport
  signs : List SignUse
  signIssues : List SignIssue
  topTerms : List (String × Nat)
  examples : Nat
  comparatives : Nat
  problemTerms : List String
  effectTerms : List String
  sharedTerms : List String
  descriptionChars : Nat

private def requiredSections : List (String × List String) :=
  [("技術分野", ["技術分野"]),
   ("背景技術", ["背景技術"]),
   ("発明が解決しようとする課題", ["解決しようとする課題"]),
   ("課題を解決するための手段", ["解決するための手段"]),
   ("発明の効果", ["発明の効果"]),
   ("発明を実施するための形態", ["実施するための形態", "実施するための最良の形態", "実施の形態", "実施形態"])]

private def signNameStops : List String :=
  ["図", "式", "表", "実施例", "比較例", "参考例", "請求項", "段落", "文献", "工程", "ステップ",
   "形態", "条件", "試料", "サンプル", "番号", "第", "約", "合計", "最大", "最小", "平均", "化", "数"]

private def unitFollowers : List Char :=
  "%％℃°.〜~-－:：/μ㎛個回倍秒分時日年月度種本枚重質体原以未程番号項件段つ".toList

private def isSuffixRelated (a b : String) : Bool := a.endsWith b || b.endsWith a

/-- 本文から「名称＋符号」（例：正極10、固体電解質層12a）を拾う。 -/
def collectSigns (text : String) : List SignUse := Id.run do
  let rs := Text.runs (Text.normChars text)
  let mut acc : Std.HashMap (String × String) Nat := {}
  let mut order : Array (String × String) := #[]
  for r in [1:rs.size] do
    let (k, digits, _) := rs[r]!
    let (pk, pw, _) := rs[r - 1]!
    if k == .digit && pk == .jp then
      -- 直後が単位や助数詞なら、符号ではなく数量
      let mut sign := digits
      let mut skip := false
      if r + 1 < rs.size then
        let (nk, nw, _) := rs[r + 1]!
        let first := nw.toList.headD ' '
        if nk == .alpha then
          if nw.length == 1 then sign := digits ++ nw else skip := true
        else if unitFollowers.contains first then skip := true
      let mut name := Text.stripLead pw
      -- 「第1電極10」は「第1電極」という名称として読む
      if r ≥ 3 then
        let (k2, w2, _) := rs[r - 2]!
        let (k3, w3, _) := rs[r - 3]!
        if k2 == .digit && k3 == .jp && w3.endsWith "第" then
          name := "第" ++ w2 ++ name
      if !skip && name.length ≥ 2 && !(signNameStops.any fun s => name.endsWith s) then
        let key := (sign, name)
        if !acc.contains key then order := order.push key
        acc := acc.insert key (acc.getD key 0 + 1)
  return order.toList.map fun (s, n) => { sign := s, name := n, count := acc.getD (s, n) 0 }

/-- 【符号の説明】の各行を「符号, 名称」に読む。 -/
def parseSignList (body : String) : List (String × String) := Id.run do
  let cs := Text.normChars body
  let normalized := String.ofList (cs.toList.map fun c => if c == '、' || c == ',' || c == ';' || c == '。' then '\n' else c)
  let mut out := []
  for line in normalized.splitOn "\n" do
    let l := (Text.trim line).toList.toArray
    match ClaimText.readDigits l 0 with
    | none => pure ()
    | some (_, k) =>
      let k := if k < l.size && Text.isAsciiAlpha l[k]! && (k + 1 ≥ l.size || !Text.isAsciiAlpha l[k + 1]!) then k + 1 else k
      let sign := Text.sliceChars l 0 k
      let mut j := k
      while j < l.size && Text.kindOf l[j]! == .other do
        j := j + 1
      let mut e := j
      while e < l.size && l[e]! != ' ' do
        e := e + 1
      let name := Text.sliceChars l j e
      if name.length ≥ 2 then out := out ++ [(sign, name)]
  return out

def signIssues (signs : List SignUse) (listed : Option (List (String × String))) : List SignIssue := Id.run do
  let mut out : List SignIssue := []
  let signIds := Text.dedup (signs.map (·.sign))
  let primary := fun (sign : String) =>
    (signs.filter (·.sign == sign)).foldl
      (fun (best : Option SignUse) u => match best with
        | some b => if u.count > b.count then some u else some b
        | none => some u) none
  for s in signIds do
    match primary s with
    | none => pure ()
    | some p =>
      let others := signs.filter fun u => u.sign == s && u.name != p.name && !isSuffixRelated u.name p.name
      if !others.isEmpty then
        let names := "、".intercalate (others.map fun u => s!"{u.name}（{u.count}回）")
        out := out ++ [{ kind := "同じ符号に別の名称"
                         message := s!"符号 {s}：{p.name}（{p.count}回）のほかに {names}" }]
  let names := Text.dedup (signs.map (·.name))
  for n in names do
    let uses := signs.filter (·.name == n)
    if uses.length > 1 then
      let ss := "、".intercalate (uses.map fun u => s!"{u.sign}（{u.count}回）")
      out := out ++ [{ kind := "同じ名称に複数の符号", message := s!"{n}：{ss}" }]
  match listed with
  | none => pure ()
  | some entries =>
    for (sign, name) in entries do
      match primary sign with
      | none => out := out ++ [{ kind := "符号の説明だけにある", message := s!"{sign} {name}（本文に出てきません）" }]
      | some p =>
        if !isSuffixRelated p.name name then
          out := out ++ [{ kind := "符号の説明と本文の名称が違う"
                           message := s!"符号 {sign}：符号の説明は「{name}」、本文は「{p.name}」（{p.count}回）" }]
    for s in signIds do
      let total := (signs.filter (·.sign == s)).foldl (fun a u => a + u.count) 0
      if total ≥ 2 && !(entries.any (·.1 == s)) then
        match primary s with
        | some p => out := out ++ [{ kind := "符号の説明に無い", message := s!"{s} {p.name}（本文に{total}回）" }]
        | none => pure ()
  return out

private def countDistinctAfter (cs : Array Char) (word : String) : Nat := Id.run do
  let w := word.toList.toArray
  let mut seen : List Nat := []
  let mut i := 0
  while i < cs.size do
    if Text.matchAt cs w i then
      match ClaimText.readDigits cs (i + w.size) with
      | some (n, k) =>
        if !seen.contains n then seen := seen ++ [n]
        i := k
      | none => i := i + w.size
    else
      i := i + 1
  return seen.length

def termCounts (text : String) : List (String × Nat) := Id.run do
  let mut acc : Std.HashMap String Nat := {}
  for (w, _) in Text.words (Text.normChars text) do
    acc := acc.insert w (acc.getD w 0 + 1)
  let arr := acc.toArray.qsort fun a b => a.2 > b.2 || (a.2 == b.2 && a.1 < b.1)
  return arr.toList

/-- 明細書全文を分析する。 -/
def analyze (text : String) : Report := Id.run do
  let secs := classify (Doc.parse text)
  let infos := secs.map fun (p, s) =>
    { heading := s.heading, part := p, chars := s.body.length, paras := s.paras.size : SectionInfo }
  let desc := secs.filter fun (p, s) => p == .description && s.heading != "符号の説明" && s.heading != ""
  let descParas : Array Para := desc.foldl (fun acc (_, s) => acc ++ s.paras) #[]
  let descText := "\n".intercalate (descParas.toList.map (·.text))
  let descChars := Text.normChars descText
  let headings := secs.toList.map (·.2.heading)
  let missing := requiredSections.filterMap fun (label, keys) =>
    if headings.any fun h => keys.any fun k => Text.contains h k then none else some label
  let claims := ClaimText.parse text
  -- サポート：請求項の語ごとに、本文での出現を数える
  let mut support : List TermSupport := []
  let mut seen : List String := []
  for c in claims do
    for t in c.elements.flatMap Text.terms do
      if !seen.contains t then
        seen := seen ++ [t]
        let ts := t.toList.toArray
        let first := descParas.find? fun p => Text.containsChars (Text.normChars p.text) ts
        let users := claims.filter fun c' => (c'.elements.flatMap Text.terms).contains t
        support := support ++ [{ term := t, count := Text.countChars descChars ts
                                 firstPara := (first.map (·.num)).getD ""
                                 claims := users.map (·.num) }]
  let signs := collectSigns descText
  let listSec := secs.find? fun (_, s) => Text.contains s.heading "符号の説明"
  let listed := listSec.map fun (_, s) => parseSignList s.body
  let bodyOf := fun (key : String) =>
    "\n".intercalate ((secs.toList.filter fun (p, s) => p == .description && Text.contains s.heading key).map (·.2.body))
  let problem := Text.terms (bodyOf "解決しようとする課題")
  let effect := Text.terms (bodyOf "発明の効果")
  return {
    sections := infos
    missingSections := missing
    claims := claims
    support := support
    signs := signs
    signIssues := signIssues signs listed
    topTerms := (termCounts descText).take 20
    examples := countDistinctAfter descChars "実施例"
    comparatives := countDistinctAfter descChars "比較例"
    problemTerms := problem
    effectTerms := effect
    sharedTerms := problem.filter effect.contains
    descriptionChars := descChars.size
  }

end PatentLean.Spec
