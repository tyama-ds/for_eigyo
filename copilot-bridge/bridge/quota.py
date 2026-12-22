"""Copilot の日次上限と、画面に表示された本人確認を読み取る。本文は返さない。"""

# 実画面には上部の見出しと、入力不能になった欄に付くツールチップがある。
# 後者はマウスの位置によって消える。時刻は通知に明記された場合だけ使う。
QUOTA_JS = r"""
// 本人確認のダイアログは完了後も非表示のまま残る。認証そのものは操作しない。
for (const dialog of document.querySelectorAll('[role=dialog],[role=alertdialog]')) {
    if (dialog.closest('[hidden],[inert],[aria-hidden=true],[contenteditable=true],article,[role=log]') ||
        !dialog.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ||
        !dialog.offsetWidth || !dialog.offsetHeight) continue;
    const label = (dialog.getAttribute('aria-label') || '').replace(/\s+/g,'').toLowerCase();
    if (/^(セキュリティチェックが必要です|securitycheckrequired|securitycheckisrequired)$/.test(label))
        return {state:'security_check_required'};
}
const heading = 'h1,h2,h3,h4,h5,h6,[role=heading]';
const notice = '[role=alert],[role=status],[role=banner],[role=tooltip],' +
    '[id*="metering-composer" i],[data-testid*="metering" i]';
const content = 'textarea,[contenteditable]:not([contenteditable=false]),[role=textbox],' +
    'pre,code,blockquote,article,[role=article],[role=log],nav,[role=navigation],' +
    '[data-message-author-role],[data-message-role],[data-message-id],[data-author],[data-sender],' +
    '[data-role=assistant],[data-role=user],[data-testid*="message-content" i],[data-tid*="message-content" i],' +
    '[data-testid*="assistant" i],[data-testid*="user-message" i],[data-tid*="assistant" i],' +
    '[class*="markdown" i],[class*="assistant-message" i],[class*="user-message" i],[class*="chat-message" i]';
const exclude = '[hidden],[inert],[aria-hidden=true],' + content;
const ja = /^(?:1日|本日|今日)(?:の|あたりの)(?:(?:チャット|メッセージ)の?)?(?:利用|使用)?(?:上限|制限)に達しました(?:[。.!！]|$)/;
const en = /^(?:you(?:'ve| have)? (?:reached|hit) (?:your |the )?(?:daily|today's) (?:chat |message |usage )?limit|daily (?:chat |message |usage )?limit reached)(?:[.! ]|$)/i;
function retryTime(text) {
    const jp = text.replace(/\s+/g, '').match(/(?<!\d)((?:午前|午後)?(?:[01]?\d|2[0-3]):[0-5]\d)(?:に|以降に?)(?:もう一度|再度|ご確認|お試し)/);
    const us = text.match(/(?:try again|check back|come back|resets?) (?:at |after )?((?:[01]?\d|2[0-3]):[0-5]\d(?: [ap]m)?)(?!\d)/i);
    return jp?.[1] || us?.[1] || '';
}
let found = null;
for (const e of document.querySelectorAll(heading + ',' + notice)) {
    if (e.closest(exclude) || !e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ||
        !e.getClientRects().length || e.offsetWidth === 0 || e.offsetHeight === 0) continue;
    const label = (e.innerText || '').normalize('NFKC').replace(/\s+/g,' ').trim().replace(/’/g,"'");
    if (!ja.test(label.replace(/\s+/g,'')) && !en.test(label)) continue;
    // 見出しの近くにある案内だけを調べる。チャット履歴やページ全体は検索しない。
    let area = e, retry = retryTime(label);
    for (let i = 0; !retry && i < 3 && !area.matches('section,[role=region]'); i++) {
        area = area.parentElement;
        if (!area || area.matches('body,main,[role=main]') || area.querySelector(content)) break;
        const text = (area.innerText || '').normalize('NFKC').replace(/\s+/g,' ');
        if (text.length > 400) break;
        retry = retryTime(text);
    }
    found = {state:'usage_limit', retry};
    if (retry) break;
}
return found;
"""
