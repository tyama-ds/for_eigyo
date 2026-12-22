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

# Copilot の Lexical は insertText に渡した改行を消すため、複数行はプレーンテキストの
# 貼り付けイベントで渡す。Windows のクリップボードには触れない。
INSERT_TEXT_JS = r"""
const [e, text] = arguments;
if (e.getRootNode().activeElement !== e) return false;
if (e.matches('[data-lexical-editor="true"][role="textbox"]') && /[\r\n]/.test(text)) {
    const data = new DataTransfer();
    data.setData('text/plain', text);
    e.dispatchEvent(new ClipboardEvent('paste', {
        clipboardData: data, bubbles: true, cancelable: true, composed: true
    }));
    // 受理されたかどうかは呼び出し側で実際の入力内容を読み戻して確認する。
    return true;
}
return document.execCommand('insertText', false, text);
"""

# 入力先の切替や既存の下書きを検出する。文字列は比較にだけ使う。
CHECK_TARGET_JS = r"""
const e = arguments[0];
let text = (e.tagName === 'TEXTAREA' || e.tagName === 'INPUT') ? e.value : e.innerText;
// innerText は段落間に余分な空行を入れる。実際の段落を1行ずつ読み、空の段落も保つ。
const paragraphs = e.matches('[data-lexical-editor="true"][role="textbox"]') &&
    e.childNodes.length > 0 && [...e.childNodes].every(n => n.nodeName === 'P');
if (paragraphs) {
    text = [...e.children].map(p => {
        const copy = p.cloneNode(true);
        const end = copy.lastChild;
        // Copilot が段落末に追加する非表示の2文字だけを、比較用の複製から除く。
        if (end?.matches?.('span[data-lexical-text][aria-hidden="true"]') &&
                end.textContent === '\u200b\u200c') end.remove();
        if (copy.childNodes.length === 1 && copy.firstChild.nodeName === 'BR') return '';
        for (const br of copy.querySelectorAll('br')) br.replaceWith('\n');
        return copy.textContent;
    }).join('\n');
}
// Lexical は Enter を改行として扱う場合がある。入力欄の近くにある専用ボタンだけを使う。
function localSendButton() {
    if (!e.matches('[data-lexical-editor="true"][role="textbox"]')) return {};
    const shown = n => n.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
        !n.closest('[hidden],[aria-hidden=true],[inert]') && n.offsetWidth && n.offsetHeight;
    // 同じ親要素があるだけでは隣のパネルの「送信」を区別できない。
    const scope = '[data-chat-input-pill],form';
    const container = e.closest(scope);
    if (!container) return {};
    const buttons = [...container.querySelectorAll('button[aria-label]')].filter(b=>
        b.closest(scope) === container &&
        /^(送信|メッセージを送信|プロンプトを送信|send|send message|send prompt)$/i.test(b.ariaLabel.trim()) &&
        !b.closest('article,nav,pre,code,[role=dialog],[role=menu],[role=log],[contenteditable=true]') &&
        shown(b));
    if (!buttons.length) return {};
    const inputs = [...container.querySelectorAll('textarea,input,[contenteditable=true]')].filter(shown);
    const button = buttons[0];
    if (buttons.length !== 1 || inputs.length !== 1 || inputs[0] !== e ||
        button.matches(':disabled,[aria-disabled=true]') || button.form !== e.closest('form'))
        return {sendBlocked:true};
    return {sendButton:button};
}
return {url:window.location.href, connected:e.isConnected && e.ownerDocument === document,
        focused:e.getRootNode().activeElement === e, text, paragraphs, ...localSendButton()};
"""
