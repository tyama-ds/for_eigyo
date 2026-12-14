import PatentLean

open PatentLean PatentLean.Logic PatentLean.Data

def usage : String := "patent-lean — Lean 4 で特許を分析する

使い方
  patent-lean query check   <式>                      式の点検（矛盾・外しても変わらない条件）
  patent-lean query compare <式A> <式B> [--data F]    2 つの式の関係（同値・広い・狭い）
  patent-lean query atlas   <project.json>            Patent Atlas の保存式を点検・採点・版どうしで比較
  patent-lean claims parse  <請求項.txt> [--json]     請求項の引用関係・構成要件・形式の点検
  patent-lean claims check  <請求項> --against <対象.txt>...   クレームチャート（新規性・侵害の一次確認）
                            [--overrides 上書き.json]  構成要件の「あり／なし」を人の判断で上書き
                            [--json]                   編集できるチャートを書き出す（上書きの下書き）
  patent-lean claims screen <請求項> --data F [--claim N]      特許一覧から近い文献を探す
  patent-lean spec  <明細書.txt>                      明細書全文の分析（サポート・符号・記載項目）
  patent-lean stats <F> [--json]                      件数の集計（年・出願人・IPC・判定）

共通
  F は Patent Atlas の書き出し（プロジェクト JSON・判定 CSV）か、一般の特許 CSV（UTF-8）
  <式> は文字列。@ファイル名 と書くとファイルから読む
  <請求項> は .txt（【請求項1】…）か、claims parse --json で作った .json
  --top N         表示する件数（既定 10）
  --threshold N   構成要件の語のうち何％が見つかれば「あり」とするか（既定 100）
  --out FILE      結果を UTF-8 のファイルに書く

例
  patent-lean query compare 'TEXT=\"全固体電池\" AND IPC=\"H01M10/0562\"' 'TEXT=\"電池\"'
  patent-lean query atlas patent-atlas-project.json
  patent-lean claims check examples/claims.txt --against examples/prior-art-1.txt
  patent-lean spec examples/spec.txt
  patent-lean stats patent-labels.csv --top 5
"

structure Args where
  pos : List String := []
  against : List String := []
  data : Option String := none
  out : Option String := none
  top : Nat := 10
  threshold : Nat := 100
  claim : Option Nat := none
  overrides : Option String := none
  json : Bool := false

def parseArgs (args : List String) : Except String Args := do
  let mut a : Args := {}
  let mut rest := args
  let mut mode := ""
  while !rest.isEmpty do
    let x := rest.head!
    rest := rest.tail!
    let needValue := fun (name : String) (rest : List String) =>
      match rest with
      | v :: _ => pure v
      | [] => throw s!"{name} の後に値が必要です。"
    if x == "--against" then mode := "against"
    else if x == "--json" then a := { a with json := true }; mode := ""
    else if x == "--data" || x == "--atlas" || x == "--csv" then
      let v ← needValue x rest
      rest := rest.tail!
      a := { a with data := some v }
      mode := ""
    else if x == "--overrides" then
      let v ← needValue x rest
      rest := rest.tail!
      a := { a with overrides := some v }
      mode := ""
    else if x == "--out" then
      let v ← needValue x rest
      rest := rest.tail!
      a := { a with out := some v }
      mode := ""
    else if x == "--top" || x == "--threshold" || x == "--claim" then
      let v ← needValue x rest
      rest := rest.tail!
      match v.toNat? with
      | none => throw s!"{x} には数を指定してください（{v}）。"
      | some n =>
        if x == "--top" then a := { a with top := n }
        else if x == "--threshold" then
          if n > 100 then throw "--threshold は 0〜100 で指定してください。"
          a := { a with threshold := n }
        else a := { a with claim := some n }
      mode := ""
    else if x.startsWith "--" then throw s!"未対応のオプションです：{x}"
    else if mode == "against" then a := { a with against := a.against ++ [x] }
    else a := { a with pos := a.pos ++ [x] }
  return a

def readText (path : String) : IO String := do
  let bytes ← try IO.FS.readBinFile path catch _ => throw (IO.userError s!"ファイルを読めません：{path}")
  match String.fromUTF8? bytes with
  | some s => pure s
  | none => throw (IO.userError s!"{path} は UTF-8 ではありません。UTF-8 で保存し直してください（Shift-JIS は未対応）。")

def liftE {α : Type} (e : Except String α) : IO α :=
  match e with
  | .ok a => pure a
  | .error m => throw (IO.userError m)

def readExpr (arg : String) : IO Expr := do
  let text ← if arg.startsWith "@" then readText (arg.drop 1).toString else pure arg
  match Query.parse text with
  | .ok e => pure e
  | .error m => throw (IO.userError s!"式を読めません：{m}\n  {Text.trim text}")

def isJson (path : String) : Bool := path.toLower.endsWith ".json"

/-- 特許の一覧を読む（Patent Atlas のプロジェクト JSON か CSV）。 -/
def readPatents (path : String) : IO (List Patent) := do
  let text ← readText path
  if isJson path then
    let proj ← liftE (projectOfJson text)
    pure proj.patents
  else liftE (patentsOfCsv text)

def readClaims (path : String) : IO (List Claims.Claim) := do
  let text ← readText path
  if isJson path then liftE (Render.claimsOfJson text) else pure (ClaimText.parse text)

def run (args : List String) : IO String := do
  match args with
  | "query" :: "check" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [x] =>
      let e ← readExpr x
      pure (Render.inspectReport (Query.inspect e) ++ "\n" ++ Render.note ++ "\n")
    | _ => throw (IO.userError "query check <式> の形で指定してください。")
  | "query" :: "compare" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [x, y] =>
      let ea ← readExpr x
      let eb ← readExpr y
      let ps ← match a.data with
        | some f => some <$> readPatents f
        | none => pure none
      pure (Render.compareReport ea eb ps ++ "\n" ++ Render.note ++ "\n")
    | _ => throw (IO.userError "query compare <式A> <式B> の形で指定してください。")
  | "query" :: "atlas" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [f] =>
      let proj ← liftE (projectOfJson (← readText f))
      pure (Render.atlasReport proj ++ Render.note ++ "\n")
    | _ => throw (IO.userError "query atlas <project.json> の形で指定してください。")
  | "claims" :: "parse" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [f] =>
      let cs ← readClaims f
      if a.json then pure ((Render.claimsJson cs).pretty ++ "\n")
      else pure (Render.claimsReport cs ++ "\n" ++ Render.note ++ "\n")
    | _ => throw (IO.userError "claims parse <請求項.txt> の形で指定してください。")
  | "claims" :: "check" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [f] =>
      if a.against.isEmpty then throw (IO.userError "--against <対象.txt> を 1 つ以上指定してください。")
      let cs ← readClaims f
      if cs.isEmpty then throw (IO.userError "請求項が見つかりません。")
      let ovs ← match a.overrides with
        | some p => liftE (Render.overridesOfJson (← readText p))
        | none => pure []
      let unknown := ClaimText.unknownOverrides cs ovs
      if !unknown.isEmpty then
        throw (IO.userError s!"上書きが指す構成要件がありません：{"、".intercalate (unknown.map (·.id))}（claims parse で番号を確かめてください）")
      let mut charts : List (String × List ClaimText.ClaimResult) := []
      for t in a.against do
        let mine := ovs.filter (Render.overrideApplies t)
        charts := charts ++ [(t, ClaimText.chart cs (← readText t) a.threshold mine)]
      if a.json then pure (Render.chartJson a.threshold charts)
      else
        let used := ovs.filter fun o => a.against.any (Render.overrideApplies · o)
        let unused := ovs.filter fun o => !(a.against.any (Render.overrideApplies · o))
        let head := if ovs.isEmpty then "" else s!"・人の判断 {used.length} 件を反映"
        let mut out := s!"クレームチャート（語の一致率 {a.threshold}% 以上で「あり」{head}）\n\n"
        for (t, rs) in charts do
          out := out ++ Render.chartReport t rs ++ "\n"
        if !unused.isEmpty then
          out := out ++ s!"△ 今回の対象に当てはまらない上書きが {unused.length} 件あります（対象：{"、".intercalate (Text.dedup (unused.map (·.target)))}）。\n\n"
        pure (out ++ Render.note ++ "\n")
    | _ => throw (IO.userError "claims check <請求項> --against <対象.txt>... の形で指定してください。")
  | "claims" :: "screen" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos, a.data with
    | [f], some d =>
      let cs ← readClaims f
      let ps ← readPatents d
      let targets : List Nat := match a.claim with
        | some n => [n]
        | none => (cs.filter fun (c : Claims.Claim) => c.parents.isEmpty).map fun c => c.num
      if targets.isEmpty then throw (IO.userError "請求項が見つかりません。")
      let out := "\n".intercalate (targets.map fun n => Render.screenReport cs n ps a.top a.threshold)
      pure (out ++ "\n" ++ Render.note ++ "\n")
    | _, _ => throw (IO.userError "claims screen <請求項> --data <project.json か CSV> の形で指定してください。")
  | "spec" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [f] => pure (Render.specReport (Spec.analyze (← readText f)) ++ "\n" ++ Render.note ++ "\n")
    | _ => throw (IO.userError "spec <明細書.txt> の形で指定してください。")
  | "stats" :: rest =>
    let a ← liftE (parseArgs rest)
    match a.pos with
    | [f] =>
      let ps ← readPatents f
      let s := Stats.summarize ps a.top
      if a.json then pure ((Stats.toJson s).pretty ++ "\n") else pure (Stats.render s)
    | _ => throw (IO.userError "stats <project.json か CSV> の形で指定してください。")
  | _ => pure usage

def outPath (args : List String) : Option String :=
  match args with
  | "--out" :: v :: _ => some v
  | _ :: rest => outPath rest
  | [] => none

def main (args : List String) : IO UInt32 := do
  try
    let text ← run args
    match outPath args with
    | some f =>
      IO.FS.writeFile f text
      IO.println s!"{f} に書き出しました。"
    | none => IO.print text
    return 0
  catch e =>
    IO.eprintln s!"エラー：{e}"
    return 1
