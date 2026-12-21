"""Copilot の操作対象を調べる。設定や過去の記録に一致しても毎回、用途と周囲を確認する。"""

from __future__ import annotations

import re

_ROLES = {"copy_button", "stop_button", "model_button", "response"}
_CSS = re.compile(r'(?:button|div|span|section|article)\[(?:data-testid|data-tid|data-automation-id|id)'
                  r'="([A-Za-z][A-Za-z0-9_-]{0,79})"\]')


def _stable(selector: str) -> bool:
    """複合セレクタ、通し番号や会話 ID などを記録しない。"""
    match = _CSS.fullmatch(selector or "")
    return bool(match and not re.search(r"\d{4}|[-_]\d+$|[a-f0-9]{10,}", match[1], re.I))


# 画面を変更せず、本文やボタンの表示名はブラウザから持ち出さない。
# 古い形式と新しい形式の回答が同時にあっても、送信前後の件数を比較できるよう文書順でまとめる。
_DISCOVER_JS = r"""
const [role, configured, learned] = arguments;
const attrs = ['data-testid', 'data-tid', 'data-automation-id', 'id'];
function select(s) {
    try {
        if (!s) return [];
        if (!s.startsWith('//')) return Array.from(document.querySelectorAll(s));
        const xs = document.evaluate(s, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        return Array.from({length:xs.snapshotLength}, (_,i) => xs.snapshotItem(i)).filter(e => e.nodeType === 1);
    } catch (_) { return []; }
}
const primary = new Set(select(configured)), known = new Set(select(learned));
const body = role === 'response';
const buttons = 'button,[role="button"]';
const scan = body ? '[data-testid],[data-tid],[data-automation-id],[data-message-author-role],[data-author],' +
    '[data-role],[data-message-role],[class*="message" i],[class*="markdown" i],[class*="response" i],[class*="answer" i]' : buttons;
const candidates = new Set([...document.querySelectorAll(scan), ...primary, ...known]);
const norm = s => s.replace(/([a-z])([A-Z])/g, '$1-$2').replace(/[\s_-]+/g, '-').toLowerCase();
function marks(e) {
    return [...attrs, 'class', 'data-message-author-role', 'data-message-role', 'data-author', 'data-role', 'data-sender']
        .map(k => norm(e.getAttribute(k) || '')).join(' ');
}
const assistant = /(?:^|[ -])(?:(?:assistant|bot)(?:-(?:message|answer|response|turn|reply))?|copilot-(?:answer|response|message)|ai-message)(?:-(?:content|body|text|markdown))?(?: |$)/;
const excluded = /(?:^|[ -])(?:user|human|prompt|code|snippet|source-code)(?:[ -]|$)/;
function matches(e) {
    if (e.closest('pre,code,nav,[role="navigation"],[role="menu"],[role="dialog"],[role="alertdialog"],' +
                  '[hidden],[inert],[aria-hidden="true"],[contenteditable="true"]')) return false;
    if (body) {
        if (!e.matches('div,span,section,article,p') || e.closest(buttons + ',[role="toolbar"]') ||
            e.querySelector('button,[role="button"],[role="toolbar"],[role="textbox"],textarea')) return false;
    } else if (!e.matches(buttons) || e.matches(':disabled,[aria-disabled="true"]')) return false;
    const own = marks(e);
    let reply = false;
    for (let p = e; p && p !== document.body; p = p.parentElement) {
        const mark = p === e ? own : marks(p);
        if (excluded.test(mark)) return false;
        if (assistant.test(mark)) reply = true;
    }
    if (body) {
        // 汎用の message-content は利用者の発言にも使われる。
        return reply && (primary.has(e) || assistant.test(own) ||
               /(?:^|[ -])(?:content|markdown|body|text|answer|response)(?:[ -]|$)/.test(own));
    }
    const name = norm((e.getAttribute('aria-label') || e.getAttribute('title') ||
                       e.textContent || '').trim().slice(0, 120));
    if (/削除|コード|リンク|質問|プロンプト|ユーザー|共有|送信|delete|remove|code|link|prompt|user|feedback|share|send/.test(name)) return false;
    const action = name || own;
    if (role === 'copy_button') {
        const copyReply = /(?:応答|回答|返答|返信|返事)(?:を|の)?コピー|(?:copy(?:-the)?-(?:copilot-)?(?:response|answer|reply)|(?:response|answer|reply)-copy)(?:[ -]|$)/;
        if (copyReply.test(name)) return true;
        // 用途を特定できない「コピー」は、回答の中でも記録済みのボタンでも使わない。
        const copyId = e.getAttribute('data-testid') === 'CopyButtonTestId' ||
                       attrs.some(k => copyReply.test(norm(e.getAttribute(k) || '')));
        return reply && copyId && (!name || /(?:回答|応答|返答|返信)(?:を|の)?(?:複製|転記|写す)|クリップボードに保存|(?:save|transfer)-to-clipboard|duplicate-(?:response|answer)/.test(name));
    }
    if (role === 'stop_button') {
        return /(?:生成|回答|応答|出力)(?:を|の)?(?:停止|中止|中断)|stop-(?:generating|generation|response|responding|streaming)|(?:generation|response)-stop/.test(action);
    }
    return /モデル(?:-|を|の)?(?:セレクタ|選択|変更|切り替|切替)|model-(?:selector|picker|switcher|dropdown)|(?:select|choose|change|switch)-(?:a-)?model/.test(action) ||
           (e.matches('[aria-haspopup="menu"],[aria-haspopup="listbox"]') && /model-(?:picker|selector|switcher)/.test(own));
}
let found = Array.from(candidates).filter(e => matches(e) && e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}));
found.sort((a,b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
if (body) {
    // 同じ回答の外枠と本文を二重に数えない。設定の本文が中にあれば優先する。
    const outer = [];
    for (const e of found) {
        const prev = outer.at(-1);
        if (!prev || !prev.contains(e)) outer.push(e);
        else if (primary.has(e) && !primary.has(prev)) outer[outer.length-1] = e;
    }
    found = outer;
}
const last = found.at(-1);
return {elements:found, configured:primary.has(last), learned:known.has(last),
        selectors:last ? attrs.filter(k => last.hasAttribute(k))
          .map(k => last.localName + '[' + k + '="' + last.getAttribute(k) + '"]') : []};
"""


def discover(driver, role: str, configured: str, learned: str = "") -> tuple[list, str, str]:
    """対象の一覧、最後の対象の検出方法、再利用できる CSS 候補を返す。クリックや保存はしない。"""
    if role not in _ROLES:
        raise ValueError(f"未対応の操作: {role}")
    result = driver.execute_script(_DISCOVER_JS, role, configured, learned if _stable(learned) else "")
    if not result or not result["elements"]:
        return [], "missing", ""
    elements = result["elements"]
    if role in ("stop_button", "model_button") and len(elements) != 1:
        return [], "ambiguous", ""
    source = "configured" if result["configured"] else "learned" if result["learned"] else "discovered"
    return elements, source, next((s for s in result["selectors"] if _stable(s)), "")
