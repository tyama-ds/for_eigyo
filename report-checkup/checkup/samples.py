"""サンプル文書と、Office 文書（DOCX / XLSX / PPTX）・PDF の最小生成器。

「サンプルを読み込む」ボタンとテストで使う。生成する DOCX / XLSX は Word / Excel で開ける
最小構成。PPTX と PDF はテスト用（抽出器の検証用の最小構成）。
"""
from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PR = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            # 日時を固定する（毎回同じバイト列にして、サンプルの再読み込みで重複登録しない）
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, text)
    return buf.getvalue()


def make_docx(title: str, blocks: list) -> bytes:
    """blocks: ("h1"|"h2"|"p"|"li", テキスト) または ("table", [[セル…]…])。"""
    body = []
    for kind, content in blocks:
        if kind == "table":
            rows = "".join(
                "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{escape(str(c))}</w:t></w:r></w:p></w:tc>"
                                   for c in row) + "</w:tr>" for row in content)
            body.append(f"<w:tbl><w:tblPr><w:tblStyle w:val=\"TableGrid\"/></w:tblPr>{rows}</w:tbl>")
            continue
        ppr = ""
        if kind in ("h1", "h2"):
            ppr = f"<w:pPr><w:pStyle w:val=\"{1 if kind == 'h1' else 2}\"/></w:pPr>"
        elif kind == "li":
            ppr = "<w:pPr><w:numPr><w:ilvl w:val=\"0\"/><w:numId w:val=\"1\"/></w:numPr></w:pPr>"
        body.append(f"<w:p>{ppr}<w:r><w:t xml:space=\"preserve\">{escape(content)}</w:t></w:r></w:p>")
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:document xmlns:w="{_W}"><w:body>{"".join(body)}</w:body></w:document>')
    # 日本語版 Word と同じく、見出しのスタイル ID は "1" "2"（名前が heading 1/2）
    styles = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{_W}">'
              '<w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/>'
              '<w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
              '<w:style w:type="paragraph" w:styleId="2"><w:name w:val="heading 2"/>'
              '<w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
              '</w:styles>')
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:title>{escape(title)}</dc:title></cp:coreProperties>')
    return _zip({
        "[Content_Types].xml": (
            f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{_CT}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>'),
        "word/_rels/document.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'),
        "word/document.xml": document,
        "word/styles.xml": styles,
        "docProps/core.xml": core,
    })


def make_xlsx(sheets: dict[str, list[list]]) -> bytes:
    """sheets: {シート名: [[セル…]…]}（文字列は inlineStr、数値は数値セル）。"""
    files: dict[str, str] = {}
    sheet_entries, rels, overrides = [], [], []
    for i, (name, rows) in enumerate(sheets.items(), 1):
        xml_rows = []
        for r, row in enumerate(rows, 1):
            cells = []
            for c, val in enumerate(row):
                ref = f"{chr(65 + c)}{r}"
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                elif val not in (None, ""):
                    cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>')
            xml_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
        files[f"xl/worksheets/sheet{i}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_S}"><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
        sheet_entries.append(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
        overrides.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    files["xl/workbook.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_S}" xmlns:r="{_R}"><sheets>{"".join(sheet_entries)}</sheets></workbook>')
    files["xl/_rels/workbook.xml.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">{"".join(rels)}</Relationships>')
    files["_rels/.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')
    files["[Content_Types].xml"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{_CT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f'{"".join(overrides)}</Types>')
    return _zip(files)


def make_pptx(slides: list[tuple[str, list[str], str]]) -> bytes:
    """テスト用の最小 PPTX（抽出器が読む部分だけ）。slides: (タイトル, 本文行, ノート)。"""
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    files: dict[str, str] = {}
    ids, rels = [], []
    # 表示順とファイル名の順をわざと逆にして、presentation.xml の順序に従うことを確かめられるようにする
    for order, (title, lines, notes) in enumerate(slides, 1):
        num = len(slides) - order + 1
        def sp(text, ph=""):
            phx = f'<p:nvSpPr><p:cNvPr id="1" name="t"/><p:cNvSpPr/><p:nvPr>{ph}</p:nvPr></p:nvSpPr>'
            paras = "".join(f"<a:p><a:r><a:t>{escape(t)}</a:t></a:r></a:p>" for t in text)
            return f"<p:sp>{phx}<p:txBody>{paras}</p:txBody></p:sp>"
        tree = sp([title], '<p:ph type="title"/>') + sp(lines)
        files[f"ppt/slides/slide{num}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:a="{a}" xmlns:p="{p}" xmlns:r="{_R}">'
            f'<p:cSld><p:spTree>{tree}</p:spTree></p:cSld></p:sld>')
        if notes:
            files[f"ppt/notesSlides/notesSlide{num}.xml"] = (
                f'<?xml version="1.0" encoding="UTF-8"?><p:notes xmlns:a="{a}" xmlns:p="{p}">'
                f'<p:cSld><p:spTree>{sp([notes])}</p:spTree></p:cSld></p:notes>')
            files[f"ppt/slides/_rels/slide{num}.xml.rels"] = (
                f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
                f'Target="../notesSlides/notesSlide{num}.xml"/></Relationships>')
        ids.append(f'<p:sldId id="{255 + order}" r:id="rId{order}"/>')
        rels.append(f'<Relationship Id="rId{order}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{num}.xml"/>')
    files["ppt/presentation.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><p:presentation xmlns:p="{p}" xmlns:r="{_R}">'
        f'<p:sldIdLst>{"".join(ids)}</p:sldIdLst></p:presentation>')
    files["ppt/_rels/presentation.xml.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">{"".join(rels)}</Relationships>')
    return _zip(files)


def make_pdf(pages: list[str]) -> bytes:
    """テスト用の最小 PDF（ASCII テキスト・Helvetica）。"""
    objs: list[bytes] = []
    kids = []
    n_pages = len(pages)
    # 1: catalog, 2: pages, 3: font, 4..: page/content のペア
    for i, text in enumerate(pages):
        page_no, content_no = 4 + i * 2, 5 + i * 2
        kids.append(f"{page_no} 0 R")
        lines = text.split("\n")
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
        for ln in lines:
            safe = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({safe}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objs.append((page_no, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                              f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_no} 0 R >>".encode()))
        objs.append((content_no, b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                     + stream + b"\nendstream"))
    objs.insert(0, (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"))
    objs.insert(0, (2, f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {n_pages} >>".encode()))
    objs.insert(0, (1, b"<< /Type /Catalog /Pages 2 0 R >>"))
    objs.sort()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = {}
    for num, body in objs:
        offsets[num] = out.tell()
        out.write(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    total = len(objs) + 1
    out.write(f"xref\n0 {total}\n0000000000 65535 f \n".encode())
    for num in range(1, total):
        out.write(f"{offsets[num]:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


# ---------------------------------------------------------------- サンプル文書

COMPANY_MD = """# 青嶺製作所 会社概要

青嶺製作所は 1987 年に長野県松本市で創業した産業機器メーカーである。代表取締役社長は早瀬凛。
従業員は約 420 名で、本社工場のほかに仙台工場と大阪営業所を持つ。

## 事業
祖業のプレス加工部品事業と、2015 年に立ち上げた産業用センサー事業の 2 本柱。
センサー事業は「SkyEdge」ブランドで展開し、売上の約 4 割を占める。主力製品は SkyEdge S-2。

## 技術と体制
センサー事業の立ち上げを主導したのは CTO の柏木周平。無線給電技術 AirFeed を中核に据えた。
品質マネジメントは ISO 9001 の認証を 2004 年に取得しており、品質保証部が維持・運用を担う。

## 主要取引先
制御盤大手の北浜電機、食品機械のむつみ食品機械。北浜電機とは 2021 年に資本業務提携を結んだ。
"""

MINUTES_MD = """# 第 42 回 品質会議 議事録（2026 年 9 月）

出席: 品質保証部（部長 柏木周平 ほか 4 名）、仙台工場 製造課、営業部

## 1. 北浜電機からのクレーム
SkyEdge S-2 の筐体固定ネジの緩みについて、北浜電機から 8 月に 3 件の指摘を受けた。
原因は仙台工場の熱処理炉の温度ばらつきで、ネジの硬度が規格下限を下回っていた。
対策として熱処理炉の温度センサーを 9 月 10 日に交換し、全ロットの硬度検査を 10 月末まで実施する。

## 2. ISO 9001 サーベイランス審査
11 月 18〜19 日に実施予定。品質保証部が是正処置記録を 10 月末までに整備する。
熱処理炉の件は是正処置の事例として報告する。

## 3. 決定事項
- 熱処理炉の温度記録を毎日品質保証部へ共有する（担当: 仙台工場 製造課）
- 北浜電機への最終報告書は 10 月 15 日までに提出（担当: 営業部）
"""




# ---------------------------------------------------------------- Report Checkup のサンプル

SAMPLE_NOTE = "このサンプルは架空の内容です（会社名・数値・出典は実在しません）。"


def sample_report(base: str = "https://www.kyodo-robot-kyokai.example") -> tuple[str, bytes]:
    """誤りを仕込んだ調査報告書（PPTX・架空）。base は出典の URL の頭（テストでは手元のサーバーにする）。

    仕込んだ誤り: 増加率の計算違い（p.2）・表の合計の違い（p.3）・要旨と本文の食い違い（p.1 と p.2）・
    出典と違う値（p.4 の [2]）・文献一覧に無い番号（p.4 の [5]）・実在しない DOI（[3]）。
    """
    slides = [
        ("要旨", [
            "2024年度の国内出荷台数は12,400台である。",
            "市場規模は2024年度に860億円となった。",
            "導入企業の平均の投資回収期間は2.8年である。",
            SAMPLE_NOTE,
        ], ""),
        ("市場規模の推移", [
            "国内の協働ロボットの市場規模は2024年度に820億円となった。",
            "市場規模は2022年度の640億円から2024年度の820億円に35%増加した。",
            "国内出荷台数は2023年度の10,000台から2024年度の12,400台へ24%増えた[1]。",
        ], ""),
        ("メーカー別の出荷台数（2024年度）", [
            "メーカー | 出荷台数",
            "北浜ロボティクス | 5,200",
            "青嶺製作所 | 3,900",
            "むつみ機械 | 2,100",
            "その他 | 1,200",
            "合計 | 12,900",
        ], ""),
        ("導入の効果と課題", [
            "導入企業の平均の投資回収期間は2.8年である[2]。",
            "協働ロボットの安全の技術仕様は2016年に発行された[3]。",
            "中小企業の導入率は2024年に18%に達した[5]。",
            "国内の導入事業所は2024年度末に9,300か所である。",
            "人手不足を背景に、導入は今後も進むと考えられる。",
        ], ""),
        ("参考文献", [
            f"[1] 協働ロボット協会「協働ロボット出荷統計 2024」 {base}/stats-2024.html",
            f"[2] 青嶺総合研究所「協働ロボット導入効果調査」 {base}/files/roi-report.docx",
            "[3] Hayase, R. \"Safety requirements for collaborative robots\", 2016. doi:10.99999/rc.sample.0001",
            f"[4] 北浜経済研究所「製造業の人手不足の見通し」 {base}/labor-outlook.html",
        ], ""),
    ]
    return "協働ロボット市場の調査報告（サンプル）.pptx", make_pptx(slides)


def sample_source() -> tuple[str, bytes]:
    """サンプルの報告書の根拠の資料（テキスト・架空）。"""
    text = "\n".join([
        "協働ロボット協会 協働ロボット出荷統計 2024（架空の資料）",
        "",
        "2024年度の国内出荷台数は12,400台であった。2023年度は10,000台であった。",
        "",
        "国内の協働ロボットの市場規模は、2022年度が640億円、2024年度が820億円であった。",
        "",
        "国内の導入事業所は2024年度末に8,700か所となった。",
    ])
    return "協働ロボット出荷統計2024（根拠・サンプル）.txt", text.encode("utf-8")


SAMPLE_PAGES = {
    "/stats-2024.html": ("協働ロボット出荷統計 2024 | 協働ロボット協会",
                         ["2024年度の国内出荷台数は12,400台であった。", "2023年度の国内出荷台数は10,000台であった。",
                          "出荷台数は前年度から24%増えた。"]),
    "/labor-outlook.html": ("製造業の人手不足の見通し | 北浜経済研究所",
                            ["製造業の人手不足は2030年にかけて続く見通しである。"]),
}
SAMPLE_DOCX = ("協働ロボット導入効果調査", ["青嶺総合研究所（架空の資料）",
                                         "導入企業の平均の投資回収期間は3.4年であった。",
                                         "回答した企業は412社である。"])
SAMPLE_PDF_PAGES = ["Kyodo robot ROI report (sample). Average payback period of adopters is 3.4 years."]
