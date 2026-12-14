import PatentLean

open PatentLean PatentLean.Logic PatentLean.Logic.Expr PatentLean.Claims PatentLean.Data

def parseQ (s : String) : Expr :=
  match Query.parse s with
  | .ok e => e
  | .error _ => .const false

def relName (a b : String) : String :=
  let ea := parseQ a
  let eb := parseQ b
  match Query.compare (Query.hypExpr (Query.hypFor [ea, eb])) ea eb with
  | .equivalent => "equivalent"
  | .narrower _ => "narrower"
  | .broader _ => "broader"
  | .incomparable _ _ => "incomparable"
  | .unknown => "unknown"

def claimsText : String :=
  "【請求項１】\n正極と、\n負極と、\n前記正極と前記負極との間の固体電解質層と、を備える、全固体電池。\n" ++
  "【請求項２】\n前記固体電解質層が硫化物を含む、請求項１に記載の全固体電池。\n" ++
  "【請求項３】\n接合層をさらに備える、請求項１又は２に記載の全固体電池。\n" ++
  "【請求項４】\n前記被覆層がニオブを含む、請求項２から請求項３のいずれかに記載の全固体電池。\n" ++
  "【請求項５】\n請求項１〜４のいずれか一項に記載の全固体電池を備える、車両。\n"

def projectJson : String := "{\"keywords\": \"電池\", \"patents\": [
  {\"id\": \"P1\", \"title\": \"全固体電池\", \"abstract\": \"硫化物固体電解質を用いる。\", \"ipc\": \"H01M10/0562\", \"year\": \"2021\", \"label\": \"keep\", \"applicant\": \"甲社\"},
  {\"id\": \"P2\", \"title\": \"液系電池の冷却\", \"abstract\": \"冷却水路。\", \"ipc\": \"H01M 10/052; H01M10/60\", \"year\": \"2022\", \"label\": \"exclude\", \"applicant\": \"乙社;甲社\"},
  {\"id\": \"P3\", \"title\": \"画像認識\", \"abstract\": \"カメラ。\", \"ipc\": \"G06V10/00\", \"fterm\": \"5H029AJ06 5H029AK03\", \"year\": 2022, \"label\": null, \"applicant\": \"丙社\"}],
 \"queries\": [
  {\"id\": \"q1\", \"version\": 1, \"type\": \"初案\", \"keywords\": [\"電池\"], \"classifications\": [{\"kind\": \"IPC\", \"code\": \"H01M10/00\"}], \"include_terms\": [], \"exclude_terms\": []},
  {\"id\": \"q2\", \"version\": 2, \"type\": \"改善案\", \"keywords\": [\"電池\"], \"classifications\": [{\"kind\": \"IPC\", \"code\": \"H01M10/00\"}], \"include_terms\": [\"固体電解質\"], \"exclude_terms\": [\"冷却\"]},
  {\"id\": \"q3\", \"version\": 3, \"type\": \"観点\", \"boolean_tree\": {\"op\": \"not\", \"children\": [
     {\"op\": \"or\", \"children\": [{\"op\": \"text\", \"value\": \"電池\"}, {\"op\": \"class\", \"system\": \"F-term\", \"value\": \"5H029\"}]},
     {\"op\": \"text\", \"value\": \"冷却\"}]}}]}"

def csvText : String :=
  "﻿公報番号,発明の名称,要約,出願人,IPC,公開日,判定\n" ++
  "JP-1,\"電池, 全固体\",\"改行を\n含む要約\",甲社,H01M10/0562,2021/04/01,必要\n" ++
  "JP-2,センサ,\"引用符\"\"入り\"\"\",乙社,G01N27/00,2022-05-01,不要\n"

def checks : IO (List (String × Bool)) := do
  let cs := ClaimText.parse claimsText
  let parents := cs.map (·.parents)
  let chartA := ClaimText.chart cs "正極と負極と固体電解質層を備える全固体電池。固体電解質層は酸化物である。接合層を有する。"
  let satA := (chartA.filter (·.satisfied)).map (·.claim.num)
  let chartB := ClaimText.chart cs "正極と負極を備える電池。接合層を有する。"
  let satB := (chartB.filter (·.satisfied)).map (·.claim.num)
  let ante := (ClaimText.antecedentIssues cs).map (·.claim)
  let proj := projectOfJson projectJson
  let (ps, qs) := match proj with
    | .ok p => (p.patents, p.queries)
    | .error _ => ([], [])
  let qexpr := fun (i : Nat) => match qs[i]? with
    | some q => (match q.expr with | .ok e => e | .error _ => .const false)
    | none => .const false
  let hitIds := fun (e : Expr) => (hits ps e).map (·.id)
  let csv := patentsOfCsv csvText
  let rows := match csv with | .ok r => r | .error _ => []
  let spec := Spec.analyze (← IO.FS.readFile "examples/spec.txt")
  let exClaims := ClaimText.parse (← IO.FS.readFile "examples/claims.txt")
  let exProj := projectOfJson (← IO.FS.readFile "examples/patent-atlas-project.json")
  let exLabels := patentsOfCsv (← IO.FS.readFile "examples/patent-labels.csv")
  let exOverrides ← IO.FS.readFile "examples/overrides.json"
  let stats := Stats.summarize ps
  -- 人の判断による上書き
  let target2 := "正極と負極と固体電解質層を備える全固体電池。固体電解質層は酸化物である。接合層を有する。"
  let satWith := fun (ovs : List ClaimText.Override) =>
    ((ClaimText.chart cs target2 100 ovs).filter (·.satisfied)).map (·.claim.num)
  let ovJson := "{\"overrides\": [{\"target\": \"docs/a.txt\", \"id\": \"2-1\", \"judgment\": \"あり\", \"note\": \"段落12\"}, " ++
    "{\"id\": \"１－２\", \"judgment\": false}, {\"id\": \"3-1\", \"judgment\": null}]}"
  let ovs := match Render.overridesOfJson ovJson with | .ok o => o | .error _ => []
  let twin := ClaimText.parse "【請求項1】部材Aを備える、装置。【請求項2】部材Aを備える、装置。"
  let twinSat := ((ClaimText.chart twin "部材Aを備える装置" 100 [{ claim := 2, index := 1, value := false }]).filter (·.satisfied)).map (·.claim.num)
  let exported := Render.chartJson 100 [("a.txt", ClaimText.chart cs target2 100 [{ claim := 2, index := 1, value := true, note := "根拠 \"A\"" }])]
  let reread := match Render.overridesOfJson exported with | .ok o => o | .error _ => []
  let counter := match checkImplies (.const true) (parseQ "A OR B") (parseQ "A AND B") with
    | .counter w => some w
    | _ => none
  return [
    -- 検索式：読み取り
    ("式の読み取りと表示が往復する",
      Query.render (parseQ "(TEXT=\"全固体電池\" OR 固体電解質) AND IPC=H01M10/0562 NOT 液系")
        == "(TEXT=\"全固体電池\" OR TEXT=\"固体電解質\") AND IPC=\"H01M10/0562\" AND NOT TEXT=\"液系\""),
    ("全角の括弧と記号を読める", Query.render (parseQ "（Ａ ＯＲ Ｂ）AND IPC＝Ｈ０１Ｍ") == "(TEXT=\"a\" OR TEXT=\"b\") AND IPC=\"H01M\""),
    ("閉じていない括弧はエラー", (Query.parse "(A AND B").toOption.isNone),
    ("演算子の抜けはエラー", (Query.parse "A B").toOption.isNone),
    ("Patent Atlas の表記を読める",
      (Query.parse "(TEXT=\"全固体電池\" AND TEXT=\"固体電解質\")\nAND (IPC=\"H01M10/0562\" OR F-TERM=\"5H029AJ06\") NOT (TEXT=\"液系電池\")").toOption.isSome),
    -- 検索式：関係
    ("分配則は同値", relName "A AND (B OR C)" "(A AND B) OR (A AND C)" == "equivalent"),
    ("ド・モルガンは同値", relName "NOT (A OR B)" "NOT A AND NOT B" == "equivalent"),
    ("AND は OR より狭い", relName "A AND B" "A OR B" == "narrower"),
    ("条件を足すと狭くなる", relName "A AND B AND C" "A AND B" == "narrower"),
    ("OR に足すと広くなる", relName "A OR B OR C" "A OR B" == "broader"),
    ("無関係な式は比較不能", relName "A AND B" "A AND C" == "incomparable"),
    ("語の包含を前提に使う", relName "全固体電池" "電池" == "narrower"),
    ("上位の IPC は下位を含む", relName "IPC=H01M10/0562" "IPC=H01M" == "narrower"),
    ("メイングループは下位を含む", relName "IPC=H01M10/0562" "IPC=H01M10/00" == "narrower"),
    ("別のグループは含まない", relName "IPC=H01M10/0562" "IPC=H01M4/00" == "incomparable"),
    ("F ターム の前方一致", relName "F-TERM=5H029AJ06" "FT=5H029" == "narrower"),
    ("反例は実際に式を偽にする",
      match counter with
      | some w => (impliesExpr (.const true) (parseQ "A OR B") (parseQ "A AND B")).eval (assignOf w) == false
      | none => false),
    -- 検索式：点検
    ("必須語を含む除外語は矛盾", (Query.inspect (parseQ "全固体電池 NOT 電池")).neverHits),
    ("A AND NOT A は矛盾", (Query.inspect (parseQ "A AND NOT A")).neverHits),
    ("A OR NOT A は常に当たる", (Query.inspect (parseQ "A OR NOT A")).alwaysHits),
    ("重複した条件は冗長", (Query.inspect (parseQ "A AND B AND A")).redundant.length == 2),
    ("広い語と OR した狭い語は冗長",
      ((Query.inspect (parseQ "(全固体電池 OR 電池) AND 固体電解質")).redundant.map Query.render) == ["TEXT=\"全固体電池\""]),
    ("ふつうの式に指摘はない",
      let r := Query.inspect (parseQ "A AND (B OR C) NOT D"); !r.neverHits && !r.alwaysHits && r.redundant.isEmpty),
    -- 請求項
    ("請求項を 5 項読む", cs.length == 5),
    ("引用関係（又は・から・〜）", parents == [[], [1], [1, 2], [2, 3], [1, 2, 3, 4]]),
    ("構成要件に分ける", (cs.headD default).elements.length == 4),
    ("多項従属は択一：請求項1 と接合層があれば請求項3 を充足", satA == [1, 3]),
    ("独立項が非充足なら従属項も非充足", satB == []),
    ("先行詞のない「前記」を指摘", ante == [4]),
    ("後ろの請求項の引用を指摘",
      (ClaimText.referenceIssues (ClaimText.parse "【請求項1】請求項2に記載の装置。【請求項2】部材を備える装置。")).length == 1),
    ("行頭の「請求項N」でも分けられる",
      (ClaimText.parse "請求項1 部材Aと、部材Bと、を備える装置。\n請求項2 前記部材Aが金属である、請求項1に記載の装置。").map (·.parents) == [[], [1]]),
    ("展開した請求項との一致（手続きと基準）",
      let has := fun (e : String) => Text.contains e "正極" || Text.contains e "接合層"
      cs.all fun c => lookupOk (judgeAll has cs) c.num == satAlts has (altsOf (expandAll cs) c.num)),
    ("サンプルの請求項", exClaims.length == 5 && (ClaimText.antecedentIssues exClaims).length == 1),
    -- 人の判断による上書き
    ("上書きなしは自動判定のまま", satWith [] == [1, 3]),
    ("「あり」への上書きで従属項が充足に変わる", satWith [{ claim := 2, index := 1, value := true }] == [1, 2, 3]),
    ("「なし」への上書きは従属項にも及ぶ", satWith [{ claim := 1, index := 2, value := false }] == []),
    ("択一の片方が残れば従属項は充足のまま",
      satWith [{ claim := 2, index := 1, value := true }, { claim := 5, index := 1, value := true }] == [1, 2, 3, 5]),
    ("上書きで変わった請求項が分かる",
      ((ClaimText.chart cs target2 100 [{ claim := 1, index := 2, value := false }]).filter
        fun r => r.satisfied != r.autoSatisfied).map (·.claim.num) == [1, 3]),
    ("同じ文の構成要件でも請求項ごとに別々に上書きできる", twinSat == [1]),
    ("上書きの JSON を読む（全角の番号・true/false・null は読み飛ばす）",
      ovs.map (fun o => (o.target, o.claim, o.index, o.value)) == [("docs/a.txt", 2, 1, true), ("", 1, 2, false)]),
    ("上書きの対象はファイル名でも合う",
      ovs.map (Render.overrideApplies "x/a.txt") == [true, true] && ovs.map (Render.overrideApplies "b.txt") == [false, true]),
    ("読めない判断はエラー", (Render.overridesOfJson "{\"overrides\": [{\"id\": \"1-1\", \"judgment\": \"たぶん\"}]}").toOption.isNone),
    ("読めない番号はエラー", (Render.overridesOfJson "{\"overrides\": [{\"id\": \"1\", \"judgment\": \"あり\"}]}").toOption.isNone),
    ("存在しない構成要件への上書きを見つける",
      (ClaimText.unknownOverrides cs [{ claim := 9, index := 1, value := true }, { claim := 1, index := 9, value := true },
        { claim := 1, index := 1, value := true }]).map (·.id) == ["9-1", "1-9"]),
    ("構成要件の文が変わった上書きに気づく",
      ((ClaimText.chart cs target2 100 [{ claim := 1, index := 1, value := true, text := "古い文" }]).flatMap
        fun r => r.elements.filter (·.stale)).map (·.id) == ["1-1"]),
    ("書き出したチャートを読み戻せる",
      reread.map (fun o => (o.target, o.id, o.value, o.note)) == [("a.txt", "2-1", true, "根拠 \"A\"")]),
    ("サンプルの上書き",
      match Render.overridesOfJson exOverrides with | .ok o => o.length == 2 | .error _ => false),
    -- 語の取り出し
    ("語：指示語と接続の漢字を外す", Text.terms "前記正極及び当該負極を備える" == ["正極", "負極"]),
    ("語：動詞の語幹を外す", Text.terms "電池モジュールを複数備える" == ["電池モジュール"]),
    ("語：単位は語にしない", Text.terms "厚さが10nm以上の被覆層" == ["被覆層"]),
    ("部分一致は全角・大文字を区別しない", Text.contains "ＬｉＰＯＮ膜" "lipon"),
    -- 全文
    ("全文：本文に無い請求項の語", ((spec.support.filter (·.count == 0)).map (·.term)) == ["ニオブ酸リチウム", "被覆層"]),
    ("全文：符号の食い違いを 3 件", spec.signIssues.length == 3),
    ("全文：数量を符号と取り違えない", !(spec.signs.any fun s => s.name == "平均粒子径" || s.name == "温度" || s.name == "圧力")),
    ("全文：記載項目がそろう", spec.missingSections.isEmpty),
    ("全文：実施例と比較例の数", spec.examples == 2 && spec.comparatives == 1),
    ("全文：課題と効果に共通の語", spec.sharedTerms.contains "接触抵抗"),
    ("全文：記載項目の欠け", (Spec.analyze "【技術分野】\n【0001】電池に関する。").missingSections.length == 5),
    -- データ
    ("JSON：特許を読む", ps.length == 3 && (ps.map (·.label)) == ["keep", "exclude", ""]),
    ("JSON：保存式を読む", qs.length == 3 && qs.all fun q => q.expr.toOption.isSome),
    ("保存式 v1 の一致", hitIds (qexpr 0) == ["P1", "P2"]),
    ("保存式 v2 の一致（追加語と除外語）", hitIds (qexpr 1) == ["P1"]),
    ("boolean_tree の not は 2 項", hitIds (qexpr 2) == ["P1", "P3"]),
    ("v2 は v1 より狭い",
      match Query.compare (Query.hypExpr (Query.hypFor [qexpr 1, qexpr 0])) (qexpr 1) (qexpr 0) with
      | .narrower _ => true
      | _ => false),
    ("分類の欄の空白と複数コード", sat (ps[1]?.getD {}) (Query.mkAtom "IPC" "H01M10/60")),
    ("CSV：BOM・引用符・改行", rows.length == 2 && (rows.map (·.title)) == ["電池, 全固体", "センサ"]),
    ("CSV：年と判定", (rows.map (·.year)) == ["2021", "2022"] && (rows.map (·.label)) == ["keep", "exclude"]),
    ("CSV：見出しが無ければエラー", (patentsOfCsv "a,b\n1,2\n").toOption.isNone),
    ("サンプルのプロジェクト", match exProj with | .ok p => p.patents.length == 72 && p.queries.length == 3 | .error _ => false),
    ("サンプルの判定 CSV", match exLabels with | .ok r => r.length == 72 && (r.filter (·.label == "keep")).length == 16 | .error _ => false),
    -- 集計
    ("集計：件数と判定", stats.total == 3 && stats.keep == 1 && stats.exclude == 1),
    ("集計：出願人を分けて数える", (stats.byApplicant.headD default).key == "甲社" && (stats.byApplicant.headD default).total == 2),
    ("集計：IPC サブクラス", (stats.bySubclass.headD default).key == "H01M" && (stats.bySubclass.headD default).total == 2),
    ("集計：公開年は昇順", (stats.byYear.map (·.key)) == ["2021", "2022"])
  ]

def main : IO UInt32 := do
  let results ← checks
  let failed := results.filter (!·.2)
  for (name, ok) in results do
    IO.println s!"{if ok then "ok  " else "FAIL"} {name}"
  IO.println s!"\n{results.length - failed.length} / {results.length} 件が通りました。"
  return if failed.isEmpty then 0 else 1
