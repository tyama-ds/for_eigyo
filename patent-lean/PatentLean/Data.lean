/-
  特許データの読み込み：CSV（Patent Atlas の判定 CSV・一般の特許 CSV）と
  Patent Atlas の「プロジェクトを書き出す」JSON。
-/
import Lean.Data.Json
import PatentLean.Text
import PatentLean.Logic
import PatentLean.Query

namespace PatentLean.Data
open Lean PatentLean PatentLean.Logic

structure Patent where
  id : String := ""
  title : String := ""
  abstract : String := ""
  applicant : String := ""
  ipc : String := ""
  fi : String := ""
  fterm : String := ""
  cpc : String := ""
  year : String := ""
  label : String := ""      -- keep / exclude / 空
  deriving Repr, Inhabited

/-! ### CSV -/

/-- CSV を行と列に分ける（引用符・改行入りの欄・BOM に対応）。 -/
def parseCsv (text : String) : Array (Array String) := Id.run do
  let cs0 := text.toList.toArray
  let cs := if cs0.size > 0 && cs0[0]!.toNat == 0xFEFF then cs0.extract 1 cs0.size else cs0
  -- 区切り文字は 1 行目から決める
  let firstLine := (String.ofList cs.toList).splitOn "\n" |>.headD ""
  let cnt := fun (c : Char) => (firstLine.toList.filter (· == c)).length
  let delim := if cnt '\t' > cnt ',' && cnt '\t' ≥ cnt ';' then '\t'
    else if cnt ';' > cnt ',' then ';' else ','
  let mut rows : Array (Array String) := #[]
  let mut row : Array String := #[]
  let mut field : Array Char := #[]
  let mut quoted := false
  let mut i := 0
  while i < cs.size do
    let c := cs[i]!
    if quoted then
      if c == '"' then
        if i + 1 < cs.size && cs[i + 1]! == '"' then
          field := field.push '"'
          i := i + 1
        else quoted := false
      else field := field.push c
    else if c == '"' && field.isEmpty then quoted := true
    else if c == delim then
      row := row.push (String.ofList field.toList)
      field := #[]
    else if c == '\n' then
      row := row.push (String.ofList field.toList)
      field := #[]
      if !(row.size == 1 && row[0]!.isEmpty) then rows := rows.push row
      row := #[]
    else if c == '\r' then pure ()
    else field := field.push c
    i := i + 1
  if !field.isEmpty || !row.isEmpty then
    row := row.push (String.ofList field.toList)
    rows := rows.push row
  return rows

private def headerNames : List (String × List String) :=
  [("id", ["id", "公報番号", "文献番号", "公開番号", "出願番号", "登録番号", "番号", "publication number", "publication_number", "number"]),
   ("title", ["title", "発明の名称", "名称", "タイトル", "考案の名称"]),
   ("abstract", ["abstract", "要約", "要約文", "抄録"]),
   ("applicant", ["applicant", "出願人", "出願人/権利者", "権利者", "出願人・権利者", "assignee", "applicants"]),
   ("ipc", ["ipc", "国際特許分類", "ipc分類"]),
   ("fi", ["fi"]),
   ("fterm", ["fterm", "f-term", "fターム", "f term"]),
   ("cpc", ["cpc"]),
   ("year", ["year", "公開年", "出願年", "年"]),
   ("date", ["公開日", "出願日", "発行日", "date", "publication date", "publication_date", "filing date"]),
   ("label", ["label", "判定", "要否"])]

private def yearOf (s : String) : String :=
  let digits := String.ofList ((Text.normalize s).toList.takeWhile Text.isAsciiDigit)
  if digits.length ≥ 4 then (digits.take 4).toString else ""

private def normLabel (s : String) : String :=
  let t := Text.trim (Text.normalize s)
  if ["keep", "必要", "要", "○", "1", "true"].contains t then "keep"
  else if ["exclude", "不要", "否", "×", "0", "false"].contains t then "exclude"
  else ""

/-- CSV の文字列から特許の一覧を作る。見出しは日本語・英語の一般的な名前を認識する。 -/
def patentsOfCsv (text : String) : Except String (List Patent) := do
  let rows := parseCsv text
  if rows.size == 0 then throw "CSV が空です。"
  let header := rows[0]!.map fun h => Text.trim (Text.normalize h)
  let col := fun (key : String) =>
    match headerNames.lookup key with
    | some names => names.findSome? fun n => header.findIdx? (· == n)
    | none => none
  if (col "title").isNone && (col "id").isNone then
    throw s!"見出しに「発明の名称」か「公報番号」が見つかりません（見出し：{", ".intercalate header.toList}）。"
  let get := fun (row : Array String) (key : String) =>
    match col key with
    | some i => Text.trim (row.getD i "")
    | none => ""
  let stripQuote := fun (s : String) => if s.startsWith "'" then (s.drop 1).toString else s
  return (rows.extract 1 rows.size).toList.map fun r =>
    let y := let y := yearOf (get r "year"); if y.isEmpty then yearOf (get r "date") else y
    { id := stripQuote (get r "id"), title := stripQuote (get r "title"), abstract := stripQuote (get r "abstract")
      applicant := stripQuote (get r "applicant"), ipc := get r "ipc", fi := get r "fi"
      fterm := get r "fterm", cpc := get r "cpc", year := y, label := normLabel (get r "label") }

/-! ### Patent Atlas のプロジェクト JSON -/

def jstr (j : Json) (key : String) : String :=
  match j.getObjVal? key with
  | .ok (.str s) => s
  | .ok (.num n) => toString n
  | .ok (.bool b) => toString b
  | _ => ""

def jarr (j : Json) (key : String) : Array Json :=
  match j.getObjVal? key with
  | .ok (.arr a) => a
  | _ => #[]

def jstrs (j : Json) (key : String) : List String :=
  (jarr j key).toList.filterMap fun x => match x with | .str s => some s | _ => none

def patentOfJson (j : Json) : Patent :=
  { id := jstr j "id", title := jstr j "title", abstract := jstr j "abstract"
    applicant := jstr j "applicant", ipc := jstr j "ipc", fi := jstr j "fi"
    fterm := jstr j "fterm", cpc := jstr j "cpc", year := yearOf (jstr j "year")
    label := normLabel (jstr j "label") }

/-- Patent Atlas の保存式。 -/
structure SavedQuery where
  id : String
  version : String
  kind : String
  expression : String
  expr : Except String Expr

/-- Patent Atlas の `boolean_tree`（and / or / not / text / class）を式に直す。
    not は「1 つ目のうち 2 つ目を除く」。 -/
partial def exprOfTree (j : Json) : Except String Expr := do
  let op := jstr j "op"
  if op == "text" then
    return .atom (Query.mkAtom "TEXT" (jstr j "value"))
  else if op == "class" then
    return .atom (Query.mkAtom (jstr j "system") (jstr j "value"))
  else
    let children ← (jarr j "children").toList.mapM exprOfTree
    if children.isEmpty then throw "条件の無い演算子があります。"
    if op == "and" then return Query.allOf children
    else if op == "or" then return Query.anyOf children
    else if op == "not" then
      match children with
      | [a, b] => return .and a (.not b)
      | _ => throw "NOT は検索対象と除外対象の 2 条件です。"
    else throw s!"未対応の演算子です：{op}"

/-- `boolean_tree` の無い保存式は、キーワード（AND）・分類（OR）・追加語（OR）・除外語（NOT）から組み立てる。 -/
def exprOfFlat (q : Json) : Except String Expr := do
  let text := fun (w : String) => Expr.atom (Query.mkAtom "TEXT" w)
  let base := (jstrs q "keywords").map text
  let classes := (jarr q "classifications").toList.map fun c =>
    Expr.atom (Query.mkAtom (jstr c "kind") (jstr c "code"))
  let classes := classes.foldl (fun acc x => if acc.contains x then acc else acc ++ [x]) []
  let incl := (jstrs q "include_terms").map text
  let excl := (jstrs q "exclude_terms").map text
  if base.isEmpty && classes.isEmpty then throw "キーワードも分類もありません。"
  let parts := base ++ (if classes.isEmpty then [] else [Query.anyOf classes])
    ++ (if incl.isEmpty then [] else [Query.anyOf incl])
  let tree := Query.allOf parts
  return if excl.isEmpty then tree else .and tree (.not (Query.anyOf excl))

def savedQueryOfJson (q : Json) : SavedQuery :=
  let expr := match q.getObjVal? "boolean_tree" with
    | .ok (.obj o) => exprOfTree (.obj o)
    | _ => exprOfFlat q
  { id := jstr q "id", version := jstr q "version", kind := jstr q "type"
    expression := jstr q "expression", expr := expr }

structure Project where
  keywords : String
  patents : List Patent
  queries : List SavedQuery

def projectOfJson (text : String) : Except String Project := do
  let j ← (Json.parse text).mapError fun e => s!"JSON を読めません：{e}"
  match j.getObjVal? "patents" with
  | .ok (.arr ps) =>
    return { keywords := jstr j "keywords"
             patents := ps.toList.map patentOfJson
             queries := (jarr j "queries").toList.map savedQueryOfJson }
  | _ => throw "Patent Atlas のプロジェクト JSON ではありません（patents がありません）。"

/-! ### 特許が検索条件に当たるか -/

private def splitOnAny (s : String) (seps : List Char) : List String :=
  (s.split fun c => seps.contains c).toList.map (·.toString)

private def dropBrackets (s : String) : String := Id.run do
  let mut depth := 0
  let mut out : Array Char := #[]
  for c in s.toList do
    if c == '[' || c == '(' then depth := depth + 1
    else if c == ']' || c == ')' then depth := depth - 1
    else if depth == 0 then out := out.push c
  return String.ofList out.toList

/-- 分類の欄をコードの一覧にする（空白を除き、大文字にそろえる）。 -/
def codes (kind field : String) : List String :=
  let f := dropBrackets (Text.normalize field)
  let seps := if kind == "FI" then [';', '|', '\n', '；'] else [';', ',', '|', '\n', '；', '、']
  let parts := if kind == "F-TERM" then splitOnAny f (seps ++ [' ']) else splitOnAny f seps
  (parts.map Query.normCode).filter (!·.isEmpty)

/-- 特許 `p` が条件 `a` に当たるか。語はタイトル＋要約の部分一致、分類は上位の記号が下位を含む。 -/
def sat (p : Patent) (a : Atom) : Bool :=
  if a.kind == "TEXT" then Text.contains (p.title ++ " " ++ p.abstract) a.value
  else
    let field := if a.kind == "IPC" then p.ipc else if a.kind == "FI" then p.fi
      else if a.kind == "F-TERM" then p.fterm else if a.kind == "CPC" then p.cpc else ""
    (codes a.kind field).any fun code => Query.classCovers a.kind code a.value

def hits (ps : List Patent) (e : Expr) : List Patent := ps.filter fun p => e.eval (sat p)

end PatentLean.Data
