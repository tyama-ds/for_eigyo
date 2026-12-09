"""調査の比較表を Excel（.xlsx）で書き出すための小さな作成部品（標準ライブラリだけ）。

サンプル用の make_xlsx（samples.py）に、書き出しに要るものを足した: 列の幅・見出し行の固定・折り返し・
罫線・見出しと〔食い違い〕・空のマスの色・ページの上の印（社外秘）。注記（NOTE）は折り返さず、右の空いたマスへはみ出して見せる。セルは文字列（inlineStr）と数値。
"""
from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PR = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"

# セルの書式（cellXfs の番号）
NORMAL, HEAD, CELL, CONFLICT, EMPTY, TITLE, NOTE, SECRET = range(8)

_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{_S}">
<fonts count="5">
<font><sz val="11"/><name val="Yu Gothic"/><family val="3"/><charset val="128"/></font>
<font><b/><sz val="11"/><name val="Yu Gothic"/><family val="3"/><charset val="128"/></font>
<font><b/><sz val="14"/><name val="Yu Gothic"/><family val="3"/><charset val="128"/></font>
<font><i/><sz val="10"/><color rgb="FF808080"/><name val="Yu Gothic"/><family val="3"/><charset val="128"/></font>
<font><b/><sz val="11"/><color rgb="FFC00000"/><name val="Yu Gothic"/><family val="3"/><charset val="128"/></font>
</fonts>
<fills count="5">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFDCE6F1"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFCE4D6"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFF2F2F2"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="2">
<border><left/><right/><top/><bottom/><diagonal/></border>
<border><left style="thin"><color rgb="FFA6A6A6"/></left><right style="thin"><color rgb="FFA6A6A6"/></right><top style="thin"><color rgb="FFA6A6A6"/></top><bottom style="thin"><color rgb="FFA6A6A6"/></bottom><diagonal/></border>
</borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="8">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="3" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="標準" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def col_name(i: int) -> str:
    """0 → A、25 → Z、26 → AA。"""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


class Sheet:
    def __init__(self, name: str):
        self.name = name[:31]
        self.rows: list[list[tuple]] = []     # [(値, 書式)]
        self.widths: list[float] = []
        self.freeze_row = 0                   # この行までを固定（見出し行）
        self.merges: list[str] = []

    def row(self, values: list, style: int = NORMAL, styles: list[int] | None = None) -> int:
        self.rows.append([(v, styles[i] if styles and i < len(styles) else style) for i, v in enumerate(values)])
        return len(self.rows)

    def blank(self) -> None:
        self.rows.append([])

    def _xml(self, header: str) -> str:
        out = []
        for r, row in enumerate(self.rows, 1):
            cells = []
            for c, (val, st) in enumerate(row):
                ref = f"{col_name(c)}{r}"
                s = f' s="{st}"' if st else ""
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    cells.append(f'<c r="{ref}"{s}><v>{val}</v></c>')
                elif val not in (None, ""):
                    cells.append(f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{escape(str(val))}</t></is></c>')
                elif st:
                    cells.append(f'<c r="{ref}"{s}/>')
            out.append(f'<row r="{r}">{"".join(cells)}</row>')
        cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(self.widths, 1))
        view = '<sheetView workbookViewId="0"/>'
        if self.freeze_row:
            view = (f'<sheetView workbookViewId="0"><pane ySplit="{self.freeze_row}" topLeftCell="A{self.freeze_row + 1}" '
                    'activePane="bottomLeft" state="frozen"/></sheetView>')
        merges = (f'<mergeCells count="{len(self.merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in self.merges)
                  + "</mergeCells>") if self.merges else ""
        hf = f"<headerFooter><oddHeader>&amp;C{escape(header)}</oddHeader></headerFooter>" if header else ""
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{_S}" xmlns:r="{_R}">'
                f"<sheetViews>{view}</sheetViews><sheetFormatPr defaultRowHeight=\"18\"/>"
                f"{f'<cols>{cols}</cols>' if cols else ''}<sheetData>{''.join(out)}</sheetData>{merges}"
                f'<pageMargins left="0.5" right="0.5" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
                f'<pageSetup paperSize="9" orientation="landscape"/>{hf}</worksheet>')


class Workbook:
    def __init__(self, header: str = ""):
        self.sheets: list[Sheet] = []
        self.header = header                  # 各ページの上に出す文（社外秘の印）

    def sheet(self, name: str) -> Sheet:
        s = Sheet(name)
        self.sheets.append(s)
        return s

    def save(self) -> bytes:
        files: dict[str, str] = {}
        entries, rels, overrides = [], [], []
        for i, sh in enumerate(self.sheets, 1):
            files[f"xl/worksheets/sheet{i}.xml"] = sh._xml(self.header)
            entries.append(f'<sheet name="{escape(sh.name)}" sheetId="{i}" r:id="rId{i}"/>')
            rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                        f'relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
            overrides.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/'
                             'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        n = len(self.sheets)
        rels.append(f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    'relationships/styles" Target="styles.xml"/>')
        files["xl/styles.xml"] = _STYLES
        files["xl/workbook.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                    f'<workbook xmlns="{_S}" xmlns:r="{_R}"><sheets>{"".join(entries)}</sheets></workbook>')
        files["xl/_rels/workbook.xml.rels"] = (f'<?xml version="1.0" encoding="UTF-8"?>'
                                               f'<Relationships xmlns="{_PR}">{"".join(rels)}</Relationships>')
        files["_rels/.rels"] = (f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{_PR}">'
                                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                                'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        files["[Content_Types].xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{_CT}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            f'spreadsheetml.styles+xml"/>{"".join(overrides)}</Types>')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in files.items():
                zf.writestr(name, text)
        return buf.getvalue()
