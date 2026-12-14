/-
  請求項の文章を読む：請求項ごとに分け、引用関係（従属）と構成要件を取り出し、
  対象の文章と照らしてクレームチャートを作る。
  文の分け方と照合は字面にもとづく目安で、法的な判断ではない。
  充足・非充足の集計は `Claims.lean` の証明つきの関数（`satisfies`）で行う。
-/
import PatentLean.Text
import PatentLean.Doc
import PatentLean.Claims

namespace PatentLean.ClaimText
open PatentLean PatentLean.Claims

/-- 位置 `i` からの数字を読む（値, 次の位置）。 -/
def readDigits (cs : Array Char) (i : Nat) : Option (Nat × Nat) := Id.run do
  let mut j := i
  let mut v := 0
  while j < cs.size && Text.isAsciiDigit cs[j]! do
    v := v * 10 + (cs[j]!.toNat - '0'.toNat)
    j := j + 1
  if j == i then none else some (v, j)

def skipSpaces (cs : Array Char) (i : Nat) : Nat := Id.run do
  let mut j := i
  while j < cs.size && (cs[j]! == ' ' || cs[j]! == '\n' || cs[j]! == '\t' || cs[j]! == '\r') do
    j := j + 1
  return j

/-- 位置 `i` でいずれかの語に一致したら、その直後の位置。 -/
def matchAny (cs : Array Char) (i : Nat) (words : List String) : Option Nat :=
  words.findSome? fun w =>
    let ws := w.toList.toArray
    if Text.matchAt cs ws i then some (i + ws.size) else none

private def rangeWords : List String := ["ないし", "乃至", "から", "~", "〜", "-", "−", "‐"]
private def listWords : List String :=
  ["若しくは", "もしくは", "或いは", "あるいは", "または", "および", "又は", "及び", "、", ",", "・", "と"]
private def claimWord : Array Char := "請求項".toList.toArray

/-- 文中の「請求項N」の参照をすべて読む（「1又は2」「1〜3のいずれか」も展開する）。 -/
def references (cs : Array Char) : List Nat := Id.run do
  let mut out : List Nat := []
  let mut i := 0
  while i < cs.size do
    if Text.matchAt cs claimWord i then
      match readDigits cs (skipSpaces cs (i + 3)) with
      | none => i := i + 3
      | some (n, k) =>
        out := out ++ [n]
        let mut last := n
        let mut pos := k
        let mut go := true
        while go do
          let p := skipSpaces cs pos
          match matchAny cs p rangeWords with
          | some p2 =>
            let p3 := skipSpaces cs p2
            let p3 := if Text.matchAt cs claimWord p3 then skipSpaces cs (p3 + 3) else p3
            match readDigits cs p3 with
            | some (m, k2) =>
              out := out ++ (List.range (m - last)).map (· + last + 1)
              last := m
              pos := k2
            | none => go := false
          | none =>
            match matchAny cs p listWords with
            | some p2 =>
              let p3 := skipSpaces cs p2
              let p3 := if Text.matchAt cs claimWord p3 then skipSpaces cs (p3 + 3) else p3
              match readDigits cs p3 with
              | some (m, k2) =>
                out := out ++ [m]
                last := m
                pos := k2
              | none => go := false
            | none => go := false
        i := pos
    else
      i := i + 1
  return out.foldl (fun acc x => if acc.contains x then acc else acc ++ [x]) []

private def elementDelims : List String :=
  ["と、", "であって、", "において、", "を備え、", "を有し、", "を含み、", "を具備し、", "\n"]

/-- 請求項の文を構成要件に分ける（「〜と、」「〜を備え、」「〜であって、」や改行で区切る）。 -/
def splitElements (body : String) : List String := Id.run do
  let cs := Text.normChars body
  let mut out : List String := []
  let mut start := 0
  let mut i := 0
  while i < cs.size do
    match matchAny cs i elementDelims with
    | some j =>
      out := out ++ [Text.sliceChars cs start j]
      start := j
      i := j
    | none => i := i + 1
  out := out ++ [Text.sliceChars cs start cs.size]
  let clean := out.map fun s =>
    let t := Text.trim s
    if t.endsWith "。" then (t.dropEnd 1).toString else t
  return clean.filter fun s => !(Text.terms s).isEmpty

def mkClaim (num : Nat) (body : String) : Claim :=
  let cs := Text.normChars body
  { num := num
    parents := (references cs).filter (· != num)
    elements := splitElements body
    text := Text.trim (Text.normalize body) }

/-- 行頭の「請求項N」を区切りにして分ける（【請求項N】の形でない文章用）。 -/
private def splitByLineMarkers (text : String) : List (Nat × String) := Id.run do
  let cs := Text.normChars text
  let mut marks : Array (Nat × Nat × Nat) := #[]   -- (番号, 見出し開始, 本文開始)
  let mut i := 0
  while i < cs.size do
    let atLineStart := i == 0 || cs[i - 1]! == '\n'
    let p := if atLineStart then skipSpaces cs i else i
    let p' := if atLineStart && p < cs.size && (cs[p]! == '[' || cs[p]! == '(') then p + 1 else p
    if atLineStart && Text.matchAt cs claimWord p' then
      match readDigits cs (p' + 3) with
      | some (n, k) =>
        let k := if k < cs.size && (cs[k]! == ']' || cs[k]! == ')' || cs[k]! == ':' || cs[k]! == '.') then k + 1 else k
        marks := marks.push (n, i, k)
        i := k
      | none => i := i + 1
    else
      i := i + 1
  let mut out : List (Nat × String) := []
  for idx in [0:marks.size] do
    let (n, _, b) := marks[idx]!
    let e := if idx + 1 < marks.size then marks[idx + 1]!.2.1 else cs.size
    out := out ++ [(n, Text.sliceChars cs b e)]
  return out

/-- 文章から請求項を取り出す。 -/
def parse (text : String) : List Claim :=
  let secs := Doc.parse text
  let fromHeads := secs.toList.filterMap fun s =>
    (Doc.claimNumber s.heading).map fun n => mkClaim n s.body
  if !fromHeads.isEmpty then fromHeads
  else
    let byLine := splitByLineMarkers text
    if !byLine.isEmpty then byLine.map fun (n, b) => mkClaim n b
    else if (Text.trim text).isEmpty then []
    else [mkClaim 1 text]

/-! ### 引用関係 -/

/-- 引用をたどって行き着く請求項（自分は含まない）。 -/
def ancestors (cs : List Claim) (n : Nat) : List Nat := Id.run do
  let mut seen : List Nat := []
  let mut frontier := [n]
  for _ in [0:cs.length + 1] do
    let mut next : List Nat := []
    for m in frontier do
      match cs.find? (·.num == m) with
      | some c =>
        for p in c.parents do
          if !seen.contains p && p != n then
            seen := seen ++ [p]
            next := next ++ [p]
      | none => pure ()
    frontier := next
  return seen

structure Issue where
  claim : Nat
  message : String
  deriving Repr

/-- 引用関係の形式的な問題（存在しない請求項・後の請求項・自分自身の引用）。 -/
def referenceIssues (cs : List Claim) : List Issue :=
  cs.flatMap fun c =>
    let raw := references (Text.normChars c.text)
    (if raw.contains c.num then [{ claim := c.num, message := "自分自身を引用しています。" : Issue }] else []) ++
    c.parents.filterMap fun p =>
      if !(cs.any (·.num == p)) then
        some { claim := c.num, message := s!"請求項{p} を引用していますが、その請求項がありません。" }
      else if p > c.num then
        some { claim := c.num, message := s!"後ろの請求項{p} を引用しています。" }
      else none

private def positional : List Char := ['上', '下', '内', '外', '間', '側', '毎', '中', '等', '同', '士', '用', '製', '部']

/-- 「前記」「当該」「上記」の直後の語を読む。 -/
private def termAfter (cs : Array Char) (j : Nat) : String := Id.run do
  let isWord := fun (c : Char) => Text.kindOf c != .other
  let mut k := j
  while k < cs.size && isWord cs[k]! do
    k := k + 1
  -- 「第1の電極」は「の」をまたいで 1 語として読む
  let head := Text.sliceChars cs j k
  if head.startsWith "第" && head.length ≤ 4 && k < cs.size && cs[k]! == 'の' then
    let mut m := k + 1
    while m < cs.size && isWord cs[m]! do
      m := m + 1
    k := m
  let mut chars := (cs.extract j k).toList
  if !chars.isEmpty && Text.joinTail.contains chars.getLast! then
    while !chars.isEmpty && Text.joinTail.contains chars.getLast! do
      chars := chars.dropLast
  else if chars.length ≥ 2 && Text.isKanji chars.getLast! && Text.okurigana.contains (cs.getD k ' ') then
    chars := chars.dropLast
  return String.ofList chars

/-- 先行詞のない「前記〜」を探す。その請求項の手前か、引用元の請求項に同じ語が無ければ指摘する。 -/
def antecedentIssues (cs : List Claim) : List Issue :=
  cs.flatMap fun c => Id.run do
    let chars := Text.normChars c.text
    let upstream := (ancestors cs c.num).filterMap fun n => (cs.find? (·.num == n)).map (Text.normChars ·.text)
    let mut out : List Issue := []
    let mut reported : List String := []
    for marker in ["前記", "当該", "上記"] do
      let m := marker.toList.toArray
      let mut i := 0
      while i < chars.size do
        if Text.matchAt chars m i then
          let term := termAfter chars (i + m.size)
          if term.length ≥ 2 && !reported.contains term then
            let before := chars.extract 0 i
            let known := fun (t : String) =>
              let ts := t.toList.toArray
              Text.containsChars before ts || upstream.any (Text.containsChars · ts)
            let stripped :=
              if term.length ≥ 3 && positional.contains term.toList.getLast! then
                String.ofList term.toList.dropLast else term
            if !(known term || known stripped) then
              reported := reported ++ [term]
              -- どこまでなら既出かを手がかりとして示す
              let prefixes := (List.range (term.length - 2)).map fun d => String.ofList (term.toList.take (term.length - 1 - d))
              let hint := match prefixes.find? known with
                | some p => s!"（「{p}」までは既出）"
                | none => ""
              out := out ++ [{ claim := c.num, message := s!"「{marker}{term}」の先行詞が見当たりません{hint}。" }]
          i := i + m.size
        else
          i := i + 1
    return out

/-! ### クレームチャート -/

/-- 人の判断による上書き。構成要件は「請求項の番号-その請求項の中での順番」（例：1-4）で指す。 -/
structure Override where
  target : String := ""     -- 対象のファイル名（空か * ならすべての対象）
  claim : Nat
  index : Nat               -- 1 始まり
  value : Bool              -- true：あり　false：なし
  note : String := ""
  text : String := ""       -- 上書きを書いたときの構成要件の文（食い違いの検出用。空なら確かめない）
  deriving Repr, Inhabited

def Override.id (o : Override) : String := s!"{o.claim}-{o.index}"

structure ElementResult where
  id : String := ""
  element : String
  terms : List String
  found : List String
  missing : List String
  /-- 語の照合による自動判定。 -/
  auto : Bool
  /-- 人の判断（あれば）。 -/
  override : Option Bool := none
  note : String := ""
  /-- 上書きを書いたときから構成要件の文が変わっている。 -/
  stale : Bool := false
  /-- 最終の判断（人の判断があればそれ、無ければ自動判定）。 -/
  ok : Bool
  deriving Repr, Inhabited

/-- 構成要件 1 つを対象の文章と照らす。語のうち `threshold`％以上が見つかれば「あり」とする。 -/
def judgeElement (target : Array Char) (threshold : Nat) (e : String) : ElementResult :=
  let ts := Text.terms e
  let found := ts.filter fun t => Text.containsChars target t.toList.toArray
  let missing := ts.filter fun t => !found.contains t
  let ok := !ts.isEmpty && found.length * 100 ≥ threshold * ts.length
  { element := e, terms := ts, found := found, missing := missing, auto := ok, ok := ok }

structure ClaimResult where
  claim : Claim
  elements : List ElementResult     -- この請求項が加える構成要件
  ownOk : Bool                      -- 自分の構成要件がすべて「あり」
  satisfied : Bool                  -- 請求項として充足（引用先を含めてすべて「あり」）
  autoSatisfied : Bool              -- 人の判断を入れない場合の充足
  parentsOk : List Nat              -- 充足した引用先
  deriving Repr

/-- 存在しない構成要件を指している上書き。 -/
def unknownOverrides (cs : List Claim) (ovs : List Override) : List Override :=
  ovs.filter fun o =>
    match cs.find? (·.num == o.claim) with
    | some c => o.index == 0 || o.index > c.elements.length
    | none => true

/-- 対象 1 件に対するクレームチャート。
    構成要件ごとの判断（自動判定、人の判断があればそれ）を決めたあと、
    請求項ごとの充足は `Claims.judgeAll` で集計する。
    構成要件は番号（1-4 など）で区別するので、同じ文の構成要件が別の請求項にあっても混ざらない。 -/
def chart (cs : List Claim) (target : String) (threshold : Nat := 100)
    (ovs : List Override := []) : List ClaimResult :=
  let t := Text.normChars target
  let rows : List (Claim × List ElementResult) := cs.map fun c =>
    (c, (List.range c.elements.length).map fun i =>
      let r := judgeElement t threshold c.elements[i]!
      let id := s!"{c.num}-{i + 1}"
      match ovs.find? (fun o => o.claim == c.num && o.index == i + 1) with
      | some o =>
        { r with id := id, override := some o.value, note := o.note, ok := o.value
                 stale := !o.text.isEmpty && Text.trim (Text.normalize o.text) != r.element }
      | none => { r with id := id })
  let byId : List Claim := rows.map fun (c, rs) => { c with elements := rs.map (·.id) }
  let all := rows.flatMap (·.2)
  let final := fun (id : String) => ((all.find? (·.id == id)).map (·.ok)).getD false
  let auto := fun (id : String) => ((all.find? (·.id == id)).map (·.auto)).getD false
  let verdicts := judgeAll final byId
  let autoVerdicts := judgeAll auto byId
  rows.map fun (c, rs) =>
    { claim := c
      elements := rs
      ownOk := rs.all (·.ok)
      satisfied := lookupOk verdicts c.num
      autoSatisfied := lookupOk autoVerdicts c.num
      parentsOk := c.parents.filter (lookupOk verdicts) }

end PatentLean.ClaimText
