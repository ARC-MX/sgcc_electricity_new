import logging
import os
import re
import time
import json
import shutil
import subprocess

import random
import base64
from datetime import datetime
from playwright.sync_api import sync_playwright, TimeoutError as PltTimeout
from sensor_updator import SensorUpdator
from error_watcher import ErrorWatcher
from typing import Optional, Tuple

from const import *

import numpy as np
from captcha_playwright import (
    solve_captcha_in_browser,
    LOGIN_AUTH_EVENT_HOOK_INIT_JS,
    get_login_auth_event_seq,
    get_login_auth_events,
    is_login_captcha_visible,
)
from captcha_text_sequence import solve_text_sequence_captcha
import vue_state
from page_guard import FetchStopped, LoginRequired, is_login_url
from accounts import RangeUnavailable, account_state, select_account, wait_for_usage

# CloakBrowser: C++ 源码级隐身 Chromium，Playwright 的 drop-in 替代
# 延迟导入，避免 DEBUG_MODE 下无意义的联网更新检查
_cloak_launch = None
_HAS_CLOAKBROWSER = None

def _get_cloak_launch():
    global _cloak_launch, _HAS_CLOAKBROWSER
    if _HAS_CLOAKBROWSER is None:
        try:
            from cloakbrowser import launch as _cloak_launch
            _HAS_CLOAKBROWSER = True
        except ImportError:
            _HAS_CLOAKBROWSER = False
    return _cloak_launch if _HAS_CLOAKBROWSER else None

class DataFetcher:

    def __init__(self, username: str, password: str):
        if 'PYTHON_IN_DOCKER' not in os.environ:
            import dotenv
            dotenv.load_dotenv(verbose=True)
        self._username = username
        self._password = password

        self.DRIVER_IMPLICITY_WAIT_TIME = int(os.getenv("DRIVER_IMPLICITY_WAIT_TIME", 60))
        self.RETRY_TIMES_LIMIT = int(os.getenv("RETRY_TIMES_LIMIT", 5))
        self.LOGIN_EXPECTED_TIME = int(os.getenv("LOGIN_EXPECTED_TIME", 10))
        self.RETRY_WAIT_TIME_OFFSET_UNIT = int(os.getenv("RETRY_WAIT_TIME_OFFSET_UNIT", 10))
        self.IGNORE_USER_ID = {uid.strip() for uid in os.getenv("IGNORE_USER_ID", "").split(",")}
        self._user_name_map = {}
        raw_names = os.getenv("USER_NAMES", "")
        if raw_names:
            for pair in raw_names.split(","):
                if ":" in pair:
                    uid, name = pair.split(":", 1)
                    self._user_name_map[uid.strip()] = name.strip()
        self._init_db()

    def _init_db(self):
        self.db_type = os.getenv("DB_TYPE", "None").lower()
        if self.db_type in ("sqlite", "mysql"):
            from db import create_db
            self.db = create_db(self.db_type)
            logging.info(f"使用 {self.db_type.upper()} 数据库存储数据。")
        else:
            self.db = None
            logging.info("不使用数据库存储数据。")

    def _click_button(self, page, selector: str):
        page.wait_for_selector(selector, state="visible", timeout=self.DRIVER_IMPLICITY_WAIT_TIME * 1000)
        page.click(selector)
        self._random_delay(0.1, 0.5)


    def insert_expand_data(self, data:dict):
        self.db.insert_expand_data(data)

    def _setup_browser(self):
        """Launch or connect to browser with full stealth.

        Supports two modes:
        1. CDP connect mode (CHROME_CDP_URL set): connect to a real Chrome
           running with --remote-debugging-port. Best anti-detection.
        2. Launch mode (default): launch Playwright Chromium with stealth.
        """
        # 先清理旧 Playwright 实例，防止重复调用时残留浏览器窗口
        if getattr(self, '_pw', None) is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
        self._pw = None

        browser_lang = os.getenv("BROWSER_LANGUAGE", "zh-CN,zh,en-US,en")
        browser_ua = os.getenv("BROWSER_USER_AGENT", "")
        device_scale = float(os.getenv("BROWSER_DEVICE_SCALE_FACTOR", "1"))
        ws = os.getenv("BROWSER_WINDOW_SIZE", "1920,1080").split(",")
        vw, vh = int(ws[0]), int(ws[1])
        primary_lang = browser_lang.split(",")[0] if browser_lang else "zh-CN"
        langs = [x.strip() for x in browser_lang.split(",") if x.strip()] or ["zh-CN","zh","en-US","en"]

        cdp_mode = False

        # ── CDP 接管模式：连接宿主机上运行的真实 Chrome/Edge ──
        cdp_url = os.getenv("CHROME_CDP_URL", "").strip()
        if cdp_url:
            if cdp_url.startswith("ws://"):
                cdp_url = cdp_url.replace("ws://", "http://", 1)
            elif cdp_url.startswith("wss://"):
                cdp_url = cdp_url.replace("wss://", "https://", 1)
            logging.info(f"CDP 接管模式: 连接真实浏览器 {cdp_url}")
            self._pw = sync_playwright().start()
            try:
                self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
            except Exception as e:
                logging.error(f"CDP 连接失败: {e}")
                try:
                    self._pw.stop()
                except Exception:
                    pass
                raise
            contexts = self._browser.contexts
            if contexts:
                self._context = contexts[0]
                pages = self._context.pages
                self._page = pages[0] if pages else self._context.new_page()
            else:
                self._context = self._browser.new_context()
                self._page = self._context.new_page()
            # CDP 模式：保留真实浏览器的 Cookie（避免触发 RK001）
            logging.info("CDP 模式: 保留真实浏览器 Cookie")
            # CDP 模式：读取真实浏览器的 UA
            if not browser_ua:
                try:
                    browser_ua = self._page.evaluate("() => navigator.userAgent")
                except Exception:
                    pass
                if not browser_ua:
                    browser_ua = self._get_chrome_user_agent()
            cdp_mode = True
            logging.info(f"CDP 连接成功，真实 UA: {browser_ua[:60]}...")

        # ── 标准启动模式 ──
        cloak_mode = False
        if not cdp_mode:
            # headless 逻辑：无显示器时自动 headless（兼容 xvfb 和无 xvfb 两种 Docker 环境）
            headless = False
            if os.environ.get("DISPLAY") is None:
                headless = True
            # DEBUG_MODE 本机调试时强制显示浏览器窗口
            if os.environ.get("PYTHON_IN_DOCKER") is None and os.getenv("DEBUG_MODE", "false").lower() == "true":
                headless = False
                logging.info("DEBUG_MODE: 显示浏览器窗口，可观察完整操作过程")

            # ── 优先使用 CloakBrowser（C++ 源码级隐身 Chromium） ──
            # DEBUG_MODE 本机调试时跳过 CloakBrowser，使用标准 Playwright 更稳定
            use_cloak = (
                os.environ.get("PYTHON_IN_DOCKER") is None
                and os.getenv("DEBUG_MODE", "false").lower() != "true"
            )
            if use_cloak:
                cloak_fn = _get_cloak_launch()
                if cloak_fn:
                    try:
                        logging.info("使用 CloakBrowser 启动隐身浏览器...")
                        self._browser = cloak_fn(
                            headless=headless,
                            timezone="Asia/Shanghai",
                            locale=primary_lang,
                            humanize=False,
                        )
                        self._context = self._browser.new_context(
                            viewport={"width": vw, "height": vh},
                            locale=primary_lang.replace("-", "_"),
                            timezone_id="Asia/Shanghai",
                            device_scale_factor=device_scale,
                            is_mobile=False,
                            has_touch=False,
                            extra_http_headers={"Accept-Language": browser_lang},
                        )
                        # 不设置 user_agent —— CloakBrowser 的 C++ 级指纹已覆盖
                        if not browser_ua:
                            _tmp_page = self._browser.new_page()
                            try:
                                browser_ua = _tmp_page.evaluate("() => navigator.userAgent")
                                logging.info("CloakBrowser UA: " + browser_ua[:60] + "...")
                            finally:
                                _tmp_page.close()
                        cloak_mode = True
                        # CloakBrowser 内部管理 Playwright 实例，外部不需要 stop()
                        self._pw = None
                        logging.info("CloakBrowser 启动成功")
                    except Exception as e:
                        logging.warning(f"CloakBrowser 启动失败，回退到 Playwright: {e}")
                        try:
                            if hasattr(self, '_browser') and self._browser is not None:
                                self._browser.close()
                        except Exception:
                            pass
                        self._browser = None
                        self._context = None
                        self._pw = sync_playwright().start()

            # ── 回退：标准 Playwright Chromium ──
            if not cloak_mode:
                if self._pw is None:
                    self._pw = sync_playwright().start()
                if not browser_ua:
                    browser_ua = self._get_chrome_user_agent()
                    logging.info("Playwright UA: " + browser_ua[:50] + "...")

                args = [
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-infobars",
                    "--disable-extensions",
                    "--disable-default-apps",
                    "--disable-background-networking",
                    "--disable-sync",
                    "--disable-translate",
                    "--metrics-recording-only",
                    "--no-first-run",
                    "--disable-client-side-phishing-detection",
                    "--disable-crash-reporter",
                    "--disable-domain-reliability",
                    "--disable-component-update",
                    f"--window-size={vw},{vh}",
                ]
                if os.environ.get("PYTHON_IN_DOCKER") is not None:
                    args.extend([
                        "--disable-gpu",
                        "--use-gl=swiftshader",
                        "--disable-software-rasterizer",
                        "--disable-features=AudioServiceOutOfProcess,IsolateOrigins,site-per-process",
                        "--lang=zh-CN",
                    ])
                if headless:
                    args.append("--headless=new")

                # 使用 launch_persistent_context 确保只有一个浏览器窗口
                # （launch + new_context 在非 headless 模式下会产生额外窗口）
                self._context = self._pw.chromium.launch_persistent_context(
                    user_data_dir="",
                    headless=headless,
                    args=args,
                    viewport={"width": vw, "height": vh},
                    user_agent=browser_ua,
                    locale=primary_lang.replace("-", "_"),
                    timezone_id="Asia/Shanghai",
                    device_scale_factor=device_scale,
                    no_viewport=False,
                )
                self._browser = self._context.browser

        # ── 以下为两种模式共享的反检测设置 ──

        ua_u = browser_ua.upper()
        if "WINDOWS" in ua_u or "WIN64" in ua_u:
            ua_platform = "Win32"
            ua_os = "Windows"
            ua_os_lc = "win"
            ua_platform_version = "10.0"
            ua_wow64 = True
        else:
            ua_platform = "Linux x86_64"
            ua_os = "Linux"
            ua_os_lc = "linux"
            ua_platform_version = "6.8.0"
            ua_wow64 = False

        cr = re.search(r"Chrome/(\d+)", browser_ua)
        cm = cr.group(1) if cr else "120"
        L = json.dumps(langs)
        PL = json.dumps(primary_lang)
        UP = json.dumps(ua_platform)
        OL = json.dumps(ua_os_lc)
        OS = json.dumps(ua_os)
        CM = json.dumps(cm)
        VW = json.dumps(vw)
        VH = json.dumps(vh)
        FPV = json.dumps(cm + ".0.0.0")
        FPVV = json.dumps(ua_platform_version)

        # init_script: runs BEFORE any page JS — zero detection window
        if cdp_mode:
            # CDP 模式：真实浏览器指纹已经很可信，只隐藏自动化痕迹
            init_js = (
                "(() => {"
                # --- 关键：隐藏 navigator.webdriver ---
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                # --- 隐藏 Playwright/CDP 自动化痕迹 ---
                "delete window.__playwright;"
                "delete window.__pw_manual;"
                # --- Permissions API 修复 ---
                "const oq=(navigator.permissions||{}).query;"
                "if(oq)navigator.permissions.query=function(p){"
                "if(p.name==='notifications')return Promise.resolve({state:'prompt',onchange:null});"
                "if(p.name==='geolocation')return Promise.resolve({state:'prompt',onchange:null});"
                "return oq.call(navigator.permissions,p);};"
                "})();"
            )
            logging.info("CDP 模式: 使用精简反检测脚本 (仅隐藏自动化痕迹)")
        elif cloak_mode:
            # CloakBrowser 模式：C++ 级指纹已覆盖，不要覆盖任何指纹属性！
            # CloakBrowser 原生 webdriver=false (boolean)，不要改成 undefined
            # 只需隐藏 Playwright 运行时痕迹
            init_js = (
                "(() => {"
                # --- 隐藏 Playwright 运行时痕迹（不碰 navigator 属性） ---
                "delete window.__playwright;"
                "delete window.__pw_manual;"
                "})();"
            )
            logging.info("CloakBrowser 模式: 使用最小化脚本 (仅清理 Playwright 痕迹)")
        else:
            # 标准模式：完整的指纹伪装
            init_js = (
            "(() => {"
            # --- navigator.webdriver ---
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            # --- WebGL renderer spoof ---
            "const patchWebGL = (proto) => {if(!proto||!proto.getParameter)return;"
            "const orig=proto.getParameter;proto.getParameter=function(p){"
            "if(p===37445)return'Intel Inc.';if(p===37446)return'Intel(R) UHD Graphics 620';"
            "return orig.apply(this,arguments);};};"
            "if(typeof WebGLRenderingContext!=='undefined')"
            "patchWebGL(WebGLRenderingContext.prototype);"
            "if(typeof WebGL2RenderingContext!=='undefined')"
            "patchWebGL(WebGL2RenderingContext.prototype);"
            # --- language / platform / hardware ---
            "Object.defineProperty(navigator,'language',{get:()=>"+PL+"});"
            "Object.defineProperty(navigator,'languages',{get:()=>Object.freeze("+L+")});"
            "Object.defineProperty(navigator,'platform',{get:()=>"+UP+"});"
            "Object.defineProperty(navigator,'hardwareConcurrency',{get:()=>8});"
            "Object.defineProperty(navigator,'deviceMemory',{get:()=>8});"
            "Object.defineProperty(navigator,'maxTouchPoints',{get:()=>0});"
            "Object.defineProperty(navigator,'doNotTrack',{get:()=>null});"
            "Object.defineProperty(navigator,'connection',{get:()=>({"
            "effectiveType:'4g',rtt:50,downlink:10,saveData:false})});"
            # --- realistic PDF plugins ---
            "const _pdfMimes=[{type:'application/pdf',suffixes:'pdf'},"
            "{type:'application/x-nacl',suffixes:''}];"
            "const _pdfNames=["
            "{name:'PDF Viewer',filename:'internal-pdf-viewer',description:'Portable Document Format'},"
            "{name:'Chrome PDF Viewer',filename:'internal-pdf-viewer',description:'Portable Document Format'},"
            "{name:'Chromium PDF Viewer',filename:'internal-pdf-viewer',description:'Portable Document Format'},"
            "{name:'Microsoft Edge PDF Viewer',filename:'internal-pdf-viewer',description:'Portable Document Format'},"
            "{name:'WebKit built-in PDF',filename:'internal-pdf-viewer',description:'Portable Document Format'}];"
            "const _plugins=_pdfNames.map((n,i)=>{"
            "const p=Object.create(Plugin.prototype);"
            "Object.defineProperties(p,{name:{value:n.name,enumerable:true},"
            "filename:{value:n.filename,enumerable:true},"
            "description:{value:n.description,enumerable:true},"
            "length:{value:_pdfMimes.length,enumerable:true}});"
            "_pdfMimes.forEach((m,mi)=>{const mt=Object.create(MimeType.prototype);"
            "Object.defineProperties(mt,{type:{value:m.type,enumerable:true},"
            "suffixes:{value:m.suffixes,enumerable:true},"
            "description:{value:m.type,enumerable:true},"
            "enabledPlugin:{value:p,enumerable:true}});p[mi]=mt;});return p;});"
            "Object.defineProperty(navigator,'plugins',{get:()=>{"
            "const list=_plugins.slice();"
            "list.item=function(i){return this[i]||null;};"
            "list.namedItem=function(n){return this.find(p=>p.name===n)||null;};"
            "list.refresh=function(){};return list;}});"
            "Object.defineProperty(navigator,'mimeTypes',{get:()=>_pdfMimes});"
            # --- navigator.userAgentData ---
            "const _uaData={brands:["
            "{brand:'Chromium',version:"+CM+"},"
            "{brand:'Google Chrome',version:"+CM+"},"
            "{brand:'Not A;Brand',version:'99'}],"
            "mobile:false,platform:"+OS+"};"
            "const _highEntropy={brands:_uaData.brands,mobile:false,"
            "platform:"+OS+",platformVersion:"+FPVV+","
            "architecture:'x86_64',model:'',uaFullVersion:"+FPV+","
            "fullVersionList:["
            "{brand:'Chromium',version:"+FPV+"},"
            "{brand:'Google Chrome',version:"+FPV+"},"
            "{brand:'Not A;Brand',version:'99.0.0.0'}],"
            "bitness:'64',wow64:false};"
            "const _uaProxy=new Proxy(_uaData,{"
            "get(t,p){if(p==='getHighEntropyValues')return function(){"
            "return Promise.resolve(Object.assign({},_highEntropy));};"
            "if(p==='toJSON')return function(){return{brands:t.brands,mobile:t.mobile,platform:t.platform};};"
            "return t[p];}});"
            "Object.defineProperty(navigator,'userAgentData',{get:()=>_uaProxy});"
            # --- window.chrome ---
            "Object.defineProperty(window,'chrome',{get:()=>({"
            "app:{isInstalled:false,InstallState:{DISABLED:'disabled',INSTALLED:'installed',NOT_INSTALLED:'not_installed'},"
            "RunningState:{CANNOT_RUN:'cannot_run',READY_TO_RUN:'ready_to_run',RUNNING:'running'}},"
            "runtime:{"
            "PlatformOs:"+OL+",PlatformArch:'x86-64',"
            "PlatformNaclArch:'x86-64',"
            "OnInstalledReason:{CHROME_UPDATE:'chrome_update',INSTALL:'install',"
            "SHARED_MODULE_UPDATE:'shared_module_update',UPDATE:'update'},"
            "OnRestartRequiredReason:{APP_UPDATE:'app_update',OS_UPDATE:'os_update',PERIODIC:'periodic'},"
            "RequestUpdateCheckStatus:{NO_UPDATE:'no_update',THROTTLED:'throttled',UPDATE_AVAILABLE:'update_available'},"
            "connect:function(){return{onDisconnect:{addListener:function(){}},onMessage:{addListener:function(){}},postMessage:function(){}};}"
            ",sendMessage:function(cb){if(cb)cb();}"
            "}})});"
            # --- window / screen dimensions ---
            "Object.defineProperty(window,'outerWidth',{get:()=>"+VW+"});"
            "Object.defineProperty(window,'outerHeight',{get:()=>"+VH+"});"
            "Object.defineProperty(window,'innerWidth',{get:()=>"+VW+"});"
            "Object.defineProperty(window,'innerHeight',{get:()=>"+VH+"});"
            "Object.defineProperty(screen,'width',{get:()=>"+VW+"});"
            "Object.defineProperty(screen,'height',{get:()=>"+VH+"});"
            "Object.defineProperty(screen,'availWidth',{get:()=>"+VW+"});"
            "Object.defineProperty(screen,'availHeight',{get:()=>"+VH+"});"
            "Object.defineProperty(screen,'colorDepth',{get:()=>24});"
            "Object.defineProperty(screen,'pixelDepth',{get:()=>24});"
            "Object.defineProperty(screen,'orientation',{get:()=>({type:'landscape-primary',angle:0})});"
            # --- Permissions API ---
            "const oq=(navigator.permissions||{}).query;"
            "if(oq)navigator.permissions.query=function(p){"
            "if(p.name==='notifications')return Promise.resolve({state:'prompt',onchange:null});"
            "if(p.name==='geolocation')return Promise.resolve({state:'prompt',onchange:null});"
            "return oq.call(navigator.permissions,p);};"
            # --- Notification ---
            "if(typeof Notification!=='undefined'){"
            "Object.defineProperty(Notification,'permission',{get:()=>'default'});}"
            "})();"
        )
        self._context.add_init_script(init_js)
        mode_name = "CDP" if cdp_mode else ("CloakBrowser" if cloak_mode else "标准")
        logging.info(f"反检测 init_script 已注入 ({mode_name}模式)")

        # CDP-level UserAgentMetadata — keeps Sec-CH-UA-* headers consistent
        # CDP connect 模式：browser-level CDP session 可能不支持
        # CloakBrowser 模式：C++ 级指纹已覆盖，不需要额外设置
        if not cdp_mode and not cloak_mode:
            try:
                cdp = self._browser.new_browser_cdp_session()
                cdp.send("Network.setUserAgentOverride", {
                    "userAgent": browser_ua,
                    "acceptLanguage": browser_lang,
                    "platform": ua_platform,
                    "userAgentMetadata": {
                        "brands": [
                            {"brand": "Chromium", "version": cm},
                            {"brand": "Google Chrome", "version": cm},
                            {"brand": "Not A;Brand", "version": "99"},
                        ],
                        "fullVersionList": [
                            {"brand": "Chromium", "version": cm + ".0.0.0"},
                            {"brand": "Google Chrome", "version": cm + ".0.0.0"},
                            {"brand": "Not A;Brand", "version": "99.0.0.0"},
                        ],
                        "fullVersion": cm + ".0.0.0",
                        "platform": ua_os,
                        "platformVersion": ua_platform_version,
                        "architecture": "x86_64",
                        "model": "",
                        "mobile": False,
                        "bitness": "64",
                        "wow64": False,  # 64-bit Chrome: wow64=false (仅32位Chrome在64位Windows上为true)
                    },
                })
                logging.info("CDP UserAgentMetadata set (Chrome/" + cm + ", platform=" + ua_os + ")")
            except Exception as e:
                logging.warning(f"CDP UserAgentMetadata failed (non-fatal): {e}")

        if cdp_mode:
            # CDP 模式：复用已有 page，但需要导航一次以触发 init_script
            self._page.set_default_timeout(self.DRIVER_IMPLICITY_WAIT_TIME * 1000)
            logging.info("Playwright browser ready (CDP + full stealth)")
        else:
            # launch_persistent_context 已自动创建首个页面，直接复用它，
            # 不要再 new_page()，否则会多开一个浏览器窗口/标签页。
            _pages = self._context.pages
            self._page = _pages[0] if _pages else self._context.new_page()
            self._page.set_default_timeout(self.DRIVER_IMPLICITY_WAIT_TIME * 1000)
            mode_label = "CloakBrowser" if cloak_mode else "standard"
            logging.info(f"Browser ready ({mode_label} + stealth)")
        return (self._browser, self._context, self._page)

    @staticmethod
    def _detect_chrome_major_version():
        import glob as _g
        patterns = [
            os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
            os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
        ]
        for p in patterns:
            binaries = _g.glob(p) if "*" in p else ([p] if os.path.isfile(p) else [])
            for b in binaries:
                try:
                    o = subprocess.check_output([b, "--version"], stderr=subprocess.STDOUT, text=True, timeout=3)
                    m = re.search(r"(\d+)\.", o)
                    if m:
                        return m.group(1)
                except Exception:
                    continue
        return None

    def _get_chrome_user_agent(self):
        v = self._detect_chrome_major_version()
        in_docker = os.environ.get("PYTHON_IN_DOCKER") is not None
        if in_docker:
            # Docker 中伪装为 Windows 用户（国网网站主要用户群体）
            if v:
                return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/" + v + ".0.0.0 Safari/537.36"
            return self._get_random_user_agent()
        # 非 Docker 保持 Linux UA（与真实运行环境一致）
        if v:
            return "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/" + v + ".0.0.0 Safari/537.36"
        return self._get_random_user_agent()

    def _get_random_user_agent(self):
        ua = random.randint(128, 136)
        in_docker = os.environ.get("PYTHON_IN_DOCKER") is not None
        if in_docker:
            return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/" + str(ua) + ".0.0.0 Safari/537.36"
        return "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/" + str(ua) + ".0.0.0 Safari/537.36"

    def _wait_for_captcha_sdk(self, page, timeout: int = 20):
        """等待腾讯 captcha SDK 完全初始化。

        95598 登录页会异步加载腾讯验证码 SDK（captcha.js）。
        SDK 加载完成后才会注册验证码回调和 DOM 事件。
        如果 SDK 未就绪就提交登录，服务端无法验证 captcha token，
        会直接返回 RK001 风控错误。
        """
        logging.info("等待腾讯 captcha SDK 加载...")
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                sdk_ready = page.evaluate("""() => {
                    // 检查腾讯 captcha 全局对象
                    if (typeof window.TencentCaptcha !== 'undefined') return 'TencentCaptcha';
                    if (typeof window.tc_captcha !== 'undefined') return 'tc_captcha';
                    // 检查 captcha 相关 script 是否已加载
                    var scripts = document.querySelectorAll('script[src*="captcha"], script[src*="tencent"]');
                    var loaded = 0;
                    for (var i = 0; i < scripts.length; i++) {
                        if (scripts[i].getAttribute('src')) loaded++;
                    }
                    if (loaded > 0) return 'scripts:' + loaded;
                    // 检查预加载的 captcha DOM 容器是否已创建
                    var container = document.querySelector('#tCaptchaDyContent, .tencent-captcha-dy__warp');
                    if (container) return 'dom_ready';
                    return '';
                }""")
                if sdk_ready:
                    logging.info(f"腾讯 captcha SDK 已就绪: {sdk_ready}")
                    # SDK 就绪后再额外等待一小段时间让内部初始化完成
                    self._random_delay(1.5, 3.0)
                    return True
            except Exception:
                pass
            time.sleep(1)

        logging.warning(f"腾讯 captcha SDK 等待超时 ({timeout}s)，继续尝试登录")
        # 即使超时也继续，不阻断流程
        return False

    @ErrorWatcher.watch
    def _login(self, page, phone_code=False):
        # 设置 RK001 网络响应拦截器 — 在 API 层面捕获风控
        self._rk001_detected = False
        self._login_attempted = False

        def _on_response(response):
            try:
                url = response.url
                # 只记录真正的登录/认证 API（JSON 响应），排除页面 HTML 加载
                is_api = any(kw in url for kw in [
                    "/api/login", "/user/login", "/oauth/login",
                    "/login.action", "/doLogin", "/auth/login",
                    "/c44/f06", "riskControl", "risk_control"
                ])
                if is_api:
                    try:
                        ct = response.headers.get("content-type", "")
                        if "json" in ct:
                            body = response.text()
                            logging.debug("登录 API 响应状态 %s", response.status)
                            if "RK001" in body:
                                self._rk001_detected = True
                                logging.error("[RK001拦截] 登录API返回风控码")
                        else:
                            logging.debug(f"[网络] 非JSON响应: url={url[:100]}, ct={ct}")
                    except Exception:
                        pass
                # 检查专门的风控 API 端点
                if "riskControl" in url or "risk_control" in url:
                    self._rk001_detected = True
                    logging.error(f"[RK001拦截] 风控端点响应: {url[:120]}")
            except Exception:
                pass

        page.on("response", _on_response)
        # Hook 必须在页面脚本运行前注册，确保登录响应事件能被捕获
        page.add_init_script(LOGIN_AUTH_EVENT_HOOK_INIT_JS)
        try:

            # 打开登录页 — 让页面完整加载所有资源（背景图、验证码脚本、登录表单等）
            try:
                page.goto(LOGIN_URL, wait_until="domcontentloaded",
                          timeout=self.DRIVER_IMPLICITY_WAIT_TIME * 3 * 1000)
                time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT * 2)
                page.wait_for_selector('.user', state='visible',
                                       timeout=self.DRIVER_IMPLICITY_WAIT_TIME * 3 * 1000)
                self._wait_for_document_ready(page, timeout=self.DRIVER_IMPLICITY_WAIT_TIME)
            except Exception as e:
                logging.error(f"登录页面加载失败: {LOGIN_URL}")
                logging.error(f"异常信息: {e}")
                return False

            logging.info(f"打开登录页面: {LOGIN_URL}。\r")

            # 等待腾讯 captcha SDK 完全初始化（关键！SDK 未就绪时提交登录会触发 RK001）
            self._wait_for_captcha_sdk(page)

            # 页面加载完成后，先检查是否已触发 RK001
            if self._rk001_detected or self._is_rk001_blocked(page):
                logging.error("页面加载阶段即检测到 RK001，中止本轮登录以保护账号。")
                return False

            # 模拟真实用户：等待 loading 消失后短暂观察页面
            self._random_delay(1.5, 3.0)
            try:
                page.wait_for_selector('.el-loading-mask', state='hidden', timeout=10 * 1000)
            except Exception:
                pass
            element = page.wait_for_selector('.user', state='visible', timeout=self.DRIVER_IMPLICITY_WAIT_TIME * 1000)
            self._random_delay(0.5, 1.5)
            element.click()
            logging.info("已找到 user 元素。\r")

            # 点击账号密码登录 tab
            self._random_delay(1.0, 2.5)
            self._click_button(page, "xpath=" + '//*[@id="login_box"]/div[1]/div[1]/div[2]/span')

            # 点击同意选项
            self._random_delay(0.8, 2.0)
            self._click_button(page, "xpath=" + '//*[@id="login_box"]/div[2]/div[1]/form/div[1]/div[3]/div/span[2]')
            logging.info("已点击同意选项。\r")

            # 同意后短暂停顿（模拟用户阅读）
            self._random_delay(1.0, 2.5)

            # 同意选项后再次检查 RK001
            if self._rk001_detected or self._is_rk001_blocked(page):
                logging.error("同意选项后检测到 RK001，中止登录。")
                return False

            if phone_code:
                # ── 短信验证码登录流程 ──
                self._click_button(page, "xpath=" + '//*[@id="login_box"]/div[1]/div[1]/div[3]/span')
                els = page.query_selector_all('.el-input__inner')
                els[2].fill(self._username)
                logging.info("已输入用户名")

                # ── 步骤1：点击「发送验证码」──
                self._click_button(page, "xpath=" + '//*[@id="login_box"]/div[2]/div[2]/form/div[1]/div[2]/div[2]/div/a')
                self._random_delay(0.5, 1.5)
                logging.info("已点击发送验证码，等待短信...\r")

                # ── 步骤2：弹出 GUI 对话框输入短信验证码（必须6位数字）──
                import tkinter as tk
                from tkinter import simpledialog, messagebox
                root = tk.Tk()
                root.withdraw()
                root.attributes('-topmost', True)
                code = None
                while True:
                    code = simpledialog.askstring("短信验证码", "请输入6位手机短信验证码：", parent=root)
                    if code is None:  # 用户点取消
                        root.destroy()
                        logging.error("未输入验证码，登录取消")
                        return False
                    code = code.strip()
                    if len(code) == 6 and code.isdigit():
                        break
                    messagebox.showwarning("格式错误", f"验证码必须为6位数字，当前输入 {len(code)} 位", parent=root)
                root.destroy()
                els[3].fill(code)
                logging.info("已输入验证码")

                # ── 步骤3：点击登录按钮 ──
                self._random_delay(0.5, 1.5)
                self._login_attempted = True
                self._click_button(page, "xpath=" + '//*[@id="login_box"]/div[2]/div[2]/form/div[2]/div/button/span')
                time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT * 2)
                logging.info("已点击登录按钮。\r")

                # ── 步骤5：文字顺序验证码（DEBUG_MODE 专属，区别于非 debug 的图标点击）──
                # SMS 登录后弹出的是「文字顺序验证码」：需按提示顺序依次点击文字
                # 非 debug 模式（密码登录）弹出的是图标点击验证码，两者 LLM prompt 不同
                logging.info("弹出文字顺序验证码，使用 DEBUG_MODE 专用方案...")
                captcha_passed = solve_text_sequence_captcha(page, LOGIN_URL, self.RETRY_TIMES_LIMIT)
                if captcha_passed:
                    logging.info("验证码已通过，等待页面跳转...")
                    for _ in range(5):
                        time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
                        if not is_login_url(page.url):
                            return self._finish_login(page, "短信验证码登录成功。\r")
                    error = self._get_error_message(page, "//div[@class='errmsg-tip']//span")
                    if error:
                        logging.info(f"验证码通过但登录失败: [{error}]\r")
                    else:
                        try:
                            page.screenshot(path="/data/debug_after_captcha.png")
                            logging.info("已保存诊断截图到 /data/debug_after_captcha.png")
                        except Exception:
                            pass
                        logging.error("验证码已通过但仍停留在登录页面。")
                else:
                    logging.error("文字顺序验证码识别失败。")

                return False
            elif self._password is not None and len(self._password) > 0:
                els = page.query_selector_all('.el-input__inner')
                # 模拟真实用户：先点击输入框，再逐个输入
                self._random_delay(0.5, 1.0)
                els[0].click()
                self._random_delay(0.3, 0.8)
                els[0].fill(self._username)
                logging.info("已输入用户名")
                self._random_delay(0.5, 1.2)
                els[1].click()
                self._random_delay(0.3, 0.8)
                els[1].fill(self._password)
                logging.info("已输入密码。\r")
                # 输入完成后短暂停顿再点击登录
                self._random_delay(1.0, 2.5)
                event_start = get_login_auth_event_seq(page)
                self._login_attempted = True
                self._click_button(page, '.el-button.el-button--primary')
                logging.info("已点击登录按钮。\r")

                state, detail = self._wait_for_login_outcome(
                    page, timeout=20, expect_challenge=True, event_start=event_start)
                if state == "success":
                    return self._finish_login(page, "无需验证码登录成功。\r")
                if state == "rk001":
                    logging.error("[RK001] 登录风控拦截，立即中止，不尝试验证码。")
                    return False
                if state == "error":
                    logging.info(f"登录失败: [{detail}]\r")
                    return False
                if state != "challenge":
                    logging.error("点击登录后未收到验证码挑战。")
                    return False

                logging.info("已收到验证码挑战，开始处理验证码...")
                captcha_passed = solve_captcha_in_browser(
                    page, max_retries=min(self.RETRY_TIMES_LIMIT, 2))
                if captcha_passed:
                    logging.info("验证码已通过，等待页面跳转...")
                    for wait_i in range(5):
                        time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
                        if not is_login_url(page.url):
                            return self._finish_login(page, "通过点击验证码登录成功。\r")
                        error = self._get_error_message(page, "//div[@class='errmsg-tip']//span")
                        if error:
                            logging.info(f"验证码通过但登录失败: [{error}]\r")
                            return False
                    logging.error("验证码已通过但仍停留在登录页面。")
                else:
                    logging.error("点击验证码识别在所有重试后均失败。")
                return False

        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

    def _wait_for_document_ready(self, page, timeout: int = 30) -> None:
        page.wait_for_load_state("networkidle", timeout=timeout * 1000)
        time.sleep(1)

    def _get_error_message(self, page, path) -> Optional[str]:
        try:
            el = page.query_selector("xpath=" + path)
            return el.inner_text() if el else None
        except Exception:
            return None

    def _get_visible_login_error(self, page) -> str:
        """Return visible login error text, or an empty string."""
        try:
            return page.evaluate("""() => {
                const sels = ['.errmsg-tip', '.el-message--error .el-message__content',
                              '.el-notification__content', '.el-form-item__error'];
                for (const sel of sels) {
                    for (const el of document.querySelectorAll(sel)) {
                        const s = getComputedStyle(el);
                        if (s.display === 'none' || s.visibility === 'hidden') continue;
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const text = (el.innerText || el.textContent || '').trim();
                        if (text) return text;
                    }
                }
                return '';
            }""") or ""
        except Exception:
            return ""

    def _wait_for_login_outcome(self, page, timeout: int = 20,
                                expect_challenge: bool = False,
                                event_start: int = 0):
        """Wait after clicking login and classify the server outcome.

        Returns (state, detail) where state is one of:
        success / challenge / error / rk001 / timeout.
        """
        deadline = time.time() + timeout
        challenge_wait_started = None
        while time.time() < deadline:
            if not is_login_url(page.url):
                return "success", ""
            if self._is_rk001_blocked(page):
                return "rk001", "RK001"

            events = [ev for ev in get_login_auth_events(page)
                      if int(ev.get("seq") or 0) > event_start]
            challenge_events = []
            for ev in events:
                code = str(ev.get("code") or "")
                srv_code = str(ev.get("srvrtCode") or "")
                msg = str(ev.get("message") or "")
                if ev.get("type") == "token":
                    return "success", ""
                if code == "RK001" or "RK001" in msg:
                    return "rk001", msg or "RK001"
                if code in ("RK1003", "RK007", "RK008"):
                    challenge_events.append(ev)
                elif srv_code and srv_code not in ("0000", "0"):
                    return "error", msg or f"业务错误 {srv_code}"

            if expect_challenge:
                if is_login_captcha_visible(page):
                    return "challenge", ""
                if challenge_events:
                    if challenge_wait_started is None:
                        challenge_wait_started = time.time()
                    elif time.time() - challenge_wait_started >= 3.0:
                        return "challenge", ""
            elif challenge_events:
                return "challenge", "服务端仍要求验证码"

            error = self._get_visible_login_error(page)
            if error:
                if "RK001" in error:
                    return "rk001", error
                return "error", error
            time.sleep(0.4)
        return "timeout", ""

    def _is_rk001_blocked(self, page) -> bool:
        """Check page for RK001 risk control response.

        Uses a tiered approach to avoid false positives:
        1. Network interceptor flag (most reliable)
        2. JS check for visible RK001 text in error containers
        3. Fallback: check visible page text only (not HTML source)
        """
        # Tier 1: network interceptor flag
        if getattr(self, '_rk001_detected', False):
            return True
        try:
            # Tier 2: check if RK001 is visible in error/message containers
            result = page.evaluate("""() => {
                // Check common error message containers
                var errorSelectors = [
                    '.errmsg-tip', '.error-msg', '.err-msg',
                    '.el-message--error', '.el-notification__content',
                    '.tencent-captcha-dy__header-text',
                    '[class*="error"]', '[class*="errmsg"]'
                ];
                for (var i = 0; i < errorSelectors.length; i++) {
                    var els = document.querySelectorAll(errorSelectors[i]);
                    for (var j = 0; j < els.length; j++) {
                        var text = (els[j].textContent || '').trim();
                        if (text && /RK001|risk.?control/i.test(text)) return text;
                    }
                }
                // Check if body visible text contains RK001
                // (only rendered text, not script/style content)
                var walker = document.createTreeWalker(
                    document.body, NodeFilter.SHOW_TEXT,
                    {acceptNode: function(n) {
                        var p = n.parentElement;
                        if (!p) return NodeFilter.FILTER_REJECT;
                        var tag = p.tagName;
                        if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT')
                            return NodeFilter.FILTER_REJECT;
                        if (p.offsetParent === null && p.tagName !== 'BODY')
                            return NodeFilter.FILTER_REJECT;
                        return NodeFilter.FILTER_ACCEPT;
                    }}
                );
                var node;
                while (node = walker.nextNode()) {
                    if (/RK001/.test(node.textContent)) return node.textContent.trim();
                }
                return '';
            }""")
            if result:
                self._rk001_detected = True
                logging.error(f"[RK001] 页面可见文本中检测到风控码: {result[:80]}")
                return True
        except Exception as e:
            logging.debug(f"RK001 JS检测异常: {e}")
            # Tier 3: fallback to body text only
            try:
                body_text = page.text_content("body") or ""
                if "RK001" in body_text:
                    self._rk001_detected = True
                    logging.error("[RK001] 页面 body 文本中包含风控码")
                    return True
            except Exception:
                pass
        return False

    def _random_delay(self, min_seconds=0.5, max_seconds=3.0):
        """添加随机延迟，使自动化操作更难被检测。"""
        delay = random.uniform(min_seconds, max_seconds)
        time.sleep(delay)

    def fetch(self):
        try:
            self._browser, self._context, self._page = self._setup_browser()
            ErrorWatcher.instance().set_page(self._page)
            self._random_delay(1, 3)
            debug = os.getenv("DEBUG_MODE", "false").lower() == "true"
            try:
                logged_in = self._login(self._page, phone_code=debug)
            except RuntimeError:
                raise
            except FetchStopped:
                raise
            except Exception as exc:
                if self._is_rk001_blocked(self._page):
                    raise FetchStopped("RK001，停止本轮登录，不再重试") from exc
                if getattr(self, "_login_attempted", False):
                    raise FetchStopped(
                        "登录提交后发生异常，停止本轮登录，不再连续重试") from exc
                raise
            if not logged_in:
                if self._is_rk001_blocked(self._page):
                    raise FetchStopped("RK001，停止本轮登录，不再重试")
                if getattr(self, "_login_attempted", False):
                    raise FetchStopped("登录未成功，停止本轮登录，不再连续重试")
                raise Exception("login failed")
            self._fetch_accounts()
        finally:
            self._close_browser()

    def _close_browser(self):
        try:
            if getattr(self, "_browser", None):
                try:
                    self._browser.close()
                except Exception as exc:
                    logging.warning("关闭浏览器失败: %s", exc)
        finally:
            self._context = self._browser = self._page = None
            if getattr(self, "_pw", None):
                try:
                    self._pw.stop()
                except Exception as exc:
                    logging.warning("停止 Playwright 失败: %s", exc)
                self._pw = None

    def _wait_after_login(self, page, timeout=20):
        """Wait for the login redirect to leave the login page."""
        deadline = time.time() + timeout
        left_login = False
        while time.time() < deadline:
            try:
                if not is_login_url(page.url):
                    left_login = True
                    break
            except Exception:
                pass
            try:
                page.wait_for_timeout(250)
            except Exception:
                time.sleep(0.25)
        if not left_login:
            logging.warning("登录响应成功但页面仍停留在登录页")
            return False
        try:
            page.wait_for_timeout(1000)
        except Exception:
            time.sleep(1)
        return True

    def _finish_login(self, page, message):
        if not self._wait_after_login(page):
            return False
        logging.info(message)
        return True

    def _open_view(self, url, expected=None):
        last_exc = None
        for attempt in range(1, 3):
            try:
                self._page.goto(url, wait_until="domcontentloaded")
            except Exception as exc:
                last_exc = exc
                logging.warning("打开国网页面失败 (%s, 第 %d 次): %s", url, attempt, exc)
                if attempt == 1:
                    time.sleep(1)
                    continue
                raise FetchStopped(f"国网页面请求失败，已停止本轮抓取: {exc}") from exc
            try:
                return account_state(
                    self._page, expected=expected,
                    timeout=15000 if attempt == 1 else 30000)
            except LoginRequired:
                raise
            except FetchStopped as exc:
                last_exc = exc
                if attempt == 1:
                    logging.warning("页面户号状态未就绪，重新加载后重试: %s", exc)
                    try:
                        self._page.wait_for_timeout(1000)
                    except Exception:
                        pass
        raise last_exc

    def _fetch_accounts(self):
        updator = SensorUpdator()
        state = self._open_view(BALANCE_URL)
        user_ids = state["ids"]
        active = [uid for uid in user_ids if uid not in self.IGNORE_USER_ID]
        logging.info("获取到 %d 个户号，需更新 %d 个", len(user_ids), len(active))
        failures = 0
        for index, user_id in enumerate(active):
            try:
                if index:
                    self._open_view(BALANCE_URL)
                switched = select_account(self._page, user_id)
                time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
                account_state(self._page, expected=user_id)
                balance, ldd, ldu, yc, yu, mc, mu, td, eb, bt = self._get_all_data(user_id, switched)
                if all(value is None for value in (ldu, yu, mu)):
                    raise FetchStopped("没有有效的用电量，保留原缓存")
                updator.update_one_userid(
                    user_id, balance, ldd, ldu, yc, yu, mc, mu,
                    tou_data=td, enhanced_balance=eb, bill_tou_data=bt)
            except LoginRequired:
                raise
            except Exception as exc:
                failures += 1
                logging.error("尾号 %s 抓取失败 (%s): %s", user_id[-4:], type(exc).__name__, exc)
        if failures:
            raise FetchStopped(f"{failures} 个户号抓取失败，等待下次任务")

    def _usage_snapshot(self, user_id):
        page = self._page
        state = account_state(page)
        previous = None
        try:
            require_owned = False
            if state["current"] != user_id:
                # Allow the default account to settle, even if it has no bills.
                old_components, old_usage = wait_for_usage(page, state["current"])
                has_valid_usage = bool(
                    old_usage["daily"]
                    or old_usage["yearly_usage"] is not None
                    or old_usage["months"])
                if has_valid_usage and not vue_state.usage_complete(
                        old_components, old_usage, state["current"]):
                    # A late response from the previous account cannot be
                    # distinguished from the new account without owner IDs.
                    require_owned = True
                previous = vue_state.capture_usage(page)
                select_account(page, user_id)
            components, usage = wait_for_usage(
                page, user_id, previous=previous, require_owned=require_owned)
            if os.getenv("DAILY_FETCH_DAYS", "7") == "30" and not vue_state.has_month_range(components):
                try:
                    page.locator("#tab-second").click(timeout=5000)
                    radio = page.locator("label.el-radio").filter(has_text="近30天")
                    radio.wait_for(state="visible", timeout=5000)
                    radio.click(timeout=5000)
                    components, usage = wait_for_usage(
                        page, user_id, previous=previous, require_full=True,
                        require_owned=require_owned)
                except (PltTimeout, RangeUnavailable) as exc:
                    logging.warning("近30天选项不可用或查询超时，保留切换前的日数据 (%s)", type(exc).__name__)
            return components, usage
        finally:
            if previous is not None:
                previous.dispose()

    def _get_all_data(self, user_id, switched=False):
        logging.info(f"[{user_id}] 正在获取电费余额...")
        enhanced_balance = vue_state.normalize_balance(vue_state.selected_vue_data(self._page))
        owner = enhanced_balance.get("user_id")
        if (switched or owner) and str(owner) != user_id:
            raise FetchStopped("无法确认余额数据属于目标户号")
        balance = self._get_electric_balance()
        if balance is None:
            logging.error(f"[{user_id}] 获取电费余额失败")
        else:
            logging.info(f"[{user_id}] 电费余额: {balance} 元")

        user_name = self._user_name_map.get(user_id, "")
        if user_name:
            logging.info(f"[{user_id}] 用户名: {user_name}")

        logging.info(f"[{user_id}] 正在切换到用电量页面...")
        self._open_view(ELECTRIC_USAGE_URL)
        components, usage_info = self._usage_snapshot(user_id)
        logging.info(f"[{user_id}] Vue state 提取成功: 年度={usage_info.get('year')}, "
                     f"月度={len(usage_info['months'])}条, 日数据={len(usage_info['daily'])}条")

        usage_year = str(usage_info.get("year") or "").strip()
        if not usage_year:
            now = datetime.now()
            usage_year = str(now.year - 1 if now.month == 1 else now.year)

        # ── 年度数据 ──
        yearly_usage = usage_info.get("yearly_usage")
        yearly_charge = usage_info.get("yearly_charge")
        if yearly_usage is not None or yearly_charge is not None:
            logging.info(f"[{user_id}] 年度用电量: {yearly_usage} 度, 年度电费: {yearly_charge} 元 (Vue)")
        if yearly_usage is None or yearly_charge is None:
            logging.info(f"[{user_id}] 正在获取年度用电数据 (DOM)...")
            dom_usage, dom_charge = self._get_yearly_data()
            if yearly_usage is None:
                yearly_usage = dom_usage
            if yearly_charge is None:
                yearly_charge = dom_charge
            if dom_usage is not None:
                logging.info(f"[{user_id}] 年度用电量: {dom_usage} 度 (DOM)")
            if dom_charge is not None:
                logging.info(f"[{user_id}] 年度电费: {dom_charge} 元 (DOM)")

        # ── 月度数据 ──
        if usage_info and usage_info.get("months"):
            months_raw = usage_info["months"]
            month = [m.get("month", "") for m in months_raw]
            month_usage = [m.get("total_usage") for m in months_raw]
            month_charge = [m.get("total_charge") for m in months_raw]
            for i in range(len(month)):
                logging.info(f"[{user_id}] {month[i]}: 用电 {month_usage[i]} 度, 电费 {month_charge[i]} 元 (Vue)")
        else:
            logging.info(f"[{user_id}] 正在获取月度用电数据 (DOM)...")
            month, month_usage, month_charge = self._get_month_usage()
            if month is not None:
                for i in range(len(month)):
                    logging.info(f"[{user_id}] {month[i]}: 用电 {month_usage[i]} 度, 电费 {month_charge[i]} 元 (DOM)")

        # ── 最近一日用电 ──
        if usage_info and usage_info.get("daily"):
            daily_sorted = sorted(usage_info["daily"], key=lambda d: d.get("date", ""))
            daily_last = daily_sorted[-1]
            last_daily_date = daily_last.get("date", "")
            last_daily_usage = daily_last.get("total_usage")
            logging.info(f"[{user_id}] 最近用电: {last_daily_date} {last_daily_usage} 度 (Vue)")
        else:
            logging.info(f"[{user_id}] 正在获取每日用电量 (DOM)...")
            last_daily_date, last_daily_usage = self._get_yesterday_usage()
            if last_daily_usage is not None:
                logging.info(f"[{user_id}] 最近用电: {last_daily_date} {last_daily_usage} 度 (DOM)")

        # ── 分时数据（仅 Vue state 提供） ──
        tou_data = usage_info
        if tou_data and tou_data.get("daily"):
            for d in tou_data["daily"][:7]:
                logging.info(f"  [日数据] {d.get('date')}: "
                             f"总={d.get('total_usage')}度, "
                             f"谷={d.get('valley_usage')}, 平={d.get('flat_usage')}, "
                             f"峰={d.get('peak_usage')}, 尖={d.get('tip_usage')}")
            if len(tou_data["daily"]) > 7:
                logging.info(f"  ... 还有 {len(tou_data['daily']) - 7} 条日数据")
        elif not usage_info:
            logging.info(f"[{user_id}] Vue state 不可用，跳过分时数据")

        # Only use the bill from the same validated snapshot as the usage.
        if all(value is None for value in (last_daily_usage, yearly_usage, month_usage)):
            raise FetchStopped("没有有效的用电量，保留原缓存")
        bill_tou_data = None
        if self.db is not None:
            bill = vue_state.normalize_bill_detail(components)
            if bill["month"] and str(bill["user_id"]) == user_id:
                bill_tou_data = bill

        account_state(self._page, expected=user_id)
        # ── 数据库存储 ──
        if self.db is not None:
            logging.info(f"[{user_id}] 数据库类型: {self.db_type}, 开始保存数据到数据库")
            # 每日详细列表：Vue state 优先，DOM 兜底
            if usage_info and usage_info.get("daily"):
                date_list = [d.get("date", "") for d in usage_info["daily"]]
                usage_list = [str(d.get("total_usage", "")) for d in usage_info["daily"]]
            else:
                date_list, usage_list = self._get_daily_usage_data()
            account_state(self._page, expected=user_id)
            self._save_user_data(
                user_id, balance, enhanced_balance,
                last_daily_date, last_daily_usage,
                date_list, usage_list,
                month, month_usage, month_charge,
                yearly_charge, yearly_usage,
                tou_data, bill_tou_data, user_name, usage_year=usage_year,
            )
        else:
            logging.info(f"[{user_id}] 未配置数据库, 跳过数据存储")

        # 按月排序取最新月（month 格式 "YYYY-MM" 可直接字符串比较）
        if month and month_charge and month_usage:
            sorted_triples = sorted(zip(month, month_usage, month_charge), key=lambda t: t[0])
            _, month_usage, month_charge = sorted_triples[-1]
        else:
            month_usage = month_charge = None

        return balance, last_daily_date, last_daily_usage, yearly_charge, yearly_usage, month_charge, month_usage, tou_data, enhanced_balance, bill_tou_data

    def _get_electric_balance(self):
        try:
            try:
                # 定位是否有"应交金额"标题（确认是后缴费账户）
                title_text = self._page.query_selector("xpath=" +  "//p[contains(@class, 'balance_title') and contains(text(), '应交金额')]").inner_text()
                if "应交金额" in title_text:
                    # 后缴费账户：需要查找"账户余额"，而不是"应交金额"
                    # 查找包含"账户余额"的balance_title元素，然后获取其内部的金额
                    balance_content = self._page.query_selector("xpath=" +  "//p[contains(@class, 'balance_title') and contains(text(), '账户余额')]")
                    # 提取数字部分
                    balance_text = re.sub(r'[^\d.]', '', balance_content.inner_text())
                    if balance_text:
                        return float(balance_text)
            except Exception as e:
                # 后缴费账户解析失败，继续尝试预缴费账户逻辑
                pass

            # 2. 预缴费账户的"账户余额"（原逻辑）
            balance_text = self._page.query_selector(".cff8").inner_text()
            balance = balance_text.replace("元", "")
            if "欠费" in balance_text:
                return -float(balance)
            else:
                return float(balance)
        except Exception as e:
            logging.error(f"获取余额失败: {e}")
            return None

    def _get_yearly_data(self):

        try:
            if datetime.now().month == 1:
                self._click_button(self._page, "xpath=" + '//*[@id="pane-first"]/div[1]/div/div[1]/div/div/input')
                time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
                span_element = self._page.query_selector("xpath=" +  f"//span[text() = '{datetime.now().year - 1}']")
                span_element.click()
                time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
            self._click_button(self._page, "xpath=" + "//div[@class='el-tabs__nav is-top']/div[@id='tab-first']")
            time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
            # 等待数据显示
            target = self._page.query_selector(".total")
            # WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME)# .until(# EC.visibility_of(target))
        except Exception as e:
            logging.error(f"年度数据获取失败: {e}")
            return None, None

        # 获取数据
        try:
            yearly_usage = self._page.query_selector("xpath=" +  "//ul[@class='total']/li[1]/span").inner_text()
        except Exception as e:
            logging.error(f"年度用电量数据获取失败: {e}")
            yearly_usage = None

        try:
            yearly_charge = self._page.query_selector("xpath=" +  "//ul[@class='total']/li[2]/span").inner_text()
        except Exception as e:
            logging.error(f"年度电费数据获取失败: {e}")
            yearly_charge = None

        return yearly_usage, yearly_charge

    def _get_yesterday_usage(self):
        """获取最近一次用电量"""
        try:
            # 点击日用电量 tab
            self._click_button(self._page, "xpath=" + "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
            time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT * 2)
            # 等待数据表格出现（兼容多种滚动类名）
            usage_element = self._page.query_selector("xpath=" + """//*[@id="pane-second"]/div[2]/div[2]/div[1]/div[3]/table/tbody/tr[1]/td[2]/div""")
            # WebDriverWait(driver, self.DRIVER_IMPLICITY_WAIT_TIME)# .until(# EC.visibility_of(usage_element)) # 等待用电量出现

            # 增加是哪一天
            date_element = self._page.query_selector("xpath=" + """//*[@id="pane-second"]/div[2]/div[2]/div[1]/div[3]/table/tbody/tr[1]/td[1]/div""")
            last_daily_date = date_element.inner_text() # 获取最近一次用电量的日期
            return last_daily_date, float(usage_element.inner_text())
        except Exception as e:
            logging.error(f"每日用电量数据获取失败: {e}")
            return None, None

    def _get_month_usage(self):
        """获取每月用电量（从月度电费 tab 的表格中提取）"""
        try:
            self._click_button(self._page, "xpath=" + "//div[@id='tab-first']")
            time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)
            if datetime.now().month == 1:
                self._click_button(self._page, "#pane-first .el-select .el-input__suffix")
                time.sleep(1)
                span = self._page.query_selector(f"xpath=//span[text()='{datetime.now().year - 1}']")
                if span:
                    span.click()
                    time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT)

            # 从实际 DOM 提取月度表格：.el-table.posiquery 内的 tbody 行
            rows = self._page.query_selector_all(
                "#pane-first .el-table__body-wrapper tbody tr")
            if not rows:
                logging.error("未找到月度用电数据表格")
                return None, None, None

            month, usage, charge = [], [], []
            for row in rows:
                try:
                    cells = row.query_selector_all("td")
                    if len(cells) < 3:
                        continue
                    # td[0]: 日期范围, td[1]: 电量(kWh), td[2]: 电费(元)
                    date_text = cells[0].inner_text().strip()
                    usage_text = cells[1].inner_text().strip()
                    charge_text = cells[2].inner_text().strip()
                    # 用电量可能包含 "MAX" 标记（cells[1] 内可能有嵌套 span）
                    usage_val = re.sub(r'[^\d.]', '', usage_text)
                    charge_val = re.sub(r'[^\d.]', '', charge_text)
                    if usage_val and charge_val:
                        month.append(date_text)
                        usage.append(usage_val)
                        charge.append(charge_val)
                except Exception:
                    continue

            if not month:
                logging.error("未能解析任何月度数据")
                return None, None, None

            logging.info(f"获取到 {len(month)} 个月度数据")
            return month, usage, charge
        except Exception as e:
            logging.error(f"月度数据获取失败: {e}")
            return None, None, None

    # 增加获取每日用电量的函数
    def _get_daily_usage_data(self):
        """获取每日用电量数据 (7天或30天)，通过 radio 按钮切换，失败时返回空列表"""
        try:
            fetch_days = int(os.getenv("DAILY_FETCH_DAYS", 7))
            if fetch_days not in (7, 30):
                fetch_days = 7
            logging.info(f"正在获取每日用电量数据 (最近 {fetch_days} 天)")
            # 点击"日用电量" tab
            self._click_button(self._page, "xpath=" + "//div[@class='el-tabs__nav is-top']/div[@id='tab-second']")
            time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT * 3)

            # 通过 radio 按钮点击 7天 或 30天
            if fetch_days == 30:
                try:
                    radio = self._page.query_selector("xpath=" + 
                        "//span[contains(@class,'el-radio__label') and contains(text(),'近30天')]"
                        "/preceding-sibling::span//input[@class='el-radio__original']")
                    radio.click()
                    logging.info("已点击 '近30天' radio 按钮")
                except Exception:
                    try:
                        self._click_button(self._page, "xpath="+
                            "//*[@id='pane-second']//label[2]//span[@class='el-radio__input']")
                        logging.info("已点击 '近30天' 备用方案")
                    except Exception:
                        logging.warning("未找到 '近30天' radio, 使用默认数据")
            time.sleep(self.RETRY_WAIT_TIME_OFFSET_UNIT * 3)

            # 等待日用电量表格出现（用 attached 替代 visible，避免匹配到隐藏 tab 的元素导致超时）
            self._page.wait_for_selector(
                "xpath=" +
                "//*[@id='pane-second']//div[contains(@class,'el-table__body-wrapper')]"
                + "/table/tbody/tr",
                state="attached",
                timeout=self.DRIVER_IMPLICITY_WAIT_TIME * 1000
            )

            # 获取用电量数据
            days_element = self._page.query_selector_all("xpath=" + 
                "//*[@id='pane-second']//div[contains(@class,'el-table__body-wrapper')]"
                "/table/tbody/tr")
            date = []
            usages = []
            for i in days_element:
                try:
                    day = i.query_selector("xpath=" +  "td[1]/div").inner_text()
                    usage = i.query_selector("xpath=" +  "td[2]/div").inner_text()
                    if usage != "":
                        usages.append(usage)
                        date.append(day)
                except Exception:
                    pass
            logging.info(f"DOM 方式成功获取 {len(date)} 天的每日用电量数据")
            return date, usages
        except Exception as e:
            logging.warning(f"DOM 方式获取每日用电量数据失败: {e}")
            return [], []

    def _get_daily_tou_data(self):
        """通过展开日用电量表格行获取每日分时电量（谷/平/峰/尖）"""
        tou_rows = []
        try:
            # 找到所有展开图标并逐个点击
            expand_icons = self._page.query_selector_all(
                ".el-table__expand-icon")
            for icon in expand_icons:
                try:
                    icon.click()
                    time.sleep(0.5)
                except Exception:
                    continue

            time.sleep(1)

            # 读取展开行中的分时电量
            expanded_cells = self._page.query_selector_all(
                ".el-table__expanded-cell .drop-box-left")
            for cell in expanded_cells:
                tou = {"valley_usage": 0.0, "flat_usage": 0.0, "peak_usage": 0.0, "tip_usage": 0.0}
                paragraphs = cell.query_selector_all( "p")
                for p in paragraphs:
                    text = p.inner_text()
                    try:
                        num_el = p.query_selector( ".num")
                        val = float(num_el.inner_text())
                    except Exception:
                        continue
                    if "谷" in text:
                        tou["valley_usage"] = val
                    elif "平" in text:
                        tou["flat_usage"] = val
                    elif "峰" in text:
                        tou["peak_usage"] = val
                    elif "尖" in text:
                        tou["tip_usage"] = val
                tou_rows.append(tou)
            logging.info(f"通过展开行获取到 {len(tou_rows)} 条分时电量数据")
        except Exception as e:
            logging.warning(f"获取展开行分时电量失败: {e}")
        return tou_rows

    def _save_user_data(self, user_id, balance, enhanced_balance,
                        last_daily_date, last_daily_usage,
                        date_list, usage_list,
                        month, month_usage, month_charge,
                        yearly_charge, yearly_usage,
                        tou_data=None, bill_tou_data=None, user_name="",
                        usage_year=None):
        if not self.db.connect_user_db(user_id):
            logging.error(f"[{user_id}] 数据库连接失败, 数据未写入")
            return

        try:
            self.db.upsert_user(user_id, self._username, user_name)
            logging.info(f"[{user_id}] 用户信息已更新 (user_name={user_name})")

            # 写入余额日志
            if balance is not None:
                bal_data = {"balance": balance, "user_name": user_name}
                if enhanced_balance:
                    bal_data.update({
                        "as_of": enhanced_balance.get("as_of"),
                        "amount_due": enhanced_balance.get("amount_due"),
                    })
                self.db.insert_balance_log(bal_data)
                logging.info(f"[{user_id}] 余额日志已写入: {balance} 元")

            # 写入每日用电量（DOM 方式）
            if date_list:
                for i in range(len(date_list)):
                    try:
                        self.db.insert_daily_data({
                            "date": date_list[i],
                            "total_usage": float(usage_list[i]),
                            "user_name": user_name,
                        })
                    except Exception as e:
                        logging.debug(f"[{user_id}] 日用电 {date_list[i]} 写入失败 (可能已存在): {e}")
                logging.info(f"[{user_id}] 每日用电量已写入 {len(date_list)} 条")

            # 写入 Vue state 分时日用电量
            if tou_data and tou_data.get("daily"):
                tou_count = 0
                for row in tou_data["daily"]:
                    try:
                        row["user_name"] = user_name
                        self.db.insert_daily_data(row)
                        tou_count += 1
                    except Exception as e:
                        logging.debug(f"[{user_id}] 分时日用电 {row.get('date')} 写入失败: {e}")
                logging.info(f"[{user_id}] Vue state 分时日用电已写入 {tou_count} 条")

            # 写入月度用电量（DOM 方式）
            if month:
                cur_year = str(usage_year or datetime.now().year)
                for i in range(len(month)):
                    try:
                        # 将 "1月1日-1月31日" 格式转为 "2026-01"
                        m_text = month[i]
                        m_num = re.search(r'(\d+)月', m_text)
                        m_formatted = f"{cur_year}-{int(m_num.group(1)):02d}" if m_num else m_text
                        self.db.insert_monthly_data({
                            "month": m_formatted,
                            "total_usage": float(month_usage[i]) if month_usage[i] else None,
                            "total_charge": float(month_charge[i]) if month_charge[i] else None,
                            "user_name": user_name,
                        })
                    except Exception as e:
                        logging.debug(f"[{user_id}] 月度 {month[i]} 写入失败: {e}")
                logging.info(f"[{user_id}] 月度用电量已写入 {len(month)} 条")

            # 写入 Vue state 分时月用电量
            if tou_data and tou_data.get("months"):
                for m_row in tou_data["months"]:
                    try:
                        m_row["user_name"] = user_name
                        self.db.insert_monthly_data(m_row)
                    except Exception as e:
                        logging.debug(f"[{user_id}] 分时月度 {m_row.get('month')} 写入失败: {e}")
                logging.info(f"[{user_id}] Vue state 分时月用电已写入 {len(tou_data['months'])} 条")

            # 写入账单分时月用电量
            if bill_tou_data and bill_tou_data.get("month"):
                try:
                    self.db.insert_monthly_data({
                        "month": bill_tou_data["month"],
                        "total_usage": bill_tou_data.get("usage"),
                        "total_charge": bill_tou_data.get("charge"),
                        "valley_usage": bill_tou_data.get("valley_usage", 0),
                        "flat_usage": bill_tou_data.get("flat_usage", 0),
                        "peak_usage": bill_tou_data.get("peak_usage", 0),
                        "tip_usage": bill_tou_data.get("tip_usage", 0),
                        "user_name": user_name,
                    })
                    logging.info(f"[{user_id}] 账单分时月度数据已写入: {bill_tou_data['month']}")
                except Exception as e:
                    logging.warning(f"[{user_id}] 账单分时月度写入失败: {e}")

            # 写入合并后的年度用电量（Vue 优先，DOM 补齐）
            year = str(usage_year or (tou_data or {}).get("year") or datetime.now().year)
            if yearly_usage is not None or yearly_charge is not None:
                try:
                    year_data = {"year": year, "user_name": user_name}
                    if yearly_usage is not None:
                        year_data["total_usage"] = float(yearly_usage)
                    if yearly_charge is not None:
                        year_data["total_charge"] = float(yearly_charge)
                    self.db.insert_yearly_data(year_data)
                    logging.info(f"[{user_id}] 年度用电量已写入: {year}")
                except Exception as e:
                    logging.warning(f"[{user_id}] 年度用电量写入失败: {e}")

            # 数据清理
            self.db.cleanup_old_data()
            logging.info(f"[{user_id}] 数据清理完成")

        except Exception as e:
            logging.error(f"[{user_id}] 数据保存过程出错: {e}")
        finally:
            self.db.close_connect()

if __name__ == "__main__":
    with open("bg.jpg", "rb") as f:
        test1 = f.read()
        print(type(test1))
        print(test1)

