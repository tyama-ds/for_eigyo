"""PowerPoint（.pptx）を標準ライブラリだけで作る（v0.21.0。調査の報告書の書き出し）。

使い方:
    p = Pptx(title="報告書", corner="【社外秘】", footer="報告書・第 2 版")
    p.title_slide("題名", ["要旨の文…"], ["テーマ: …"], notes="…")
    p.bullets_slide("節の見出し", ["文 1 [S1]", "文 2 [S2]"], notes="S1: 文書…")
    p.table_slide("比較表", ["項目", "A", "B"], [["価格", "1 万円", "2 万円"]], notes="…")
    data = p.save()

- 16:9（13.33 × 7.5 インチ）。スライドは白地にテキストボックスと表だけで組み、プレースホルダーには頼らない
  （PowerPoint・LibreOffice のどちらでも同じ見た目になるように）。
- corner を渡すと、すべてのスライドの右上に赤字で入れる（社外秘の印）。
- notes はスライドのノート（発表者用のメモ）。改行で段落に分ける。
"""
from __future__ import annotations

import io
import re
import time
import zipfile
from xml.sax.saxutils import escape

EMU = 914400                     # 1 インチ
W, H = 12192000, 6858000         # 16:9
FONT = "Yu Gothic"
INK, MUTED, ACCENT, RED = "1F2937", "6B7280", "2B5C8F", "B91C1C"
WARN = "9A5B00"

NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT = "application/vnd.openxmlformats-officedocument.presentationml"
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _x(s) -> str:
    return escape(_BAD.sub("", str(s if s is not None else "")), {'"': "&quot;"})


def _in(v: float) -> int:
    return int(v * EMU)


def _run(text: str, size: float, *, bold=False, color=INK) -> str:
    b = ' b="1"' if bold else ""
    return (f'<a:r><a:rPr lang="ja-JP" altLang="en-US" sz="{int(size * 100)}"{b} dirty="0">'
            f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:latin typeface="{FONT}"/>'
            f'<a:ea typeface="{FONT}"/><a:cs typeface="{FONT}"/></a:rPr><a:t>{_x(text)}</a:t></a:r>')


def _para(text: str, size: float, *, bold=False, color=INK, align="l", bullet=False, before=0) -> str:
    ppr = f'<a:pPr algn="{align}"' + (' marL="285750" indent="-285750"' if bullet else ' marL="0" indent="0"') + ">"
    if before:
        ppr += f'<a:spcBef><a:spcPts val="{int(before * 100)}"/></a:spcBef>'
    ppr += ('<a:buClr><a:srgbClr val="' + ACCENT + '"/></a:buClr><a:buFont typeface="Arial"/><a:buChar char="&#8226;"/>'
            if bullet else "<a:buNone/>") + "</a:pPr>"
    body = _run(text, size, bold=bold, color=color) if text else ""
    return (f"<a:p>{ppr}{body}<a:endParaRPr lang=\"ja-JP\" altLang=\"en-US\" sz=\"{int(size * 100)}\" dirty=\"0\"/></a:p>")


class _Slide:
    def __init__(self) -> None:
        self.shapes: list[str] = []
        self.notes = ""
        self.next_id = 2

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def text(self, x, y, w, h, paras: list[str], *, anchor="t", fill="", autofit=True) -> None:
        i = self._id()
        fill_xml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else "<a:noFill/>"
        fit = "<a:normAutofit/>" if autofit else "<a:noAutofit/>"
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="Text {i}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill_xml}</p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" lIns="91440" tIns="45720" rIns="91440" bIns="45720" anchor="{anchor}">'
            f'{fit}</a:bodyPr><a:lstStyle/>{"".join(paras) or _para("", 12)}</p:txBody></p:sp>')

    def rect(self, x, y, w, h, color) -> None:
        i = self._id()
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="Bar {i}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            f'<a:ln><a:noFill/></a:ln></p:spPr></p:sp>')

    def table(self, x, y, w, head: list[str], rows: list[list[str]], widths: list[int], size: float) -> None:
        i = self._id()
        line = '<a:{s} w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:{s}>'
        borders = "".join(line.format(s=s) for s in ("lnL", "lnR", "lnT", "lnB"))

        def cell(text: str, header: bool, first: bool) -> str:
            paras = "".join(_para(t, size, bold=header or first, color=INK) for t in (str(text or "").split("\n") or [""]))
            bg = "E3ECF6" if header else ("F3F5F8" if first else "FFFFFF")
            return (f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{paras}</a:txBody>'
                    f'<a:tcPr marL="68580" marR="68580" marT="45720" marB="45720">{borders}'
                    f'<a:solidFill><a:srgbClr val="{bg}"/></a:solidFill></a:tcPr></a:tc>')
        n = len(head)
        grid = "".join(f'<a:gridCol w="{cw}"/>' for cw in widths)
        trs = [f'<a:tr h="{_in(0.4)}">' + "".join(cell(head[j], True, False) for j in range(n)) + "</a:tr>"]
        for row in rows:
            row = list(row) + [""] * (n - len(row))
            trs.append(f'<a:tr h="{_in(0.4)}">' + "".join(cell(row[j], False, j == 0) for j in range(n)) + "</a:tr>")
        self.shapes.append(
            f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{i}" name="Table {i}"/>'
            f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{_in(0.4) * (len(rows) + 1)}"/></p:xfrm>'
            f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
            f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid}</a:tblGrid>{"".join(trs)}</a:tbl>'
            f'</a:graphicData></a:graphic></p:graphicFrame>')

    def xml(self) -> str:
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:sld {NS}><p:cSld><p:spTree>'
                '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
                '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/>'
                f'<a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>{"".join(self.shapes)}</p:spTree></p:cSld>'
                '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')


def font_size(lines: list[str], base: float = 20) -> float:
    """箇条書きの字の大きさ: 字数が多いほど小さく（スライドからはみ出さないように）。"""
    n = sum(len(x) for x in lines) + 24 * len(lines)
    for limit, size in ((260, base), (380, base - 2), (520, base - 4), (700, base - 6)):
        if n <= limit:
            return size
    return max(11, base - 8)


class Pptx:
    def __init__(self, title: str = "", corner: str = "", footer: str = "") -> None:
        self.doc_title = title
        self.corner = corner
        self.footer = footer
        self.slides: list[_Slide] = []

    # ------------------------------------------------------------ スライド

    def _new(self, notes: str) -> _Slide:
        s = _Slide()
        s.notes = notes or ""
        self.slides.append(s)
        return s

    def _frame(self, s: _Slide, heading: str, sub: str = "") -> None:
        if self.corner:
            s.text(_in(8.3), _in(0.12), _in(4.8), _in(0.42), [_para(self.corner, 12, bold=True, color=RED, align="r")],
                   autofit=False)
        s.text(_in(0.6), _in(0.45), _in(11.9), _in(0.85), [_para(heading, 28, bold=True)], anchor="b")
        s.rect(_in(0.68), _in(1.33), _in(1.1), _in(0.05), ACCENT)
        if sub:
            s.text(_in(0.6), _in(1.4), _in(11.9), _in(0.4), [_para(sub, 12, color=MUTED)], autofit=False)

    def _foot(self, s: _Slide, n: int, total: int) -> None:
        if self.footer:
            s.text(_in(0.6), _in(7.02), _in(9.5), _in(0.36), [_para(self.footer, 10, color=MUTED)], autofit=False)
        s.text(_in(10.6), _in(7.02), _in(2.1), _in(0.36), [_para(f"{n} / {total}", 10, color=MUTED, align="r")],
               autofit=False)

    def title_slide(self, title: str, lines: list[str], meta: list[str], notes: str = "", label: str = "要旨") -> None:
        s = self._new(notes)
        if self.corner:
            s.text(_in(8.3), _in(0.12), _in(4.8), _in(0.42), [_para(self.corner, 12, bold=True, color=RED, align="r")],
                   autofit=False)
        s.rect(0, 0, _in(0.22), H, ACCENT)
        s.text(_in(0.7), _in(0.6), _in(11.9), _in(1.3), [_para(title, 32, bold=True)], anchor="b")
        s.rect(_in(0.78), _in(1.98), _in(1.4), _in(0.06), ACCENT)
        paras = [_para(label, 14, bold=True, color=ACCENT)] if lines else []
        size = font_size(lines, 18)
        paras += [_para(t, size, bullet=True, before=6) for t in lines]
        s.text(_in(0.7), _in(2.2), _in(11.9), _in(3.6), paras)
        s.text(_in(0.7), _in(5.9), _in(11.9), _in(1.0), [_para(m, 11, color=MUTED) for m in meta], autofit=False)

    def bullets_slide(self, heading: str, lines: list[str], notes: str = "", sub: str = "",
                      warn: set[int] | None = None) -> None:
        """見出しと箇条書き。warn の番号の行は橙の字（誤りの事実を使った文）。"""
        s = self._new(notes)
        self._frame(s, heading, sub)
        size = font_size(lines)
        paras = [_para(t, size, bullet=True, before=8, color=WARN if warn and k in warn else INK)
                 for k, t in enumerate(lines)]
        s.text(_in(0.6), _in(1.85 if sub else 1.6), _in(11.9), _in(5.05 if sub else 5.3), paras)

    def table_slide(self, heading: str, head: list[str], rows: list[list[str]], notes: str = "", sub: str = "") -> None:
        s = self._new(notes)
        self._frame(s, heading, sub)
        n = max(1, len(head))
        total = _in(12.1)
        first = min(_in(2.4), total // n) if n > 1 else total
        rest = (total - first) // max(1, n - 1) if n > 1 else 0
        widths = [first] + [rest] * (n - 1)
        chars = max([len(str(c)) for row in rows for c in row] + [1])
        size = 12 if n <= 4 and chars <= 40 else 10.5 if n <= 6 else 9
        s.table(_in(0.6), _in(1.9 if sub else 1.65), total, head, rows, widths, size)

    # ------------------------------------------------------------ 書き出し

    def save(self) -> bytes:
        total = len(self.slides)
        for k, s in enumerate(self.slides, 1):
            if k > 1 or self.footer:
                self._foot(s, k, total)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", self._types(total))
            z.writestr("_rels/.rels", _rels([("officeDocument", "ppt/presentation.xml"),
                                             ("http://schemas.openxmlformats.org/package/2006/relationships/metadata/"
                                              "core-properties", "docProps/core.xml"),
                                             ("extended-properties", "docProps/app.xml")]))
            z.writestr("docProps/core.xml", self._core())
            z.writestr("docProps/app.xml", self._app(total))
            z.writestr("ppt/presentation.xml", self._presentation(total))
            z.writestr("ppt/_rels/presentation.xml.rels", _rels(
                [("slideMaster", "slideMasters/slideMaster1.xml"), ("notesMaster", "notesMasters/notesMaster1.xml"),
                 ("presProps", "presProps.xml"), ("viewProps", "viewProps.xml"), ("theme", "theme/theme1.xml"),
                 ("tableStyles", "tableStyles.xml")]
                + [("slide", f"slides/slide{k}.xml") for k in range(1, total + 1)]))
            z.writestr("ppt/presProps.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                            f'<p:presentationPr {NS}/>')
            z.writestr("ppt/viewProps.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                            f'<p:viewPr {NS}><p:gridSpacing cx="72008" cy="72008"/></p:viewPr>')
            z.writestr("ppt/tableStyles.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                                              '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/'
                                              'main" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>')
            z.writestr("ppt/theme/theme1.xml", _THEME)
            z.writestr("ppt/theme/theme2.xml", _THEME)
            z.writestr("ppt/slideMasters/slideMaster1.xml", _MASTER)
            z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels",
                       _rels([("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml")]))
            z.writestr("ppt/slideLayouts/slideLayout1.xml", _LAYOUT)
            z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                       _rels([("slideMaster", "../slideMasters/slideMaster1.xml")]))
            z.writestr("ppt/notesMasters/notesMaster1.xml", _NOTES_MASTER)
            z.writestr("ppt/notesMasters/_rels/notesMaster1.xml.rels", _rels([("theme", "../theme/theme2.xml")]))
            for k, s in enumerate(self.slides, 1):
                z.writestr(f"ppt/slides/slide{k}.xml", s.xml())
                z.writestr(f"ppt/slides/_rels/slide{k}.xml.rels",
                           _rels([("slideLayout", "../slideLayouts/slideLayout1.xml"),
                                  ("notesSlide", f"../notesSlides/notesSlide{k}.xml")]))
                z.writestr(f"ppt/notesSlides/notesSlide{k}.xml", _notes(s.notes))
                z.writestr(f"ppt/notesSlides/_rels/notesSlide{k}.xml.rels",
                           _rels([("notesMaster", "../notesMasters/notesMaster1.xml"), ("slide", f"../slides/slide{k}.xml")]))
        return buf.getvalue()

    def _types(self, total: int) -> str:
        over = [("/ppt/presentation.xml", f"{CT}.presentation.main+xml"),
                ("/ppt/slideMasters/slideMaster1.xml", f"{CT}.slideMaster+xml"),
                ("/ppt/slideLayouts/slideLayout1.xml", f"{CT}.slideLayout+xml"),
                ("/ppt/notesMasters/notesMaster1.xml", f"{CT}.notesMaster+xml"),
                ("/ppt/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
                ("/ppt/theme/theme2.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
                ("/ppt/presProps.xml", f"{CT}.presProps+xml"), ("/ppt/viewProps.xml", f"{CT}.viewProps+xml"),
                ("/ppt/tableStyles.xml", f"{CT}.tableStyles+xml"),
                ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
                ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml")]
        for k in range(1, total + 1):
            over += [(f"/ppt/slides/slide{k}.xml", f"{CT}.slide+xml"),
                     (f"/ppt/notesSlides/notesSlide{k}.xml", f"{CT}.notesSlide+xml")]
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                + "".join(f'<Override PartName="{p}" ContentType="{c}"/>' for p, c in over) + "</Types>")

    def _presentation(self, total: int) -> str:
        ids = "".join(f'<p:sldId id="{255 + k}" r:id="rId{6 + k}"/>' for k in range(1, total + 1))
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:presentation {NS} saveSubsetFonts="1">'
                '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                '<p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>'
                f'<p:sldIdLst>{ids}</p:sldIdLst><p:sldSz cx="{W}" cy="{H}"/><p:notesSz cx="6858000" cy="9144000"/>'
                '</p:presentation>')

    def _core(self) -> str:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                f'<dc:title>{_x(self.doc_title)}</dc:title><dc:creator>Doc Vault</dc:creator>'
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
                f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')

    def _app(self, total: int) -> str:
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                f'<Application>Doc Vault</Application><Slides>{total}</Slides><Notes>{total}</Notes></Properties>')


def _rels(items: list[tuple[str, str]]) -> str:
    out = []
    for k, (typ, target) in enumerate(items, 1):
        t = typ if typ.startswith("http") else f"{REL}/{typ}"
        out.append(f'<Relationship Id="rId{k}" Type="{t}" Target="{target}"/>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(out) + "</Relationships>")


def _notes(text: str) -> str:
    paras = "".join(_para(line, 12) for line in (text or "").split("\n")) or _para("", 12)
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:notes {NS}><p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/>'
            '<a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" '
            'noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
            '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody></p:sp>'
            '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>')


_GRP = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>'
        '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')
_CLRMAP = ('<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" '
           'accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>')
_LVL = (f'<a:lvl1pPr><a:defRPr sz="1800"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill>'
        f'<a:latin typeface="+mn-lt"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl1pPr>')

_MASTER = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:sldMaster {NS}><p:cSld><p:bg><p:bgRef idx="1001">'
           f'<a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>{_GRP}</p:spTree></p:cSld>{_CLRMAP}'
           '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
           f'<p:txStyles><p:titleStyle>{_LVL}</p:titleStyle><p:bodyStyle>{_LVL}</p:bodyStyle>'
           f'<p:otherStyle>{_LVL}</p:otherStyle></p:txStyles></p:sldMaster>')

_LAYOUT = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:sldLayout {NS} type="blank" preserve="1">'
           f'<p:cSld name="Blank"><p:spTree>{_GRP}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
           '</p:sldLayout>')

_NOTES_MASTER = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<p:notesMaster {NS}><p:cSld><p:bg><p:bgRef idx="1001">'
    f'<a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>{_GRP}'
    '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" '
    'noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg" idx="2"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm>'
    '<a:off x="381000" y="685800"/><a:ext cx="6096000" cy="3429000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
    '</a:prstGeom><a:noFill/><a:ln w="12700"><a:solidFill><a:prstClr val="black"/></a:solidFill></a:ln></p:spPr></p:sp>'
    '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
    '<p:nvPr><p:ph type="body" sz="quarter" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="685800" y="4343400"/>'
    '<a:ext cx="5486400" cy="4114800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
    '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="ja-JP"/></a:p></p:txBody></p:sp>'
    f'</p:spTree></p:cSld>{_CLRMAP}<p:notesStyle>{_LVL.replace("1800", "1200")}</p:notesStyle></p:notesMaster>')

_FILL = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
_THEME = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Doc Vault"><a:themeElements>'
    '<a:clrScheme name="Doc Vault"><a:dk1><a:srgbClr val="1F2937"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
    '<a:dk2><a:srgbClr val="16202E"/></a:dk2><a:lt2><a:srgbClr val="F3F5F8"/></a:lt2>'
    '<a:accent1><a:srgbClr val="2B5C8F"/></a:accent1><a:accent2><a:srgbClr val="1F8A4C"/></a:accent2>'
    '<a:accent3><a:srgbClr val="A86A12"/></a:accent3><a:accent4><a:srgbClr val="6A5BB0"/></a:accent4>'
    '<a:accent5><a:srgbClr val="B91C1C"/></a:accent5><a:accent6><a:srgbClr val="2B6CB0"/></a:accent6>'
    '<a:hlink><a:srgbClr val="2B5C8F"/></a:hlink><a:folHlink><a:srgbClr val="6A5BB0"/></a:folHlink></a:clrScheme>'
    f'<a:fontScheme name="Doc Vault"><a:majorFont><a:latin typeface="{FONT}"/><a:ea typeface="{FONT}"/>'
    f'<a:cs typeface=""/><a:font script="Jpan" typeface="{FONT}"/></a:majorFont><a:minorFont>'
    f'<a:latin typeface="{FONT}"/><a:ea typeface="{FONT}"/><a:cs typeface=""/><a:font script="Jpan" typeface="{FONT}"/>'
    '</a:minorFont></a:fontScheme>'
    f'<a:fmtScheme name="Doc Vault"><a:fillStyleLst>{_FILL * 3}</a:fillStyleLst><a:lnStyleLst>'
    + '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>' * 3
    + '</a:lnStyleLst><a:effectStyleLst>' + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3
    + f'</a:effectStyleLst><a:bgFillStyleLst>{_FILL * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements>'
    '<a:objectDefaults/><a:extraClrSchemeLst/></a:theme>')
