"""Shared page guards for 95598 login state and visible security prompts."""
import logging
from urllib.parse import urlsplit

from const import LOGIN_URL


def is_login_url(url: str) -> bool:
    """Compare login pages by path, ignoring query strings and fragments."""
    return urlsplit(url).path == urlsplit(LOGIN_URL).path


class FetchStopped(Exception):
    """Waiting for the next scheduled fetch is required."""


class LoginRequired(FetchStopped):
    """The site requires user interaction. Stop processing all accounts."""


class VerificationRequired(LoginRequired):
    """A visible security verification blocks the current page."""


VISIBLE_PROMPT_FN = r"""(function() {
    const isVisible = el => {
        if (!el || el.nodeType !== 1) return false;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return false;
        for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
            const st = getComputedStyle(cur);
            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) <= 0.05) {
                return false;
            }
        }
        return true;
    };
    const modalRe = /dialog|modal|mask|popup|verify|captcha|slide|tcaptcha|overlay|errmsg|message-box/i;
    const isOverlayOrChallenge = el => {
        for (let cur = el; cur && cur.nodeType === 1 && cur !== document.body; cur = cur.parentElement) {
            const cls = String(cur.className || '') + ' ' + String(cur.id || '');
            const st = getComputedStyle(cur);
            if (modalRe.test(cls) || cur.getAttribute('role') === 'dialog' || st.position === 'fixed') {
                return true;
            }
        }
        return false;
    };
    const hasNormalContent = !!document.querySelector(
        '.houseNum, .main-chart, .el-dropdown, [class*="account"], [class*="balance"], [class*="my95598"]'
    );
    const ignored = [];
    const root = document.body || document.documentElement;
    if (!root) return {blocked: false, match: null, ignored};
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        const txt = (node.textContent || '').trim();
        if (!txt || !/安全验证|RK001/.test(txt)) continue;
        const el = node.parentElement;
        if (!el || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
        const vis = isVisible(el);
        const overlay = vis && isOverlayOrChallenge(el);
        const isRk001 = /RK001/.test(txt);
        const info = {
            tag: el.tagName,
            id: el.id || '',
            cls: String(el.className || '').slice(0, 80),
            vis,
            overlay,
        };
        if (vis && (isRk001 || overlay || !hasNormalContent)) {
            return {blocked: true, match: info, ignored};
        }
        ignored.push(info);
    }
    return {blocked: false, match: null, ignored};
})"""


def check_prompt(page):
    res = page.evaluate(f"() => ({VISIBLE_PROMPT_FN})()")
    if res and res.get("blocked"):
        logging.warning("检测到可见安全验证/风控元素: %s", res.get("match"))
        raise VerificationRequired("国网要求安全验证，暂停抓取")
    if res and res.get("ignored"):
        logging.info("忽略非弹窗/不可见的验证文本: %s", res.get("ignored")[:3])
    if is_login_url(page.url):
        raise LoginRequired("国网登录失效，暂停抓取")
