"""Word（.docx）を標準ライブラリだけで作る（調査の報告書の書き出し用）。

Word で開いてそのまま配れる形にする: A4・游ゴシック・見出し（ナビゲーションに出る「見出し 1/2」）・
箇条書きと番号付きの一覧（numbering.xml）・罫線のある表（TableGrid）・各ページの上の注意書き（社外秘）・
下のページ番号。本文の Markdown（箇条書き・番号・表・引用・**太字**）は Word の書式に直す。
出典の印 [S1] は青い小さな字、〔出典なし〕は茶色の字にする。脚注（footnote() の印を本文に入れる）は、
ページの下に番号付きで並ぶ Word の脚注（footnotes.xml）にする。
"""
from __future__ import annotations

import io
import re
import time
import zipfile
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PAGE_W = 11906                      # A4（1/20 pt）
MARGIN = 1134                       # 2 cm
TEXT_W = PAGE_W - MARGIN * 2
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_INLINE = re.compile(r"(\*\*.+?\*\*|\[[SW]\d+\]|〔出典なし〕|⟦fn\d+⟧)")


def _x(text: str) -> str:
    return escape(_BAD.sub("", str(text or "")))


def _run(text: str, *, bold: bool = False, style: str = "") -> str:
    props = (f'<w:rStyle w:val="{style}"/>' if style else "") + ("<w:b/><w:bCs/>" if bold else "")
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    lines = str(text).split("\n")
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{_x(line)}</w:t>' for line in lines)
    return f"<w:r>{rpr}{body}</w:r>"


def runs(text: str, *, bold: bool = False) -> str:
    """本文の 1 段落ぶんの文字: **太字**・出典の印・〔出典なし〕に書式を付ける。"""
    out = []
    for piece in _INLINE.split(text or ""):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            out.append(_run(piece[2:-2], bold=True))
        elif re.fullmatch(r"\[[SW]\d+\]", piece):
            out.append(_run(piece, style="Ref"))
        elif m := re.fullmatch(r"⟦fn(\d+)⟧", piece):
            out.append(f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="{m.group(1)}"/></w:r>')
        elif piece == "〔出典なし〕":
            out.append(_run(piece, style="NoSource"))
        else:
            out.append(_run(piece, bold=bold))
    return "".join(out)


def _p(content: str, *, style: str = "", num: tuple[int, int] | None = None, jc: str = "") -> str:
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") \
        + (f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>' if num else "") \
        + (f'<w:jc w:val="{jc}"/>' if jc else "")
    return f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}{content}</w:p>"


class Docx:
    BULLET = 1                      # 箇条書きの番号定義（numId）。番号付きの一覧は一覧ごとに作る（1 から数え直す）

    def __init__(self, title: str = "", header: str = ""):
        self.doc_title = title
        self.header = header
        self.body: list[str] = []
        self.numbered_ids: list[int] = []
        self.notes: list[str] = []      # 脚注の文（id は 1 から）

    def footnote(self, text: str) -> str:
        """脚注を足し、本文に入れる印を返す（runs() が脚注の番号にする）。"""
        self.notes.append(str(text or ""))
        return f"⟦fn{len(self.notes)}⟧"

    # -- 段落 ---------------------------------------------------------
    def title(self, text: str) -> None:
        self.body.append(_p(runs(text), style="Title"))

    def heading(self, text: str, level: int = 1) -> None:
        self.body.append(_p(runs(text), style=f"Heading{min(max(level, 1), 2)}"))

    def para(self, text: str, *, style: str = "", bold: bool = False) -> None:
        self.body.append(_p(runs(text, bold=bold), style=style))

    def _new_numbered(self) -> int:
        num_id = 2 + len(self.numbered_ids)
        self.numbered_ids.append(num_id)
        return num_id

    def bullets(self, items: list[str], level: int = 0) -> None:
        for item in items:
            self.body.append(_p(runs(item), style="ListParagraph", num=(self.BULLET, level)))

    def numbered(self, items: list[str]) -> None:
        num_id = self._new_numbered()
        for item in items:
            self.body.append(_p(runs(item), style="ListParagraph", num=(num_id, 0)))

    def table(self, header: list[str], rows: list[list[str]], widths: list[float] | None = None) -> None:
        """罫線のある表。1 行目は見出し（色を付け、ページをまたぐと繰り返す）。widths は列の幅の割合。"""
        n = max([len(header)] + [len(r) for r in rows]) if (header or rows) else 0
        if not n:
            return
        widths = widths if widths and len(widths) == n else [1] * n
        total = sum(widths) or 1
        tw = [int(TEXT_W * w / total) for w in widths]

        def cell(text: str, width: int, head: bool) -> str:
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="E8EEF4"/>' if head else ""
            paras = "".join(_p(runs(line, bold=head), style="TableText") for line in (str(text or "").split("\n") or [""]))
            return f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shd}</w:tcPr>{paras}</w:tc>'

        def row(cells: list[str], head: bool) -> str:
            cells = list(cells) + [""] * (n - len(cells))
            trpr = "<w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>" if head else "<w:trPr><w:cantSplit/></w:trPr>"
            return f"<w:tr>{trpr}{''.join(cell(c, tw[i], head) for i, c in enumerate(cells[:n]))}</w:tr>"

        grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in tw)
        xml = ('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="5000" w:type="pct"/>'
               '<w:tblLayout w:type="fixed"/><w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" '
               'w:firstColumn="1" w:lastColumn="0" w:noHBand="0" w:noVBand="1"/></w:tblPr>'
               f"<w:tblGrid>{grid}</w:tblGrid>")
        if header:
            xml += row(header, True)
        xml += "".join(row(r, False) for r in rows)
        self.body.append(xml + "</w:tbl>")
        self.body.append(_p("", style="TableAfter"))

    # -- Markdown ------------------------------------------------------
    def markdown(self, text: str) -> None:
        """節の本文（Markdown の一部）を Word の段落にする: 箇条書き・番号・表・引用・見出し。"""
        table: list[str] = []
        num_id: int | None = None

        def flush() -> None:
            rows = [[c.strip() for c in t.strip().strip("|").split("|")] for t in table]
            rows = [r for r in rows if not (any(r) and all(re.fullmatch(r":?-{2,}:?", c) for c in r if c))]
            if rows:
                self.table(rows[0], rows[1:])
            table.clear()

        for raw in (text or "").split("\n"):
            s = raw.strip()
            if s.startswith("|"):
                table.append(s)
                continue
            if table:
                flush()
            if not s:
                continue
            indent = len(raw) - len(raw.lstrip())
            if m := re.match(r"^#{1,6}\s+(.*)", s):
                self.heading(m.group(1), 2)
                num_id = None
            elif m := re.match(r"^[-*・●•]\s+(.*)", s):
                self.bullets([m.group(1)], 1 if indent >= 2 else 0)
            elif m := re.match(r"^\d+[.)．]\s+(.*)", s):
                if num_id is None:
                    num_id = self._new_numbered()
                self.body.append(_p(runs(m.group(1)), style="ListParagraph", num=(num_id, 0)))
            elif s.startswith(">"):
                self.para(s.lstrip("> ").strip(), style="Quote")
            else:
                self.para(s)
                num_id = None
        if table:
            flush()

    # -- 保存 ---------------------------------------------------------
    def _document(self) -> str:
        refs = ('<w:headerReference w:type="default" r:id="rIdHeader"/>' if self.header else "") \
            + '<w:footerReference w:type="default" r:id="rIdFooter"/>'
        sect = (f'<w:sectPr>{refs}<w:pgSz w:w="{PAGE_W}" w:h="16838"/>'
                f'<w:pgMar w:top="1418" w:right="{MARGIN}" w:bottom="1418" w:left="{MARGIN}" '
                'w:header="709" w:footer="709" w:gutter="0"/><w:cols w:space="425"/>'
                '<w:docGrid w:type="lines" w:linePitch="360"/></w:sectPr>')
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>{"".join(self.body)}{sect}</w:body></w:document>')

    def _numbering(self) -> str:
        def lvl(i: int, fmt: str, text: str, left: int) -> str:
            font = '<w:rPr><w:rFonts w:hint="eastAsia"/></w:rPr>' if fmt == "bullet" else ""
            return (f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/>'
                    f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{left}" w:hanging="360"/></w:pPr>{font}</w:lvl>')
        abstract = ('<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
                    + lvl(0, "bullet", "•", 420) + lvl(1, "bullet", "◦", 840) + "</w:abstractNum>"
                    '<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>'
                    + lvl(0, "decimal", "%1.", 420) + lvl(1, "decimal", "%2)", 840) + "</w:abstractNum>")
        nums = f'<w:num w:numId="{self.BULLET}"><w:abstractNumId w:val="0"/></w:num>' + "".join(
            f'<w:num w:numId="{n}"><w:abstractNumId w:val="1"/>'
            '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'
            for n in self.numbered_ids)
        return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:numbering xmlns:w="{W}">{abstract}{nums}</w:numbering>'

    def _footnotes(self) -> str:
        sep = ('<w:footnote w:type="separator" w:id="-1"><w:p><w:pPr><w:spacing w:after="0" w:line="240" '
               'w:lineRule="auto"/></w:pPr><w:r><w:separator/></w:r></w:p></w:footnote>'
               '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:pPr><w:spacing w:after="0" w:line="240" '
               'w:lineRule="auto"/></w:pPr><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
        notes = "".join(
            f'<w:footnote w:id="{i}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
            '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
            f'{_run(" " + text)}</w:p></w:footnote>' for i, text in enumerate(self.notes, 1))
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:footnotes xmlns:w="{W}" xmlns:r="{R}">{sep}{notes}</w:footnotes>')

    def _header(self) -> str:
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:hdr xmlns:w="{W}" xmlns:r="{R}">'
                f'{_p(_run(self.header), style="Header", jc="right")}</w:hdr>')

    def _footer(self) -> str:
        page = '<w:fldSimple w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple>'
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:ftr xmlns:w="{W}" xmlns:r="{R}">'
                f'{_p(page, style="Footer", jc="center")}</w:ftr>')

    def save(self) -> bytes:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        doc_rels = [("rIdStyles", "styles", "styles.xml"), ("rIdNumbering", "numbering", "numbering.xml"),
                    ("rIdSettings", "settings", "settings.xml"), ("rIdFooter", "footer", "footer1.xml")]
        if self.header:
            doc_rels.append(("rIdHeader", "header", "header1.xml"))
        if self.notes:
            doc_rels.append(("rIdFootnotes", "footnotes", "footnotes.xml"))
        ct = "application/vnd.openxmlformats-officedocument.wordprocessingml"
        overrides = [("/word/document.xml", f"{ct}.document.main+xml"), ("/word/styles.xml", f"{ct}.styles+xml"),
                     ("/word/numbering.xml", f"{ct}.numbering+xml"), ("/word/settings.xml", f"{ct}.settings+xml"),
                     ("/word/footer1.xml", f"{ct}.footer+xml"),
                     ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
                     ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml")]
        if self.header:
            overrides.append(("/word/header1.xml", f"{ct}.header+xml"))
        if self.notes:
            overrides.append(("/word/footnotes.xml", f"{ct}.footnotes+xml"))
        files = {
            "[Content_Types].xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                + "".join(f'<Override PartName="{p}" ContentType="{c}"/>' for p, c in overrides) + "</Types>"),
            "_rels/.rels": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="word/document.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/'
                'metadata/core-properties" Target="docProps/core.xml"/>'
                f'<Relationship Id="rId3" Type="{rel}/extended-properties" Target="docProps/app.xml"/>'
                "</Relationships>"),
            "word/_rels/document.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(f'<Relationship Id="{i}" Type="{rel}/{t}" Target="{f}"/>' for i, t, f in doc_rels)
                + "</Relationships>"),
            "word/document.xml": self._document(),
            "word/styles.xml": STYLES,
            "word/numbering.xml": self._numbering(),
            "word/settings.xml": (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:settings xmlns:w="{W}">'
                '<w:defaultTabStop w:val="840"/><w:characterSpacingControl w:val="compressPunctuation"/>'
                + ('<w:footnotePr><w:footnote w:id="-1"/><w:footnote w:id="0"/></w:footnotePr>' if self.notes else "")
                + '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" '
                'w:val="15"/></w:compat></w:settings>'),
            "word/footer1.xml": self._footer(),
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                f"<dc:title>{_x(self.doc_title)}</dc:title><dc:creator>Doc Vault</dc:creator>"
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
                f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified></cp:coreProperties>'),
            "docProps/app.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                "<Application>Doc Vault</Application></Properties>"),
        }
        if self.header:
            files["word/header1.xml"] = self._header()
        if self.notes:
            files["word/footnotes.xml"] = self._footnotes()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in files.items():
                z.writestr(name, text.encode("utf-8"))
        return buf.getvalue()


def _border(edges: str, color: str = "A6A6A6", sz: int = 4) -> str:
    return "".join(f'<w:{e} w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>' for e in edges.split())


_FONT = '<w:rFonts w:ascii="Yu Gothic" w:eastAsia="游ゴシック" w:hAnsi="Yu Gothic" w:cs="Yu Gothic"/>'

STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<w:styles xmlns:w="{W}">'
    f'<w:docDefaults><w:rPrDefault><w:rPr>{_FONT}<w:sz w:val="21"/><w:szCs w:val="21"/>'
    '<w:lang w:val="en-US" w:eastAsia="ja-JP" w:bidi="ar-SA"/></w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="100" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    "</w:docDefaults>"
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
    '<w:pPr><w:jc w:val="both"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="160"/><w:jc w:val="left"/></w:pPr>'
    '<w:rPr><w:b/><w:bCs/><w:color w:val="1F3B57"/><w:sz w:val="36"/><w:szCs w:val="36"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/>'
    f'<w:pBdr>{_border("bottom", "1F4E79", 6)}</w:pBdr><w:spacing w:before="360" w:after="120"/>'
    '<w:jc w:val="left"/><w:outlineLvl w:val="0"/></w:pPr>'
    '<w:rPr><w:b/><w:bCs/><w:color w:val="1F4E79"/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/>'
    '<w:spacing w:before="240" w:after="80"/><w:jc w:val="left"/><w:outlineLvl w:val="1"/></w:pPr>'
    '<w:rPr><w:b/><w:bCs/><w:color w:val="1F4E79"/><w:sz w:val="23"/><w:szCs w:val="23"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>'
    f'<w:qFormat/><w:pPr><w:pBdr>{_border("left", "BFBFBF", 12)}</w:pBdr><w:ind w:left="284"/></w:pPr>'
    '<w:rPr><w:color w:val="404040"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Note"><w:name w:val="Note"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="20" w:line="260" w:lineRule="auto"/><w:jc w:val="left"/></w:pPr>'
    '<w:rPr><w:color w:val="595959"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="TocTitle"><w:name w:val="TOC Title"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="60"/></w:pPr>'
    '<w:rPr><w:b/><w:bCs/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
    '<w:basedOn w:val="Normal"/><w:uiPriority w:val="34"/><w:qFormat/>'
    '<w:pPr><w:spacing w:after="40"/><w:contextualSpacing/><w:jc w:val="left"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="0" w:line="260" w:lineRule="auto"/><w:jc w:val="left"/></w:pPr>'
    '<w:rPr><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="TableAfter"><w:name w:val="Table After"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="60" w:line="120" w:lineRule="exact"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Header"><w:name w:val="header"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="0"/></w:pPr>'
    '<w:rPr><w:b/><w:bCs/><w:color w:val="C00000"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="0"/></w:pPr><w:rPr><w:color w:val="7F7F7F"/><w:sz w:val="18"/></w:rPr></w:style>'
    '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont">'
    '<w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/><w:semiHidden/></w:style>'
    '<w:style w:type="character" w:styleId="Ref"><w:name w:val="Source Ref"/>'
    '<w:basedOn w:val="DefaultParagraphFont"/><w:rPr><w:color w:val="1F5FA8"/><w:sz w:val="17"/>'
    '<w:szCs w:val="17"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="NoSource"><w:name w:val="No Source"/>'
    '<w:basedOn w:val="DefaultParagraphFont"/><w:rPr><w:color w:val="A0522D"/><w:sz w:val="17"/>'
    '<w:szCs w:val="17"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/><w:jc w:val="left"/>'
    '</w:pPr><w:rPr><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/>'
    '<w:basedOn w:val="DefaultParagraphFont"/><w:rPr><w:color w:val="9C5700"/><w:vertAlign w:val="superscript"/>'
    '</w:rPr></w:style>'
    '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/>'
    '<w:uiPriority w:val="99"/><w:semiHidden/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar>'
    '<w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/>'
    '<w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:basedOn w:val="TableNormal"/>'
    '<w:uiPriority w:val="39"/><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
    f'<w:tblPr><w:tblBorders>{_border("top left bottom right insideH insideV")}</w:tblBorders>'
    '<w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="100" w:type="dxa"/>'
    '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    "</w:styles>"
)
