/-
  特許文書（公報テキスト・明細書）を見出しと段落に分ける。
  【技術分野】のような見出し、【０００１】のような段落番号を目印にする。
-/
import PatentLean.Text

namespace PatentLean.Doc
open PatentLean

structure Para where
  num : String      -- 段落番号（無ければ空）
  text : String
  deriving Repr, Inhabited

structure Section where
  heading : String
  paras : Array Para
  deriving Repr, Inhabited

def Section.body (s : Section) : String := "\n".intercalate (s.paras.toList.map (·.text))

private def allDigits (s : String) : Bool := s.length > 0 && s.toList.all Text.isAsciiDigit

/-- 【化1】【数1】【表1】【図1】【特許文献1】のように、番号で終わる札は見出しではなく文中の目印。
    （【請求項1】だけは見出しとして扱う。） -/
def isInlineTag (name : String) : Bool :=
  !name.startsWith "請求項" && (name.toList.getLast?.map Text.isAsciiDigit).getD false

/-- 文書を見出しごとに分ける。文字は正規化済み（全角英数字→半角）で返す。 -/
def parse (text : String) : Array Section := Id.run do
  let cs := Text.normChars text
  let mut secs : Array Section := #[]
  let mut heading := ""
  let mut paras : Array Para := #[]
  let mut pnum := ""
  let mut buf : Array Char := #[]
  let mut i := 0
  let flushPara := fun (paras : Array Para) (pnum : String) (buf : Array Char) =>
    let t := Text.trim (String.ofList buf.toList)
    if t.isEmpty then paras else paras.push { num := pnum, text := t }
  while i < cs.size do
    let c := cs[i]!
    if c == '【' then
      -- 閉じ括弧を探す（見出しは短い）
      let mut j := i + 1
      while j < cs.size && j < i + 40 && cs[j]! != '】' && cs[j]! != '\n' do
        j := j + 1
      if j < cs.size && cs[j]! == '】' then
        let name := Text.trim (Text.sliceChars cs (i + 1) j)
        if allDigits name then
          paras := flushPara paras pnum buf
          buf := #[]
          pnum := name
          i := j + 1
          continue
        else if !isInlineTag name && !name.isEmpty then
          paras := flushPara paras pnum buf
          if !(heading.isEmpty && paras.isEmpty) then
            secs := secs.push { heading := heading, paras := paras }
          heading := name
          paras := #[]
          buf := #[]
          pnum := ""
          i := j + 1
          continue
    buf := buf.push c
    i := i + 1
  paras := flushPara paras pnum buf
  if !(heading.isEmpty && paras.isEmpty) then
    secs := secs.push { heading := heading, paras := paras }
  return secs

/-- 見出しが「請求項N」なら N。 -/
def claimNumber (heading : String) : Option Nat :=
  if heading.startsWith "請求項" then
    let rest := Text.trim (heading.drop 3).toString
    if allDigits rest then rest.toNat? else none
  else none

/-- 文書の区分。 -/
inductive Part where
  | description | claims | abstract | other
  deriving DecidableEq, Repr

private def descriptionHeads : List String :=
  ["発明の名称", "考案の名称", "技術分野", "背景技術", "先行技術文献", "発明の概要", "発明の詳細な説明",
   "発明が解決しようとする課題", "課題を解決するための手段", "発明の効果", "図面の簡単な説明",
   "発明を実施するための形態", "発明を実施するための最良の形態", "実施例", "産業上の利用可能性",
   "符号の説明", "明細書"]

/-- 各見出しが明細書本文・請求の範囲・要約のどれに属するかを順に決める。 -/
def classify (secs : Array Section) : Array (Part × Section) := Id.run do
  let mut part := Part.description
  let mut out := #[]
  for s in secs do
    let h := s.heading
    if h == "書類名" then
      let b := s.body
      part := if Text.contains b "請求の範囲" then .claims
        else if Text.contains b "要約" then .abstract
        else if Text.contains b "明細書" then .description
        else .other
      out := out.push (Part.other, s)
    else if (claimNumber h).isSome || h == "特許請求の範囲" || h == "実用新案登録請求の範囲" then
      part := .claims
      out := out.push (Part.claims, s)
    else if h.startsWith "要約" then
      part := .abstract
      out := out.push (Part.abstract, s)
    else if descriptionHeads.contains h then
      part := .description
      out := out.push (Part.description, s)
    else
      out := out.push (part, s)
  return out

end PatentLean.Doc
