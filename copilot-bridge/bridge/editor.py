"""Copilot の入力先を一意に特定する。保存済みのセレクタも毎回同じ条件で確認する。"""

# 開いた Shadow DOM 内も対象にする。幅や位置だけで候補を決めず、入力欄の用途を確認する。
# 利用者の入力本文は返さない。自動保存用の CSS にはラベルや本文を含めない。
FIND_EDITOR_JS = r"""
const [configured, learned, fallbacks, guess, allowFallback] = arguments;
const matches = (e, s) => {
    try { return !!s && e.matches(s); } catch { return false; }
};
function parent(e) { return e.parentElement || e.getRootNode().host; }
function visible(e) {
    const r = e.getBoundingClientRect(), style = getComputedStyle(e);
    return r.width >= 40 && r.height >= 8 && style.visibility === 'visible'
        && style.display !== 'none' && style.opacity !== '0';
}
function blocked(e) {
    for (let n = e; n; n = parent(n)) {
        if (n.matches('nav,header,dialog,pre,code,[hidden],[inert],[aria-hidden=true],'
            + '[role=search],[role=searchbox],[role=dialog],[role=alertdialog],[role=menu],'
            + '[role=navigation],[aria-disabled=true],[aria-readonly=true]')) return true;
        if (n !== e && n.matches('textarea,[contenteditable=true],[contenteditable="plaintext-only"]')) return true;
    }
    return false;
}
function chatInput(e) {
    const label = ['aria-label','aria-placeholder','placeholder','data-placeholder','title',
                   'data-testid','data-tid','data-automation-id','id'].map(k=>e.getAttribute(k)).join(' ');
    if (/検索|フィルター|コード.?エディター|コメント|名前を変更|パスワード|メールアドレス|フィードバック|タイトル|件名|評価|search|filter|rename|comment|password|code.?editor|e-?mail|feedback|title|subject|rating/i.test(label)) return false;
    if (/composer|chat[-_ ]?(input|editor)|ask copilot|copilot.*(?:メッセージ|質問|message)|message copilot/i.test(label)) return true;
    if (e.tagName !== 'INPUT' && /メッセージを入力|プロンプトを入力|質問を入力|(?:send|type|enter|write) (?:a |your )?(message|prompt|question)/i.test(label)) return true;
    // ラベルがない場合は、その入力欄と同じ小さなフォーム内に専用の送信ボタンが必要。
    const form = e.closest('form,[role=form],[data-testid*="composer" i],[data-tid*="composer" i]');
    if (!form) return false;
    return [...form.querySelectorAll('button,[role=button]')].some(b => b.checkVisibility() &&
        /メッセージを送信|プロンプトを送信|send (message|prompt)/i.test(b.getAttribute('aria-label') || b.title));
}
function stable(e) {
    for (const k of ['data-testid','data-tid','data-automation-id','id','data-lexical-editor']) {
        const value = e.getAttribute(k) || '';
        if (!/^[A-Za-z][A-Za-z0-9_-]{0,79}$/.test(value) || /\d{5}|[a-f0-9]{12}/i.test(value)) continue;
        const sel = e.localName + '[' + k + '="' + value + '"]';
        if (e.getRootNode().querySelectorAll(sel).length === 1) return sel;
    }
    return '';
}
const choices = [];
let weak = false;
function visit(root) {
    for (const e of root.querySelectorAll('*')) {
        if (e.shadowRoot) visit(e.shadowRoot);
        if (!(e.matches('textarea,input[type=text],input:not([type]),[contenteditable=true],'
                        + '[contenteditable=""],[contenteditable="plaintext-only"]'))
                || e.disabled || e.readOnly || !visible(e)) continue;
        if (blocked(e) || !chatInput(e)) { weak = true; continue; }
        const primary = matches(e, configured);
        const cached = matches(e, learned);
        const fallback = fallbacks.find(s=>matches(e,s));
        if (!primary && !cached && !fallback && !guess) continue;
        choices.push({element:e, source:primary?'configured':cached?'learned':'discovered',
                      selector:primary?configured:cached?learned:fallback || '',
                      tag:e.localName, id:e.id, role:e.getAttribute('role') || ''});
    }
}
visit(document);
if (choices.length > 1) return {state:'ambiguous'};
if (!choices.length) return {state:weak?'weak':'missing'};
const result = choices[0];
if (result.source === 'discovered' && !allowFallback) return {state:'waiting'};
result.learn = stable(result.element);
return result;
"""

# 入力先の切替や既存の下書きを検出する。文字列は比較にだけ使う。
CHECK_TARGET_JS = r"""
const e = arguments[0];
return {url:window.location.href, connected:e.isConnected && e.ownerDocument === document,
        focused:e.getRootNode().activeElement === e,
        text:(e.tagName === 'TEXTAREA' || e.tagName === 'INPUT') ? e.value : e.innerText};
"""
