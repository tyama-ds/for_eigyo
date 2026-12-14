/-
  文字列の下ごしらえ。日本語の特許文を、形態素解析なしで扱うための最小限の道具。
  ・全角英数字を半角に、英字を小文字にそろえる
  ・部分文字列の検索と出現回数
  ・漢字・カタカナ・英数字の連なりを「語」として取り出す
-/
namespace PatentLean.Text

/-- 全角の英数字・記号を半角に、英字を小文字に、全角空白を半角空白にそろえる。 -/
def normChar (c : Char) : Char :=
  let n := c.toNat
  if 0xFF01 ≤ n ∧ n ≤ 0xFF5E then (Char.ofNat (n - 0xFEE0)).toLower
  else if n = 0x3000 then ' '
  else c.toLower

/-- 正規化した文字の並び（Windows の改行 CR は捨てる）。 -/
def normChars (s : String) : Array Char := ((s.toList.filter (· != '\r')).map normChar).toArray

def normalize (s : String) : String := String.ofList ((s.toList.filter (· != '\r')).map normChar)

def isKanji (c : Char) : Bool :=
  let n := c.toNat
  (0x4E00 ≤ n && n ≤ 0x9FFF) || (0x3400 ≤ n && n ≤ 0x4DBF) || n == 0x3005

def isKatakana (c : Char) : Bool :=
  let n := c.toNat
  0x30A1 ≤ n && n ≤ 0x30FC && n != 0x30FB

def isHiragana (c : Char) : Bool :=
  let n := c.toNat
  0x3041 ≤ n && n ≤ 0x309F

def isAsciiAlpha (c : Char) : Bool := ('a' ≤ c && c ≤ 'z') || ('A' ≤ c && c ≤ 'Z')
def isAsciiDigit (c : Char) : Bool := '0' ≤ c && c ≤ '9'

/-- `hay` の位置 `i` から `needle` が始まるか。 -/
def matchAt (hay needle : Array Char) (i : Nat) : Bool :=
  i + needle.size ≤ hay.size &&
    (List.range needle.size).all fun j => hay[i + j]! == needle[j]!

/-- `start` 以降で `needle` が最初に現れる位置。 -/
def findFrom (hay needle : Array Char) (start : Nat) : Option Nat :=
  if needle.size == 0 then none
  else (List.range (hay.size + 1 - start)).findSome? fun k =>
    if matchAt hay needle (start + k) then some (start + k) else none

def containsChars (hay needle : Array Char) : Bool := (findFrom hay needle 0).isSome

/-- 正規化（全角→半角・小文字化）したうえでの部分一致。 -/
def contains (hay needle : String) : Bool :=
  containsChars (normChars hay) (normChars needle)

/-- 重ならない出現回数。 -/
def countChars (hay needle : Array Char) : Nat := Id.run do
  if needle.size == 0 then return 0
  let mut n := 0
  let mut i := 0
  while i + needle.size ≤ hay.size do
    if matchAt hay needle i then
      n := n + 1
      i := i + needle.size
    else
      i := i + 1
  return n

def count (hay needle : String) : Nat := countChars (normChars hay) (normChars needle)

def trim (s : String) : String := s.trimAscii.toString

def sliceChars (cs : Array Char) (a b : Nat) : String := String.ofList (cs.extract a b).toList

/-- 文字の種類。語の切れ目を決めるのに使う。 -/
inductive CharKind where
  | jp      -- 漢字・カタカナ
  | alpha   -- 英字
  | digit   -- 数字
  | other
  deriving DecidableEq, Repr, Inhabited

def kindOf (c : Char) : CharKind :=
  if isKanji c || isKatakana c then .jp
  else if isAsciiAlpha c then .alpha
  else if isAsciiDigit c then .digit
  else .other

/-- 文字の種類が同じ間の連なりに分ける（種類・文字列・開始位置）。 -/
def runs (cs : Array Char) : Array (CharKind × String × Nat) := Id.run do
  let mut out : Array (CharKind × String × Nat) := #[]
  let mut i := 0
  while i < cs.size do
    let k := kindOf cs[i]!
    let mut j := i + 1
    while j < cs.size && kindOf cs[j]! == k do
      j := j + 1
    out := out.push (k, sliceChars cs i j, i)
    i := j
  return out

/-- 語の頭に付く指示語。語そのものではないので外す。 -/
def leadWords : List String := ["前記", "当該", "上記", "下記", "該", "各", "本"]

def stripLead (s : String) : String := Id.run do
  let mut t := s
  let mut changed := true
  while changed do
    changed := false
    for w in leadWords do
      if t.startsWith w && t.length > w.length + 1 then
        t := (t.drop w.length).toString
        changed := true
  return t

/-- 意味を運ばない語（構成要件の照合に使わない）。 -/
def stopWords : List String :=
  ["請求項", "記載", "特徴", "前記", "当該", "上記", "下記", "以上", "以下", "未満", "場合",
   "何れか", "一項", "いずれか", "少なくとも", "一つ", "複数", "それぞれ", "こと", "もの", "ため",
   "及び", "又は", "並びに", "若しくは", "且つ", "或いは", "即ち", "例えば", "方法", "装置",
   "システム", "プログラム", "発明", "実施例", "比較例", "実施形態", "一方", "従来"]

def dedup (xs : List String) : List String :=
  xs.foldl (fun acc x => if acc.contains x then acc else acc ++ [x]) []

/-- 語の末尾に付いた接続の漢字（「正極及び負極」の「及」など）。 -/
def joinTail : List Char := ['及', '又', '並', '若', '或', '且']

/-- 漢字の直後に来ると、その漢字が動詞・形容詞の語幹だと分かる送り仮名（「備える」「含む」「用いる」）。 -/
def okurigana : List Char := "えけめれむみいわっちりるぶべびぐげぎせ".toList

/-- 文字列から語を取り出す（語, 開始位置）。
    ・漢字・カタカナの連なり 2 文字以上（「前記」などの指示語、接続の漢字、動詞の語幹は外す）
    ・英字の連なり 2 文字以上（数字の直後の英字は単位とみなして外す） -/
def words (cs : Array Char) : List (String × Nat) := Id.run do
  let rs := runs cs
  let mut out : List (String × Nat) := []
  for i in [0:rs.size] do
    let (k, w, pos) := rs[i]!
    if k == .jp then
      let mut chars := w.toList
      let next := cs.getD (pos + w.length) ' '
      if !chars.isEmpty && joinTail.contains chars.getLast! then
        while !chars.isEmpty && joinTail.contains chars.getLast! do
          chars := chars.dropLast
      else if chars.length ≥ 2 && okurigana.contains next then
        chars := chars.dropLast
      let w' := stripLead (String.ofList chars)
      if w'.length ≥ 2 && !stopWords.contains w' then out := out ++ [(w', pos)]
    else if k == .alpha then
      let afterDigit := i > 0 && rs[i - 1]!.1 == .digit
      if w.length ≥ 2 && !afterDigit && !stopWords.contains w then out := out ++ [(w, pos)]
  return out

/-- 文に出てくる語（重複なし・出現順）。 -/
def terms (s : String) : List String :=
  dedup ((words (normChars s)).map (·.1))

/-- 端末での表示幅（全角は 2 桁）。 -/
def charWidth (c : Char) : Nat :=
  let n := c.toNat
  if (0x1100 ≤ n && n ≤ 0x115F) || (0x2E80 ≤ n && n ≤ 0xA4CF) || (0xAC00 ≤ n && n ≤ 0xD7A3) ||
     (0xF900 ≤ n && n ≤ 0xFAFF) || (0xFE30 ≤ n && n ≤ 0xFE4F) || (0xFF00 ≤ n && n ≤ 0xFF60) ||
     (0xFFE0 ≤ n && n ≤ 0xFFE6) then 2 else 1

def width (s : String) : Nat := s.toList.foldl (fun acc c => acc + charWidth c) 0

def padRight (s : String) (n : Nat) : String :=
  s ++ String.ofList (List.replicate (n - width s) ' ')

def padLeft (s : String) (n : Nat) : String :=
  String.ofList (List.replicate (n - width s) ' ') ++ s

def bar (value max width : Nat) : String :=
  let n := if max == 0 then 0 else (value * width + max - 1) / max
  String.ofList (List.replicate n '█')

def percent (a b : Nat) : String :=
  if b == 0 then "—" else
    let p := (a * 1000 + b / 2) / b
    s!"{p / 10}.{p % 10}%"

end PatentLean.Text
