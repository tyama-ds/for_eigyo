/-
  特許の一覧の集計：公開年・出願人・IPC ごとの件数と、判定（必要／不要）の内訳。
-/
import Std.Data.HashMap
import Lean.Data.Json
import PatentLean.Text
import PatentLean.Data

namespace PatentLean.Stats
open Lean PatentLean PatentLean.Data

structure Count where
  key : String
  total : Nat
  keep : Nat
  exclude : Nat
  deriving Repr, Inhabited

/-- `keys p` が返す項目ごとに件数を数える（1 件の特許は同じ項目に 1 回だけ数える）。 -/
def tally (ps : List Patent) (keys : Patent → List String) : List Count := Id.run do
  let mut acc : Std.HashMap String (Nat × Nat × Nat) := {}
  for p in ps do
    for k in Text.dedup (keys p) do
      let (t, kp, ex) := acc.getD k (0, 0, 0)
      acc := acc.insert k (t + 1, kp + (if p.label == "keep" then 1 else 0),
                           ex + (if p.label == "exclude" then 1 else 0))
  let arr := acc.toArray.map fun (k, t, kp, ex) => { key := k, total := t, keep := kp, exclude := ex : Count }
  return (arr.qsort fun a b => a.total > b.total || (a.total == b.total && a.key < b.key)).toList

def applicants (p : Patent) : List String :=
  ((p.applicant.split fun c => c == ';' || c == '；' || c == '|' || c == '\n').toList.map
    fun s => Text.trim s.toString).filter (!·.isEmpty)

private def ipcCodes (p : Patent) : List String :=
  let c := codes "IPC" p.ipc
  if c.isEmpty then codes "FI" p.fi else c

def subclasses (p : Patent) : List String :=
  (ipcCodes p).filterMap fun c => if c.length ≥ 4 then some (c.take 4).toString else none

def mainGroups (p : Patent) : List String :=
  (ipcCodes p).filterMap fun c =>
    if c.toList.contains '/' then some ((c.splitOn "/").headD c) else none

def years (p : Patent) : List String := if p.year.isEmpty then [] else [p.year]

structure Summary where
  total : Nat
  keep : Nat
  exclude : Nat
  byYear : List Count
  byApplicant : List Count
  bySubclass : List Count
  byMainGroup : List Count
  /-- 上位の出願人ごとの年別件数。 -/
  cross : List (String × List (String × Nat))

def summarize (ps : List Patent) (top : Nat := 10) : Summary :=
  let byYear := (tally ps years).toArray.qsort (fun a b => a.key < b.key) |>.toList
  let byApp := tally ps applicants
  let cross := (byApp.take top).map fun a =>
    let mine := ps.filter fun p => (applicants p).contains a.key
    (a.key, byYear.map fun y => (y.key, (mine.filter (·.year == y.key)).length))
  { total := ps.length
    keep := (ps.filter (·.label == "keep")).length
    exclude := (ps.filter (·.label == "exclude")).length
    byYear := byYear
    byApplicant := byApp.take top
    bySubclass := (tally ps subclasses).take top
    byMainGroup := (tally ps mainGroups).take top
    cross := cross }

private def table (title : String) (rows : List Count) (labeled : Bool) : String := Id.run do
  if rows.isEmpty then return s!"■ {title}\n  （データなし）\n"
  let keyW := rows.foldl (fun m r => max m (Text.width r.key)) 4
  let maxV := rows.foldl (fun m r => max m r.total) 0
  let mut out := s!"■ {title}\n"
  for r in rows do
    let rate := if labeled && r.keep + r.exclude > 0 then
      s!"  必要 {r.keep} / 不要 {r.exclude}（必要率 {Text.percent r.keep (r.keep + r.exclude)}）" else ""
    out := out ++ s!"  {Text.padRight r.key keyW} {Text.padLeft (toString r.total) 5} {Text.padRight (Text.bar r.total maxV 24) 24}{rate}\n"
  return out

def render (s : Summary) : String := Id.run do
  let labeled := s.keep + s.exclude > 0
  let mut out := "■ 概要\n"
  out := out ++ s!"  件数 {s.total}（必要 {s.keep} / 不要 {s.exclude} / 未判定 {s.total - s.keep - s.exclude}）\n\n"
  out := out ++ table "公開年ごとの件数" s.byYear labeled ++ "\n"
  out := out ++ table s!"出願人（上位 {s.byApplicant.length}）" s.byApplicant labeled ++ "\n"
  out := out ++ table "IPC サブクラス（上位）" s.bySubclass labeled ++ "\n"
  out := out ++ table "IPC メイングループ（上位）" s.byMainGroup labeled ++ "\n"
  if !s.cross.isEmpty && !s.byYear.isEmpty then
    let keyW := s.cross.foldl (fun m (k, _) => max m (Text.width k)) 4
    out := out ++ "■ 出願人 × 公開年\n"
    out := out ++ s!"  {Text.padRight "" keyW}" ++ String.join (s.byYear.map fun y => s!" {y.key}") ++ "\n"
    for (k, cells) in s.cross do
      let line := String.join (cells.map fun (_, n) =>
        Text.padLeft (if n == 0 then "·" else toString n) 5)
      out := out ++ s!"  {Text.padRight k keyW}{line}\n"
    out := out ++ "\n"
  if labeled then
    out := out ++ "必要率は、判定済み（必要＋不要）のうち必要の割合です。取り込んだ一覧の中での値で、検索母集団全体の値ではありません。\n"
  return out

private def countJson (c : Count) : Json :=
  Json.mkObj [("key", c.key), ("total", c.total), ("keep", c.keep), ("exclude", c.exclude)]

def toJson (s : Summary) : Json :=
  Json.mkObj [
    ("total", s.total), ("keep", s.keep), ("exclude", s.exclude),
    ("by_year", Json.arr (s.byYear.map countJson).toArray),
    ("by_applicant", Json.arr (s.byApplicant.map countJson).toArray),
    ("by_ipc_subclass", Json.arr (s.bySubclass.map countJson).toArray),
    ("by_ipc_main_group", Json.arr (s.byMainGroup.map countJson).toArray),
    ("applicant_by_year", Json.arr (s.cross.map fun (k, cells) =>
      Json.mkObj [("applicant", k), ("years", Json.mkObj (cells.map fun (y, n) => (y, (n : Json))))]).toArray)]

end PatentLean.Stats
