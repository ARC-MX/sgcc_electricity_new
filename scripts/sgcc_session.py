"""Opt-in QR login. Store only 95598 browser state, never the login QR."""
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from const import LOGIN_URL, get_data_dir

ORIGIN = "https://www.95598.cn"


class FetchStopped(Exception):
    """Waiting for the next scheduled fetch or manual sign-in is required."""


class LoginRequired(FetchStopped):
    """The site requires user interaction. Stop processing all accounts."""


def qr_enabled():
    return os.getenv("LOGIN_MODE", "password").strip().lower() == "qr"


def session_dir():
    directory = Path(get_data_dir()) / "sgcc_session"
    directory.mkdir(mode=0o700, exist_ok=True)
    # Some NAS volumes inherit a permissive ACL on mkdir.
    directory.chmod(0o700)
    return directory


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


def restore_session(browser):
    try:
        state = json.loads((session_dir() / "state.json").read_text())
        context = browser.new_context(storage_state=state["storage"])
        page = context.new_page()
        # Playwright storage_state does not include per-tab sessionStorage.
        page.add_init_script("""
            if (window.top === window && location.origin === 'https://www.95598.cn'
                && !sessionStorage.length) {
                for (const [key, value] of Object.entries(%s))
                    sessionStorage.setItem(key, value);
            }
        """ % json.dumps(state["session"]))
        return page
    except (OSError, ValueError, KeyError) as exc:
        raise FetchStopped("无法读取国网会话，请运行 python3 sgcc_session.py 扫码登录") from exc


def login(browser):
    page = browser.new_page(device_scale_factor=2)
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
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
    page.wait_for_selector(".el-dropdown, .houseNum, .main-chart", timeout=30000)
    page.wait_for_timeout(3000)
    return page


if __name__ == "__main__":
    if not qr_enabled():
        raise SystemExit("请先设置 LOGIN_MODE=qr 并重建容器")
    (session_dir() / "request").touch()
    print("已请求扫码登录，服务将在 sgcc_session/login.png 生成临时二维码")
