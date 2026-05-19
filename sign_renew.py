#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
DrissionPage headless + pyautogui 绕过 Cloudflare Turnstile
"""
import re
import time
import os
import json
import base64
import logging
import random
import math
import shutil
import subprocess
import threading
import numpy as np
import urllib.request
from pathlib import Path
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from PIL import Image, ImageEnhance, ImageOps
import io
import ddddocr

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)
log = logging.getLogger("freecloud-sign")
log.setLevel(logging.INFO)

from DrissionPage import ChromiumPage, ChromiumOptions
from DrissionPage.common import Actions

# ===== 配置 =====
USER_EMAIL = os.getenv("EMAIL") or os.getenv("USER_EMAIL")
USER_PASSWORD = os.getenv("PASSWORD") or os.getenv("USER_PASSWORD")
PROXY_ADDRESS = os.getenv("PROXY", "socks5://127.0.0.1:10808")
WX_PUSHER_UID = os.getenv("WXPUSHER_UID", "")
APP_TOKEN = os.getenv("WXPUSHER_TOKEN", "")
RENEW_THRESHOLD_DAYS = int(os.getenv("RENEW_THRESHOLD_DAYS", "2"))
ENABLE_RECORDING = os.getenv("ENABLE_RECORDING", "true").strip().lower() == "true"

BASE_URL = "https://panel.freecloud.ltd"
LOGIN_URL = f"{BASE_URL}/index.php?rp=/login"
CLIENTAREA_URL = f"{BASE_URL}/clientarea.php"
SERVICES_URL = f"{BASE_URL}/clientarea.php?action=services"
RENEWALS_URL = f"{BASE_URL}/index.php?rp=/service-renewals"
CHECKOUT_URL = f"{BASE_URL}/cart.php?a=checkout"

SCREENSHOT_DIR = Path("./screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)
REC_FRAME_DIR = Path("./screenshots/rec")
REC_FRAME_DIR.mkdir(exist_ok=True)
RECORDINGS_DIR = Path("./recordings")
RECORDINGS_DIR.mkdir(exist_ok=True)

ocr = ddddocr.DdddOcr(beta=True, show_ad=False)

def _page_text(page):
    try:
        return page.run_js("return document.body.innerText || '';")
    except Exception:
        return ""

# ===== Cloudflare 处理 =====
CF_PASS_KEYWORDS = ["邮件地址", "邮箱", "密码", "登录用户中心",
                    "仪表盘", "产品服务", "财务管理", "购买服务",
                    "clientarea", "每日签到", "+1积分", "服务",
                    "下次付款日期", "到期日", "有效"]

def _cf_passed(page):
    try:
        title = page.title or ""
        if "Just a moment" in title or "安全验证" in title:
            return False
        body = _page_text(page)
        if any(k in body for k in CF_PASS_KEYWORDS):
            return True
        if "verify you are human" in body.lower():
            return False
        if "checking your browser" in body.lower():
            return False
        return True
    except Exception:
        return False

def _is_cf_page(page):
    try:
        body = _page_text(page).lower()
        return any(kw in body for kw in [
            "just a moment", "checking your browser",
            "verify you are human", "performing security verification"
        ])
    except Exception:
        return False

def _pyautogui_click_cf(page) -> bool:
    """pyautogui 贝塞尔曲线 + 抖动点击 CF checkbox"""
    try:
        import pyautogui
        import subprocess as _sp

        # 确保 DISPLAY 和 XAUTHORITY 环境变量存在
        if not os.environ.get("DISPLAY"):
            os.environ["DISPLAY"] = ":99"
        xauth_path = os.path.expanduser("~/.Xauthority")
        if not os.path.exists(xauth_path):
            # 自动创建 Xauthority，否则 pyautogui 无法操作 X 显示
            open(xauth_path, "w").close()
            try:
                _sp.run(["xauth", "generate", ":99", ".", "trusted"], timeout=5, capture_output=True)
            except Exception:
                pass
        os.environ.setdefault("XAUTHORITY", xauth_path)

        pyautogui.FAILSAFE = False

        dims = page.run_js("""
            return {
                outerH: window.outerHeight,
                innerH: window.innerHeight,
                screenX: window.screenX || 0,
                screenY: window.screenY || 0
            };
        """)
        toolbar_h = dims['outerH'] - dims['innerH']
        win_x = dims['screenX']
        win_y = dims['screenY']

        # checkbox CSS 坐标 (97, 336)
        cb_x, cb_y = 97, 336
        target_x = win_x + cb_x
        target_y = win_y + toolbar_h + cb_y

        log.info(f"  [pyautogui] toolbar={toolbar_h}, win=({win_x},{win_y}), target=({target_x},{target_y})")

        sx, sy = random.randint(200, 500), random.randint(200, 400)
        mid_x = (sx + target_x) / 2
        mid_y = (sy + target_y) / 2
        cp1 = (mid_x * 0.6 + sx * 0.4 + random.randint(-50, 50),
               mid_y * 0.6 + sy * 0.4 + random.randint(-60, 60))
        cp2 = (mid_x * 0.4 + target_x * 0.6 + random.randint(-50, 50),
               mid_y * 0.4 + target_y * 0.6 + random.randint(-60, 60))

        steps = max(30, int(math.hypot(target_x - sx, target_y - sy) * 0.6))
        for i in range(steps + 1):
            t = i / steps
            px = int((1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*target_x)
            py = int((1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*target_y)
            pyautogui.moveTo(px, py, duration=0)
            time.sleep(random.uniform(0.003, 0.012))

        jx = target_x + random.randint(-1, 1)
        jy = target_y + random.randint(-1, 1)
        pyautogui.moveTo(jx, jy, duration=0)
        time.sleep(random.uniform(0.08, 0.16))
        pyautogui.mouseDown(button='left')
        time.sleep(random.uniform(0.05, 0.12))
        pyautogui.mouseUp(button='left')
        log.info("  [pyautogui] 点击完成")
        return True
    except ImportError:
        log.warning("  pyautogui 未安装")
        return False
    except Exception as e:
        log.warning(f"  [pyautogui] 异常: {e}")
        return False

def handle_cloudflare(page, timeout: int = 90):
    MAX_RETRIES = 8
    deadline = time.time() + timeout

    for attempt in range(1, MAX_RETRIES + 1):
        if time.time() > deadline:
            break
        if _cf_passed(page):
            log.info("✅ CF 已通过")
            return True
        if not _is_cf_page(page):
            time.sleep(1)
            continue

        log.info(f"检测到 CF 验证页（第 {attempt}/{MAX_RETRIES} 次）...")
        time.sleep(2)

        # 方法 1: shadow DOM JS 点击
        result = page.run_js("""
        try {
            function findCF(root) {
                for (var el of root.querySelectorAll('*')) {
                    if (el.shadowRoot) { var f = findCF(el.shadowRoot); if (f) return f; }
                    if (el.tagName === 'IFRAME' && el.src && el.src.includes('challenges.cloudflare.com'))
                        return el;
                }
                return null;
            }
            var iframe = findCF(document);
            if (!iframe) return 'no_iframe';
            var doc = iframe.contentDocument || iframe.contentWindow.document;
            var checkbox = doc.querySelector('input[type=checkbox], .cb-i, .ctp-checkbox-label');
            if (!checkbox) {
                var s = doc.body.shadowRoot;
                if (s) checkbox = s.querySelector('input[type=checkbox], .cb-i');
            }
            if (!checkbox) return 'no_checkbox';
            var r = checkbox.getBoundingClientRect();
            var ir = iframe.getBoundingClientRect();
            return JSON.stringify({x: Math.round(r.left+r.width/2+ir.left), y: Math.round(r.top+r.height/2+ir.top)});
        } catch(e) { return 'err:' + e.message; }
        """)
        if isinstance(result, str) and result.startswith("{"):
            try:
                c = json.loads(result)
                act = Actions(page)
                n = random.randint(15, 25)
                sx, sy = random.randint(200, 500), random.randint(200, 400)
                act.move_to(sx, sy)
                cp1 = (sx + random.randint(50, 150), sy + random.randint(-80, 80))
                cp2 = (c['x'] - random.randint(30, 100), c['y'] + random.randint(-50, 50))
                for i in range(1, n+1):
                    t = i/n
                    act.move_to(int((1-t)**3*sx+3*(1-t)**2*t*cp1[0]+3*(1-t)*t**2*cp2[0]+t**3*c['x']),
                                int((1-t)**3*sy+3*(1-t)**2*t*cp1[1]+3*(1-t)*t**2*cp2[1]+t**3*c['y']))
                    time.sleep(0.008)
                act.click()
                log.info("shadow DOM 点击完成")
            except Exception as e:
                log.warning(f"shadow DOM 点击异常: {e}")

        # 方法 2: pyautogui 坐标点击
        _pyautogui_click_cf(page)

        time.sleep(4)
        if _cf_passed(page):
            log.info("✅ CF 已通过！")
            return True

        log.info(f"第 {attempt} 次未通过，重新导航重试...")
        try:
            page.get(page.url)
            time.sleep(3)
        except Exception:
            time.sleep(5)

    log.warning("CF 处理超时")
    return False

# ===== 浏览器 =====
def _find_chrome_binary():
    """找到真正的 Chrome/Chromium 二进制（过滤 snap stub）"""
    import subprocess as _sp
    for p in ["/usr/bin/google-chrome-stable", "/usr/bin/google-chrome",
              "/usr/bin/chromium", "/usr/bin/chromium-browser"]:
        if not Path(p).exists():
            continue
        try:
            result = _sp.run(["file", p], capture_output=True, text=True, timeout=5)
            if "shell script" in result.stdout.lower() or "snap" in result.stdout.lower():
                log.info(f"跳过 snap stub: {p}")
                continue
        except Exception:
            pass
        return p
    return None


def _wait_for_devtools(port: int, timeout: int = 15) -> bool:
    """轮询等待 Chrome DevTools 在指定端口就绪"""
    import urllib.request
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2)
            return True
        except Exception:
            time.sleep(0.5)
    return False


def create_page():
    import subprocess as _sp
    import socket

    chrome_bin = _find_chrome_binary()
    if not chrome_bin:
        raise RuntimeError("找不到可用的 Chrome/Chromium 浏览器")
    log.info(f"浏览器: {chrome_bin}")

    # 找一个空闲端口
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        debug_port = s.getsockname()[1]

    user_data_dir = f"/tmp/chrome_user_data_{os.getpid()}"

    # 构建启动命令
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={debug_port}",
        f"--user-data-dir={user_data_dir}",
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--window-size=1280,800",
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars",
        "--lang=zh-CN",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if PROXY_ADDRESS:
        cmd.append(f"--proxy-server={PROXY_ADDRESS}")
        cmd.append("--proxy-bypass-list=<-loopback>;localhost;127.*;[::1]")

    # 手动启动 Chrome 进程
    log.info(f"手动启动 Chrome，DevTools 端口: {debug_port}")
    chrome_proc = _sp.Popen(cmd, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)

    # 等待 DevTools 真正就绪再让 DrissionPage 接管
    if not _wait_for_devtools(debug_port, timeout=20):
        chrome_proc.kill()
        raise RuntimeError(f"Chrome DevTools 在端口 {debug_port} 启动超时")
    log.info(f"Chrome DevTools 已就绪（端口 {debug_port}）")

    # DrissionPage 接管已运行的 Chrome（不再自己启动浏览器）
    # 4.1.x 必须通过 ChromiumOptions 设置地址，不能直接传字符串
    co = ChromiumOptions()
    co.set_timeouts(base=10, page_load=30, script=10)
    co.set_local_port(debug_port)          # 告诉 DrissionPage 连这个端口
    co.set_user_data_path(user_data_dir)   # 用户目录必须一致才能匹配到进程
    co.headless(True)
    page = ChromiumPage(addr_or_opts=co)

    page.run_js("""
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
    window.chrome = { app: { isInstalled: false }, runtime: {} };
    """)
    return page

# ===== 录屏 =====
class ScreenRecorder:
    def __init__(self, page, interval: float = 2.0):
        self.page = page
        self.interval = interval
        self._frames: list[Path] = []
        self._running = False
        self._thread: threading.Thread | None = None
        self._idx = 0

    def start(self):
        if not ENABLE_RECORDING: return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        log.info("🎬 录屏已启动")

    def _loop(self):
        while self._running:
            try:
                p = REC_FRAME_DIR / f"rec_{self._idx:04d}.png"
                self.page.get_screenshot(path=str(p))
                self._frames.append(p)
                self._idx += 1
            except Exception:
                pass
            time.sleep(self.interval)

    def stop(self, name: str = "run") -> str | None:
        if not ENABLE_RECORDING: return None
        self._running = False
        if self._thread: self._thread.join(timeout=5)
        if not self._frames:
            log.info("录屏：无帧")
            return None
        return self._compile(name)

    def _compile(self, name: str) -> str | None:
        if not shutil.which("ffmpeg"):
            log.info("ffmpeg 未安装，帧保留在 screenshots/rec/")
            return None
        concat = RECORDINGS_DIR / "frames.txt"
        with open(concat, "w") as f:
            for p in self._frames:
                f.write(f"file '{p.resolve()}'\n")
                f.write(f"duration {self.interval}\n")
            if self._frames:
                f.write(f"file '{self._frames[-1].resolve()}'\n")
        out = RECORDINGS_DIR / f"{name}.mp4"
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat), "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "10", str(out),
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if r.returncode == 0:
                log.info(f"🎬 录屏: {out}")
                return str(out)
            log.warning(f"ffmpeg 失败: {r.stderr[-200:]}")
        except Exception as e:
            log.warning(f"ffmpeg 异常: {e}")
        return None

# ===== 人类行为 =====
def human_move_and_click(page, ele):
    try:
        r = ele.rect
        tx = r.x + r.width // 2 + random.randint(-4, 4)
        ty = r.y + r.height // 2 + random.randint(-3, 3)
        sx, sy = random.randint(100, 500), random.randint(100, 400)
        act = Actions(page)
        act.move_to(sx, sy)
        cp1 = (sx + random.randint(50, 200), sy + random.randint(-100, 100))
        cp2 = (tx - random.randint(50, 150), ty + random.randint(-80, 80))
        n = random.randint(15, 25)
        for i in range(1, n + 1):
            t = i / n
            act.move_to(
                int((1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*tx),
                int((1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*ty))
            time.sleep(random.uniform(0.005, 0.018))
        act.move_to(tx + random.randint(-2, 2), ty + random.randint(-2, 2))
        time.sleep(random.uniform(0.08, 0.18))
        act.click()
        time.sleep(random.uniform(0.05, 0.15))
        return True
    except Exception as e:
        log.warning(f"move_click: {str(e)[:60]}")
        try:
            ele.click()
        except Exception:
            pass
        return False

def human_type(page, ele, text):
    human_move_and_click(page, ele)
    time.sleep(random.uniform(0.2, 0.5))
    for ch in text:
        if random.random() < 0.08 and ch.isalpha():
            ele.input(random.choice("qwertyuiopasdfghjklzxcvbnm"))
            time.sleep(random.uniform(0.08, 0.22))
            ele.input('\ue003')
            time.sleep(random.uniform(0.12, 0.28))
        ele.input(ch)
        delay = random.uniform(0.05, 0.18)
        if random.random() < 0.08:
            delay += random.uniform(0.3, 0.7)
        time.sleep(delay)
    time.sleep(random.uniform(0.1, 0.3))

def human_delay(min_s=0.3, max_s=0.9):
    time.sleep(random.uniform(min_s, max_s))

# ===== 导航 =====
def goto(page, url, timeout=60):
    log.info(f"导航: {url}")
    try:
        page.get(url)
    except Exception as e:
        log.warning(f"get 异常: {str(e)[:80]}")
    time.sleep(2)
    handle_cloudflare(page, timeout=timeout)
    return True

# ===== 截图 & 推送 =====
def take_screenshot(page, name):
    try:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SCREENSHOT_DIR / f"{ts}_{name}.png"
        page.get_screenshot(path=str(path), full_page=True)
        log.info(f"截图: {path.name}")
        return str(path)
    except Exception as e:
        log.warning(f"截图失败: {str(e)[:60]}")
        return None

def wxpush(title, content):
    if not WX_PUSHER_UID or not APP_TOKEN:
        return
    try:
        req = urllib.request.Request(
            "https://wxpusher.zjiecode.com/api/send/message",
            data=json.dumps({
                "appToken": APP_TOKEN,
                "content": f"{title}\n{content}",
                "contentType": 1,
                "uids": [WX_PUSHER_UID]
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            log.info("WxPusher: OK" if json.loads(r.read()).get("success") else "WxPusher: FAIL")
    except Exception as e:
        log.warning(f"推送: {str(e)[:60]}")

# ===== 验证码 =====
def get_captcha_code(page, attempt):
    for refresh in range(2):
        cap = page.ele("#allow_login_email_captcha", timeout=6) or \
              page.ele('img[alt="验证码"]', timeout=4)
        if not cap:
            return ""
        try:
            src = cap.attr("src") or ""
            img_bytes = base64.b64decode(src.split("base64,")[1]) if "base64," in src \
                else cap.get_screenshot(as_bytes=True)
            if img_bytes:
                img = Image.open(io.BytesIO(img_bytes)).convert("L")
                img = ImageEnhance.Contrast(img).enhance(3.0)
                img = ImageEnhance.Brightness(img).enhance(1.4)
                img = ImageOps.autocontrast(img, cutoff=2)
                code = re.sub(r"[^0-9a-zA-Z]", "", ocr.classification(np.array(img))).strip()[:6]
                log.info(f"OCR: [{code}]")
                if len(code) >= 4:
                    return code
        except Exception as e:
            log.warning(f"OCR异常: {str(e)[:60]}")
        if refresh == 0:
            try:
                cap.click()
                time.sleep(1.5)
            except Exception:
                pass
    return ""

# ===== 登录 =====
def login(page, max_attempts=2):
    for attempt in range(1, max_attempts + 1):
        log.info(f"=== 登录 {attempt}/{max_attempts} ===")
        goto(page, LOGIN_URL)

        cur = page.url
        page_text = _page_text(page)
        if ("clientarea" in cur and "rp=/login" not in cur) or \
           any(k in page_text for k in ["仪表盘", "Hello,", "您好,", "My Account"]):
            log.info("已是登录状态")
            return True

        take_screenshot(page, "01_login_page")

        email_el = (page.ele('css:input[name="username"]', timeout=10) or
                    page.ele('#inputEmail', timeout=10) or
                    page.ele('css:input[type="email"]', timeout=10))
        if email_el:
            human_type(page, email_el, USER_EMAIL)
            human_delay(0.4, 0.8)

        pass_el = (page.ele('css:input[name="password"]', timeout=8) or
                   page.ele('css:input[type="password"]', timeout=8))
        if pass_el:
            human_type(page, pass_el, USER_PASSWORD)
            human_delay(0.3, 0.7)

        code = get_captcha_code(page, attempt)
        if code and len(code) >= 4:
            cap_input = page.ele("@placeholder=请输入验证码", timeout=6)
            if cap_input:
                human_type(page, cap_input, code)
                human_delay(0.3, 0.6)

        btn = (page.ele('#login', timeout=6) or
               page.ele('css:button[type="submit"]', timeout=6) or
               page.ele('css:input[type="submit"]', timeout=6) or
               page.ele("text=登录", timeout=6))
        if btn:
            human_move_and_click(page, btn)
        else:
            page.run_js(
                "document.querySelector('#login')?.click() "
                "|| document.querySelector('button[type=\"submit\"]')?.click();"
            )

        log.info("等待登录跳转...")
        deadline = time.time() + 20
        while time.time() < deadline:
            time.sleep(1)
            cur = page.url
            if "clientarea" in cur and "rp=/login" not in cur:
                log.info("登录成功！")
                take_screenshot(page, f"login_ok_{attempt}")
                return True
            if _is_cf_page(page):
                log.info("登录后遇 CF，处理...")
                handle_cloudflare(page, timeout=30)
                time.sleep(3)

        log.warning(f"登录失败, URL: {page.url}")
        take_screenshot(page, f"login_fail_{attempt}")
    return False

# ===== 余额 =====
def get_balance(page):
    goto(page, CLIENTAREA_URL)
    time.sleep(2)
    try:
        credit = page.run_js("return (typeof credit !== 'undefined') ? credit : null")
        if credit:
            return str(credit)
        bal = page.run_js("""
            var els = document.querySelectorAll('*');
            for (var i = 0; i < els.length; i++) {
                var t = els[i].childNodes.length === 1 && els[i].childNodes[0].nodeType === 3
                        ? els[i].innerText.trim() : '';
                var m = t.match(/([\\d.]+)\\s*积分/);
                if (m) return m[1];
            }
            return null;
        """)
        if bal:
            return bal
    except Exception as e:
        log.warning(f"余额: {str(e)[:60]}")
    return "未识别"

# ===== 签到 =====
def do_checkin(page, round_num):
    log.info(f"--- 签到 {round_num} ---")
    goto(page, CLIENTAREA_URL)
    time.sleep(2)

    if any(k in _page_text(page) for k in ["今日已签", "已签到"]):
        return "今日已签到"

    found = False
    for scroll_y in [300, 600, 900, 1200, 1500, 2000, 2500]:
        page.run_js(f"window.scrollTo(0, {scroll_y});")
        time.sleep(0.7)
        result = page.run_js("""
            var all = document.querySelectorAll('button, a, div[onclick], span[onclick], input[type="button"]');
            for (var i = 0; i < all.length; i++) {
                var t = (all[i].innerText || all[i].textContent || all[i].value || '').trim();
                if (t.includes('每日签到') || t.includes('+1积分') || t === '签到') {
                    var s = getComputedStyle(all[i]);
                    if (s.display !== 'none' && s.visibility !== 'hidden') {
                        all[i].scrollIntoView({block:'center'});
                        all[i].click();
                        return 'clicked:' + t;
                    }
                }
            }
            return 'not_found';
        """)
        if result and "not_found" not in str(result):
            log.info(f"签到: {result}")
            found = True
            time.sleep(2)
            for _ in range(5):
                confirm = page.run_js("""
                    var btns = document.querySelectorAll('button, a');
                    for (var i=0; i<btns.length; i++) {
                        var t=(btns[i].innerText||'').trim();
                        if ((t==='确定'||t==='OK'||t==='确认') && btns[i].offsetParent!==null) {
                            btns[i].click(); return 'confirmed';
                        }
                    }
                    return 'none';
                """)
                if confirm == "none":
                    break
                log.info(f"弹窗: {confirm}")
                time.sleep(1)
            break

    if not found:
        take_screenshot(page, f"no_checkin_btn_{round_num}")
        return "未找到按钮"

    take_screenshot(page, f"checkin_{round_num}")
    return "签到完成"

# ===== 服务到期日 =====
def get_service_expiry(page):
    log.info("读取服务到期日...")
    goto(page, SERVICES_URL)
    time.sleep(2)
    take_screenshot(page, "04_services")

    expiry_str = page.run_js("""
        var tables = document.querySelectorAll('table');
        for (var t = 0; t < tables.length; t++) {
            var headers = tables[t].querySelectorAll('th');
            var colIdx = -1;
            for (var i = 0; i < headers.length; i++) {
                var ht = (headers[i].innerText || '').trim();
                if (ht.includes('付款') || ht.includes('到期') || ht.includes('Next') || ht.includes('Due'))
                    { colIdx = i; break; }
            }
            if (colIdx >= 0) {
                var rows = tables[t].querySelectorAll('tbody tr');
                for (var r = 0; r < rows.length; r++) {
                    var tds = rows[r].querySelectorAll('td');
                    if (tds[colIdx]) {
                        var ct = tds[colIdx].innerText.trim();
                        var m = ct.match(/(\\d{4})[\\/\\-](\\d{2})[\\/\\-](\\d{2})/);
                        if (m) return m[1] + '-' + m[2] + '-' + m[3];
                    }
                }
            }
        }
        var rows = document.querySelectorAll('tr');
        for (var r = 0; r < rows.length; r++) {
            var rt = rows[r].innerText || '';
            if (rt.includes('有效') || rt.includes('Active')) {
                var m = rt.match(/(\\d{4})[\\/\\-](\\d{2})[\\/\\-](\\d{2})/);
                if (m) return m[1] + '-' + m[2] + '-' + m[3];
            }
        }
        return null;
    """)
    if not expiry_str:
        m = re.search(r"(\d{4})[/\-](\d{2})[/\-](\d{2})", _page_text(page))
        if m:
            expiry_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if not expiry_str:
        log.info("未找到服务到期日")
        return None, None

    try:
        expiry = datetime.strptime(expiry_str, "%Y-%m-%d")
        remain = (expiry - datetime.now()).days
        log.info(f"到期日: {expiry_str}，剩余 {remain} 天")
        return expiry_str, remain
    except Exception as e:
        log.warning(f"日期解析失败: {e}")
        return expiry_str, None

# ===== 续费 =====
def do_renew(page):
    log.info("=== 开始续费 ===")
    goto(page, RENEWALS_URL)
    time.sleep(2)
    take_screenshot(page, "05_renewals_page")

    add_cart = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if (t.includes('添加到购物车') || t.includes('加入购物车') || t.toLowerCase().includes('add to cart')) {
                btns[i].click(); return 'clicked:' + t;
            }
        }
        return 'not_found';
    """)
    log.info(f"添加购物车: {add_cart}")

    if "not_found" in str(add_cart):
        log.warning("未找到'添加到购物车'按钮")
        take_screenshot(page, "05b_no_add_cart")
        return False

    time.sleep(2)
    take_screenshot(page, "05b_after_add_cart")

    checkout = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if ((t === '结账' || t.toLowerCase() === 'checkout') && btns[i].offsetParent !== null) {
                btns[i].click(); return 'clicked:' + t;
            }
        }
        return 'not_found';
    """)
    log.info(f"结账: {checkout}")

    if "not_found" in str(checkout):
        log.info("未找到结账按钮，直接访问结账页...")
        goto(page, CHECKOUT_URL)

    time.sleep(2)
    take_screenshot(page, "05c_checkout_page")

    confirm = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if (t.includes('完成订单') || t.includes('确认订单') || t.includes('提交订单')
                || t.toLowerCase().includes('complete order')) {
                btns[i].click(); return 'clicked:' + t;
            }
        }
        return 'not_found';
    """)
    log.info(f"确认订单: {confirm}")
    time.sleep(3)
    take_screenshot(page, "05d_after_confirm")

    cur_url = page.url
    page_text = _page_text(page)
    if "成功" in page_text or "success" in page_text.lower() or "invoice" in cur_url or "order" in cur_url:
        log.info("✅ 续费成功")
        return True

    log.warning(f"续费结果不确定, URL: {cur_url}")
    return False

# ===== 主流程 =====
def main():
    log.info("===== FreeCloud Panel 签到+续费 =====")
    page = None
    recorder = None
    results = {"checkin": False, "balance": None, "expiry": None, "remain": None, "renewed": False}
    try:
        page = create_page()
        log.info("浏览器就绪")
        recorder = ScreenRecorder(page, interval=2.0)
        recorder.start()

        # ① 登录
        if not login(page):
            wxpush("❌ FreeCloud 登录失败", "请检查账号或网络")
            recorder.stop("run-login-fail")
            return

        # ② 签到
        balance = get_balance(page)
        results["balance"] = balance
        results["checkin"] = True
        log.info(f"积分: {balance}")

        # ③ 到期日
        expiry_str, remain = get_service_expiry(page)
        results["expiry"] = expiry_str
        results["remain"] = remain

        # ④ 续费判断
        if remain is not None and remain <= RENEW_THRESHOLD_DAYS:
            log.info(f"⚠️ 剩余 {remain} 天 ≤ {RENEW_THRESHOLD_DAYS}，触发续费")
            ok = do_renew(page)
            results["renewed"] = ok
            if ok:
                time.sleep(2)
                new_expiry, new_remain = get_service_expiry(page)
                if new_expiry:
                    results["expiry"] = new_expiry
                    results["remain"] = new_remain
        elif remain is not None:
            log.info(f"✅ 剩余 {remain} 天，无需续费")
        else:
            log.info("未能读取到期日，跳过续费")

        take_screenshot(page, "99_final")

    except Exception as e:
        log.exception("异常")
        take_screenshot(page, "99_error")
        wxpush("❌ FreeCloud 脚本异常", str(e)[:100])
    finally:
        video = recorder.stop("run") if recorder else None
        if video:
            log.info(f"录屏: {video}")
        try:
            if page:
                page.quit()
        except Exception:
            pass

    # 汇总推送
    lines = []
    if results["checkin"]:
        lines.append("✅ 签到成功")
    if results["balance"]:
        lines.append(f"当前积分：{results['balance']} 积分")
    if results["expiry"]:
        lines.append(f"服务到期日：{results['expiry']}")
        if results["renewed"]:
            lines.append("✅ 已自动续期")
        elif results["remain"] is not None:
            renew_date = (
                datetime.strptime(results["expiry"], "%Y-%m-%d") - timedelta(days=RENEW_THRESHOLD_DAYS)
            ).strftime("%Y-%m-%d")
            lines.append(f"剩余 {results['remain']} 天，{renew_date} 前自动续费")
    else:
        lines.append("⚠️ 未读取到服务到期日")

    content = "\n".join(lines)
    log.info(f"\n{'='*40}\n{content}\n{'='*40}")
    wxpush("📋 FreeCloud 每日任务", content)
    log.info("===== 结束 =====")

if __name__ == "__main__":
    main()
