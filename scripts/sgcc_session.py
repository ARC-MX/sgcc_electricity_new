"""Opt-in QR login. Store only 95598 browser state, never the login QR."""
import argparse
import json
import logging
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from const import BALANCE_URL, ELECTRIC_USAGE_URL, LOGIN_URL, get_data_dir

ORIGIN = "https://www.95598.cn"


class FetchStopped(Exception):
    """Waiting for the next scheduled fetch or manual sign-in is required."""


class LoginRequired(FetchStopped):
    """The site requires user interaction. Stop processing all accounts."""


class VerificationRequired(LoginRequired):
    """Leave the current tab open for the user, without retrying navigation."""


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
            text: txt.slice(0, 80),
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
        raise VerificationRequired("国网要求安全验证，暂停抓取。扫码模式可运行 python3 sgcc_session.py 重新扫码")
    if res and res.get("ignored"):
        logging.info("忽略非弹窗/不可见的验证文本: %s", res.get("ignored")[:3])
    if urlsplit(page.url).path == urlsplit(LOGIN_URL).path:
        raise LoginRequired("国网登录失效，扫码模式请运行 python3 sgcc_session.py")


# Use the site's own router and navigation guards between authenticated views.
# A new document can stall on unrelated resources and loses in-memory state.
_ROUTE = r"""target => {
    const root = document.querySelector('#app')?.__vue__;
    const router = root?.$router;
    if (!router || !router.currentRoute || location.origin !== target.origin)
        return false;
    const path = target.path;
    const route = [path, path.replace(/^\/osgweb/, '')].find(candidate => {
        const resolved = router.resolve(candidate);
        return resolved.route.matched.length && new URL(resolved.href, location.href).pathname === path;
    });
    if (!route || location.pathname === path) return false;
    const previous = document.querySelector('.houseNum');
    router.push(route, () => {}, () => {});
    return {previous};
}"""


def open_view(page, url):
    if url not in (BALANCE_URL, ELECTRIC_USAGE_URL):
        raise ValueError("未知国网页面")
    path = urlsplit(url).path
    if page.url.startswith(ORIGIN + "/osgweb/"):
        check_prompt(page)
        route = page.evaluate_handle(_ROUTE, {"origin": ORIGIN, "path": path})
        try:
            if page.evaluate("route => !!route", route):
                logging.info("通过国网站内导航打开 %s", path)
                try:
                    page.wait_for_function(f"""([route, path]) =>
                        (location.pathname === path && !route.previous?.isConnected) ||
                        location.pathname === '/osgweb/login' ||
                        ({VISIBLE_PROMPT_FN})().blocked""",
                        arg=[route, path], timeout=30000)
                except PlaywrightTimeout as exc:
                    check_prompt(page)
                    raise FetchStopped(f"国网站内导航超时 {path}，保留会话") from exc
                check_prompt(page)
                if urlsplit(page.url).path != path:
                    raise FetchStopped("国网站内导航未到达目标页面")
                return
        finally:
            route.dispose()
    logging.info("通过浏览器加载 %s", path)
    try:
        page.goto(url, wait_until="commit", timeout=45000)
    except PlaywrightTimeout as exc:
        raise FetchStopped(f"国网主页请求超时 {path}，保留会话") from exc


def qr_enabled():
    return os.getenv("LOGIN_MODE", "password").strip().lower() == "qr"


def session_dir():
    directory = Path(get_data_dir()) / "sgcc_session"
    directory.mkdir(mode=0o700, exist_ok=True)
    # Some NAS volumes inherit a permissive ACL on mkdir.
    directory.chmod(0o700)
    return directory


def profile_dir():
    directory = session_dir() / "profile"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    return directory


def launch_context(pw):
    """Launch a persistent Chromium profile for QR mode with zh-CN/Shanghai defaults."""
    profile = profile_dir()
    # Clear stale Chromium singleton locks left behind after an abrupt container stop.
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        lock_path = profile / lock_name
        if lock_path.exists() or lock_path.is_symlink():
            lock_path.unlink(missing_ok=True)
    headless = os.getenv("QR_HEADLESS", "true").strip().lower() != "false"
    args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--lang=zh-CN",
        "--window-size=1366,900",
    ]
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(profile),
        headless=headless,
        args=args,
        viewport={"width": 1366, "height": 900},
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
    )


def save_session(page):
    if not page.url.startswith(ORIGIN + "/osgweb/") or urlsplit(page.url).path == urlsplit(LOGIN_URL).path:
        raise FetchStopped("当前页面非国网业务页面，未保存会话")
    state = page.context.storage_state()
    state["origins"] = [o for o in state["origins"] if o["origin"] == ORIGIN]
    state["cookies"] = [c for c in state["cookies"]
                        if c["domain"].lstrip(".") in ("95598.cn", "www.95598.cn")]
    session = page.evaluate("() => Object.fromEntries(Object.entries(sessionStorage))")
    directory = session_dir()
    tmp = tempfile.NamedTemporaryFile("w", dir=directory, delete=False)
    try:
        with tmp:
            os.chmod(tmp.name, 0o600)
            json.dump({"storage": state, "session": session}, tmp)
        os.replace(tmp.name, directory / "state.json")
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def restore_session(context):
    try:
        state = json.loads((session_dir() / "state.json").read_text())
        storage = state.get("storage") or {}
        cookies = storage.get("cookies") or []
        if cookies and not context.cookies(ORIGIN):
            context.add_cookies(cookies)
        page = context.pages[0] if context.pages else context.new_page()
        origin_ls = {}
        for origin in storage.get("origins") or []:
            if origin.get("origin") == ORIGIN:
                origin_ls = {item["name"]: item["value"]
                             for item in origin.get("localStorage") or []
                             if "name" in item and "value" in item}
                break
        # Playwright persistent profiles keep cookies/localStorage/IndexedDB,
        # but per-tab sessionStorage is not persisted across browser restarts.
        # Seed localStorage only when migrating an empty profile from state.json.
        page.add_init_script("""
            if (window.top === window && location.origin === 'https://www.95598.cn') {
                if (!localStorage.length) {
                    for (const [key, value] of Object.entries(%s))
                        localStorage.setItem(key, value);
                }
                if (!sessionStorage.length) {
                    for (const [key, value] of Object.entries(%s))
                        sessionStorage.setItem(key, value);
                }
            }
        """ % (json.dumps(origin_ls), json.dumps(state["session"])))
        return page
    except (OSError, ValueError, KeyError) as exc:
        raise FetchStopped("无法读取国网会话，请运行 python3 sgcc_session.py 扫码登录") from exc


def login(context):
    page = context.pages[0] if context.pages else context.new_page()
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    if (not page.url.startswith(ORIGIN + "/osgweb/")
            or urlsplit(page.url).path == urlsplit(LOGIN_URL).path):
        page.wait_for_function("document.querySelector('.sweepCodePic .imgLogin')?.naturalWidth > 0")
        qr = session_dir() / "login.png"
        try:
            page.locator(".sweepCodePic").screenshot(path=str(qr))
            qr.chmod(0o600)
            print(f"请用网上国网 App 扫码并确认登录，二维码文件 {qr}", flush=True)
            page.wait_for_url(lambda url: url.startswith(ORIGIN + "/osgweb/")
                              and urlsplit(url).path != urlsplit(LOGIN_URL).path,
                              timeout=180000, wait_until="domcontentloaded")
        finally:
            qr.unlink(missing_ok=True)
    try:
        page.wait_for_function(f"""() =>
            !!document.querySelector('.el-dropdown, .houseNum, .main-chart') ||
            ({VISIBLE_PROMPT_FN})().blocked""", timeout=30000)
    except PlaywrightTimeout:
        pass
    page.wait_for_timeout(3000)
    return page


if __name__ == "__main__":
    if not qr_enabled():
        raise SystemExit("请先设置 LOGIN_MODE=qr 并重建容器")
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch", action="store_true", help="使用当前会话抓取一次，不发起扫码")
    args = parser.parse_args()
    if args.fetch:
        (session_dir() / "fetch").touch()
        print("已请求使用当前会话抓取一次")
    else:
        (session_dir() / "request").touch()
        print("已请求扫码登录，服务将在 sgcc_session/login.png 生成临时二维码")
