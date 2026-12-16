/-
  検索式の読み取り・表示・分析。
  判定そのものは `Logic.lean` の証明つき手続き（`checkImplies`）に任せ、
  ここでは式の読み書きと、「外しても結果が変わらない条件」などの探し方だけを書く。
-/
import PatentLean.Text
import PatentLean.Logic

namespace PatentLean.Query
open PatentLean.Logic PatentLean.Logic.Expr

/-! ### 条件の正規化 -/

def normKind (k : String) : String :=
  let u := (Text.normalize k).toUpper
  if ["TEXT", "KW", "KEYWORD", "キーワード", "語", "本文"].contains u then "TEXT"
  else if ["F-TERM", "FTERM", "Fターム", "FT"].contains u then "F-TERM"
  else u

def normCode (v : String) : String :=
  String.ofList ((Text.normalize v).toUpper.toList.filter fun c => !c.isWhitespace)

def mkAtom (kind value : String) : Atom :=
  let k := normKind kind
  if k == "TEXT" then ⟨k, Text.trim (Text.normalize value)⟩ else ⟨k, normCode value⟩

/-! ### 表示 -/

def flatAnd : Expr → List Expr
  | .and l r => flatAnd l ++ flatAnd r
  | e => [e]

def flatOr : Expr → List Expr
  | .or l r => flatOr l ++ flatOr r
  | e => [e]

def allOf : List Expr → Expr
  | [] => .const true
  | [e] => e
  | e :: es => .and e (allOf es)

def anyOf : List Expr → Expr
  | [] => .const false
  | [e] => e
  | e :: es => .or e (anyOf es)

partial def render (e : Expr) (nested : Bool := false) : String :=
  match e with
  | .const true => "TRUE"
  | .const false => "FALSE"
  | .atom a => a.show
  | .not x => "NOT " ++ render x true
  | .and _ _ =>
    let s := " AND ".intercalate ((flatAnd e).map (render · true))
    if nested then "(" ++ s ++ ")" else s
  | .or _ _ =>
    let s := " OR ".intercalate ((flatOr e).map (render · true))
    if nested then "(" ++ s ++ ")" else s

/-! ### 読み取り -/

inductive Tok where
  | lp | rp | andT | orT | notT | eq
  | word (s : String)
  | str (s : String)
  deriving BEq, Repr

private def isBreak (c : Char) : Bool :=
  c.isWhitespace || c.toNat == 0x3000 ||
    "()（）[]［］=＝\"'“”&|!".toList.contains c

partial def tokenize (cs : List Char) (acc : Array Tok := #[]) : Except String (Array Tok) :=
  match cs with
  | [] => .ok acc
  | c :: rest =>
    if c.isWhitespace || c.toNat == 0x3000 then tokenize rest acc
    else if c == '(' || c == '（' || c == '[' || c == '［' then tokenize rest (acc.push .lp)
    else if c == ')' || c == '）' || c == ']' || c == '］' then tokenize rest (acc.push .rp)
    else if c == '=' || c == '＝' then tokenize rest (acc.push .eq)
    else if c == '&' then tokenize rest (acc.push .andT)
    else if c == '|' then tokenize rest (acc.push .orT)
    else if c == '!' then tokenize rest (acc.push .notT)
    else if c == '"' || c == '\'' || c == '“' then
      let close := if c == '“' then '”' else c
      let body := rest.takeWhile (· != close)
      let after := rest.dropWhile (· != close)
      match after with
      | [] => .error s!"引用符 {c} が閉じていません。"
      | _ :: tail => tokenize tail (acc.push (.str (String.ofList body)))
    else
      let w := String.ofList ((c :: rest).takeWhile (!isBreak ·))
      let tail := (c :: rest).dropWhile (!isBreak ·)
      let u := (Text.normalize w).toUpper
      let t := if u == "AND" then Tok.andT else if u == "OR" then .orT else if u == "NOT" then .notT
        else .word w
      tokenize tail (acc.push t)

abbrev P := Except String (Expr × List Tok)

mutual
  partial def parseOr (ts : List Tok) : P := do
    let (l, ts) ← parseAnd ts
    orLoop l ts

  partial def orLoop (l : Expr) (ts : List Tok) : P :=
    match ts with
    | .orT :: ts => do
      let (r, ts) ← parseAnd ts
      orLoop (.or l r) ts
    | _ => .ok (l, ts)

  partial def parseAnd (ts : List Tok) : P := do
    let (l, ts) ← parseUnary ts
    andLoop l ts

  partial def andLoop (l : Expr) (ts : List Tok) : P :=
    match ts with
    | .andT :: .notT :: ts => do
      let (r, ts) ← parseUnary ts
      andLoop (.and l (.not r)) ts
    | .andT :: ts => do
      let (r, ts) ← parseUnary ts
      andLoop (.and l r) ts
    | .notT :: ts => do
      -- 「A NOT B」は「A のうち B を除く」
      let (r, ts) ← parseUnary ts
      andLoop (.and l (.not r)) ts
    | _ => .ok (l, ts)

  partial def parseUnary (ts : List Tok) : P :=
    match ts with
    | .notT :: ts => do
      let (e, ts) ← parseUnary ts
      .ok (.not e, ts)
    | .lp :: ts => do
      let (e, ts) ← parseOr ts
      match ts with
      | .rp :: ts => .ok (e, ts)
      | _ => .error "閉じ括弧 ) が足りません。"
    | .word k :: .eq :: .str v :: ts => .ok (.atom (mkAtom k v), ts)
    | .word k :: .eq :: .word v :: ts => .ok (.atom (mkAtom k v), ts)
    | .str v :: ts => .ok (.atom (mkAtom "TEXT" v), ts)
    | .word v :: ts =>
      if (Text.normalize v).toUpper == "TRUE" then .ok (.const true, ts)
      else if (Text.normalize v).toUpper == "FALSE" then .ok (.const false, ts)
      else .ok (.atom (mkAtom "TEXT" v), ts)
    | [] => .error "式が途中で終わっています。"
    | .rp :: _ => .error "対応する開き括弧 ( がありません。"
    | .eq :: _ => .error "= の前に項目名（TEXT・IPC など）が必要です。"
    | .andT :: _ => .error "AND の前に条件が必要です。"
    | .orT :: _ => .error "OR の前に条件が必要です。"
end

/-- 文字で書かれた検索式を読む。例：`(TEXT="全固体電池" OR TEXT="固体電解質") AND IPC="H01M10/0562" NOT TEXT="液系"` -/
def parse (s : String) : Except String Expr := do
  let toks ← tokenize s.toList
  if toks.isEmpty then throw "式が空です。"
  let (e, rest) ← parseOr toks.toList
  match rest with
  | [] => pure e
  | .rp :: _ => throw "対応する開き括弧 ( がありません。"
  | _ => throw "条件のあいだに AND / OR / NOT がありません。"

/-! ### 前提（条件どうしの関係） -/

def dedupAtoms (xs : List Atom) : List Atom :=
  xs.foldl (fun acc x => if acc.contains x then acc else acc ++ [x]) []

/-- 分類 `a` が付いた特許は、分類 `b` の検索にも当たるか（Patent Atlas の採点と同じ規則）。 -/
def classCovers (kind a b : String) : Bool :=
  if a == b then true
  else if kind == "F-TERM" then a.startsWith b
  else if kind == "FI" then
    let base := ((b.splitOn ",").headD b |>.splitOn "@").headD b
    a.startsWith base
  else
    -- IPC / CPC：サブクラス（H01M）とメイングループ（H01M10/00）は下位を含む
    let main := (b.splitOn "/").headD b
    if !(b.toList.contains '/') then a.startsWith b
    else b.endsWith "/00" && a.startsWith (main ++ "/")

/-- 条件 `a` に当たる特許は必ず条件 `b` にも当たる、と言える組。
    ・語：`a` が `b` を含む（「全固体電池」を含む文は「電池」も含む）
    ・分類：`b` が `a` の上位 -/
def entails (a b : Atom) : Bool :=
  a != b && a.kind == b.kind &&
    (if a.kind == "TEXT" then b.value.length > 0 && Text.contains a.value b.value
     else classCovers a.kind a.value b.value)

def hypPairs (atoms : List Atom) : List (Atom × Atom) :=
  atoms.flatMap fun a => atoms.filterMap fun b => if entails a b then some (a, b) else none

def hypExpr (pairs : List (Atom × Atom)) : Expr :=
  allOf (pairs.map fun (a, b) => .or (.not (.atom a)) (.atom b))

/-- 2 つ（以上）の式に現れる条件から前提を作る。 -/
def hypFor (es : List Expr) : List (Atom × Atom) :=
  hypPairs (dedupAtoms (es.flatMap atoms))

/-! ### 2 つの式の関係 -/

inductive Relation where
  | equivalent
  | narrower (witness : List (Atom × Bool))   -- A ⊂ B。witness は B だけに当たる例
  | broader (witness : List (Atom × Bool))    -- A ⊃ B。witness は A だけに当たる例
  | incomparable (onlyA onlyB : List (Atom × Bool))
  | unknown

def compare (hyp a b : Expr) : Relation :=
  match checkImplies hyp a b, checkImplies hyp b a with
  | .valid, .valid => .equivalent
  | .valid, .counter w => .narrower w
  | .counter w, .valid => .broader w
  | .counter w₁, .counter w₂ => .incomparable w₁ w₂
  | _, _ => .unknown

/-- 反例を「どの条件に当たり、どの条件に当たらない特許か」の言葉にする。 -/
def describeWitness (atoms : List Atom) (w : List (Atom × Bool)) : String :=
  let σ := assignOf w
  let yes := atoms.filter σ
  let no := atoms.filter (!σ ·)
  let y := if yes.isEmpty then "（どの条件にも当たらない）" else "、".intercalate (yes.map Atom.show) ++ " に当たり"
  let n := if no.isEmpty then "" else "、" ++ "、".intercalate (no.map Atom.show) ++ " に当たらない"
  y ++ n ++ "特許"

/-! ### 式の点検 -/

/-- （外す条件, 外したあとの式全体）の一覧。 -/
partial def removals (e : Expr) : List (Expr × Expr) :=
  let group (cs : List Expr) (build : List Expr → Expr) : List (Expr × Expr) :=
    (List.range cs.length).flatMap fun i =>
      let before := cs.take i
      let after := cs.drop (i + 1)
      let c := cs[i]!
      (c, build (before ++ after)) ::
        (removals c).map fun (x, c') => (x, build (before ++ [c'] ++ after))
  match e with
  | .and _ _ => group (flatAnd e) allOf
  | .or _ _ => group (flatOr e) anyOf
  | .not x => (removals x).map fun (c, x') => (c, .not x')
  | _ => []

structure Report where
  expr : Expr
  atoms : List Atom
  hyps : List (Atom × Atom)
  /-- どの特許にも当たらない（条件が矛盾している）。 -/
  neverHits : Bool
  /-- どの特許にも当たる（絞り込みになっていない）。 -/
  alwaysHits : Bool
  /-- 外しても結果が変わらない条件。 -/
  redundant : List Expr

def inspect (e : Expr) : Report :=
  let ats := dedupAtoms (atoms e)
  let hyps := hypPairs ats
  let hyp := hypExpr hyps
  let never := match checkImplies hyp e (.const false) with | .valid => true | _ => false
  let always := match checkImplies hyp (.const true) e with | .valid => true | _ => false
  let red := if never || always then [] else
    (removals e).filterMap fun (c, e') =>
      match compare hyp e e' with
      | .equivalent => some c
      | _ => none
  { expr := e, atoms := ats, hyps := hyps, neverHits := never, alwaysHits := always, redundant := red }

end PatentLean.Query
