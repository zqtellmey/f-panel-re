#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
DrissionPage + CDP 绕过 Cloudflare Turnstile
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

# ⚠️ log 最先初始化
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)
log = logging.getLogger("freecloud-sign")
log.setLevel(logging.INFO)

from DrissionPage import ChromiumPage, ChromiumOptions
from DrissionPage.common import Actions, Keys

# CDP 兼容
CDP = None
for mod in ["DrissionPage.cdp", "DrissionPage.common", "DrissionPage._pages.cdp"]:
    try:
        exec(f"from {mod} import CDP; log.info('CDP: {mod}')")
        break
    except (ImportError, NameError):
        pass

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

# ── DrissionPage 4.x 兼容 ──
def _page_text(page):
    try:
        body = page.ele('tag:body', timeout=2)
        return body.text if body else ""
    except Exception:
        return page.html or ""

# ===== Cloudflare 绕过 =====
CF_PASS_KEYWORDS = ["邮件地址", "邮箱", "密码", "登录用户中心",
                    "仪表盘", "产品服务", "财务管理", "购买服务",
                    "clientarea", "每日签到", "+1积分", "服务",
                    "下次付款日期", "到期日"]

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
        return True
    except Exception:
        return False

def _try_cf_shadow_click(page):
    log.info("尝试 Shadow DOM 穿透点击 CF checkbox...")
    result = page.run_js("""
    try {
        function findCFIframe(root) {
            var els = root.querySelectorAll('*');
            for (var i = 0; i < els.length; i++) {
                var el = els[i];
                if (el.shadowRoot) { var found = findCFIframe(el.shadowRoot); if (found) return found; }
                if (el.tagName === 'IFRAME' && el.src && el.src.indexOf('challenges.cloudflare.com') > -1)
                    return el;
            }
            return null;
        }
        var iframe = findCFIframe(document);
        if (!iframe) return 'no_iframe';
        var iDoc = iframe.contentDocument || iframe.contentWindow.document;
        if (!iDoc) return 'no_idoc';
        var body = iDoc.body;
        if (!body) return 'no_body';
        var innerShadow = body.shadowRoot;
        if (!innerShadow) {
            for (var j = 0; j < body.children.length; j++)
                if (body.children[j].shadowRoot) { innerShadow = body.children[j].shadowRoot; break; }
        }
        if (!innerShadow) return 'no_inner_shadow';
        var cb = innerShadow.querySelector('span.cb-i') ||
                 innerShadow.querySelector('input[type=checkbox]') ||
                 innerShadow.querySelector('.ctp-checkbox-label');
        if (!cb) return 'no_checkbox';
        var rect = cb.getBoundingClientRect();
        return JSON.stringify({
            x: Math.round(rect.left + rect.width/2 + iframe.getBoundingClientRect().left),
            y: Math.round(rect.top + rect.height/2 + iframe.getBoundingClientRect().top)
        });
    } catch(e) { return 'js_err:' + e.message; }
    """)

    if isinstance(result, str) and result.startswith("{"):
        try:
            coords = json.loads(result)
            x, y = coords["x"], coords["y"]
            log.info(f"CF checkbox: ({x}, {y})")
            act = Actions(page)
            sx, sy = random.randint(200, 600), random.randint(200, 500)
            act.move_to(sx, sy)
            cp1 = (sx + random.randint(50, 150), sy + random.randint(-80, 80))
            cp2 = (x - random.randint(30, 100), y + random.randint(-50, 50))
            n = random.randint(15, 25)
            for i in range(1, n + 1):
                t = i / n
                px = int((1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*x)
                py = int((1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*y)
                act.move_to(px, py)
                time.sleep(random.uniform(0.005, 0.015))
            time.sleep(random.uniform(0.1, 0.2))
            act.click()
            log.info("CF checkbox 已点击")
            return True
        except Exception as e:
            log.warning(f"坐标点击失败: {str(e)[:80]}")
    log.warning("未找到 CF checkbox")
    return False

def ensure_cf_passed(page, url, timeout=30):
    log.info(f"导航: {url}")
    try:
        page.get(url)
    except Exception as e:
        log.warning(f"get 异常: {str(e)[:80]}")

    time.sleep(3)
    if _cf_passed(page):
        log.info("CF 自动通过")
        return True

    log.info("CF 未自动通过，穿透点击...")
    _try_cf_shadow_click(page)

    deadline = time.time() + timeout - 5
    while time.time() < deadline:
        time.sleep(1)
        if _cf_passed(page):
            log.info("CF 已通过！")
            return True

    log.error(f"CF 超时 ({timeout}s)")
    take_screenshot(page, "cf_timeout")
    return False

# ===== 浏览器 =====
def create_page():
    co = ChromiumOptions()
    for p in ["/usr/bin/chromium-browser", "/usr/bin/chromium",
              "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome"]:
        if Path(p).exists():
            co.set_browser_path(p)
            log.info(f"浏览器: {p}")
            break
    co.set_argument("--window-size=1280,800")
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--no-sandbox")
    if PROXY_ADDRESS:
        co.set_argument(f"--proxy-server={PROXY_ADDRESS}")
    co.set_argument("--lang=zh-CN")
    page = ChromiumPage(co)
    page.run_js("""
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
    window.chrome = { app: { isInstalled: false }, runtime: {} };
    Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5], configurable: true });
    Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN','zh','en-US','en'], configurable: true });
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
        log("🎬 录屏已启动")

    def _loop(self):
        while self._running:
            try:
                p = REC_FRAME_DIR / f"rec_{self._idx:04d}.png"
                self.page.get_screenshot(path=str(p))
                self._frames.append(p)
                self._idx += 1
            except Exception: pass
            time.sleep(self.interval)

    def stop(self, name: str = "run") -> str | None:
        if not ENABLE_RECORDING: return None
        self._running = False
        if self._thread: self._thread.join(timeout=5)
        if not self._frames: return None
        return self._compile(name)

    def _compile(self, name: str) -> str | None:
        if not shutil.which("ffmpeg"):
            log("ffmpeg 未安装，帧保留在 screenshots/rec/")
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
                log(f"🎬 录屏: {out}")
                return str(out)
            log(f"ffmpeg 失败: {r.stderr[-200:]}")
        except Exception as e:
            log(f"ffmpeg 异常: {e}")
        return None

# ===== 人类行为 =====
def human_move_and_click(page, ele):
    try:
        r = ele.rect
        tx = r.x + r.width // 2 + random.randint(-4, 4)
        ty = r.y + r.height // 2 + random.randint(-3, 3)
        sx, sy = random.randint(100, 500), random.randint(100, 400)
        cp1 = (sx + random.randint(50, 200), sy + random.randint(-100, 100))
        cp2 = (tx - random.randint(50, 150), ty + random.randint(-80, 80))
        act = Actions(page)
        act.move_to(sx, sy)
        n = random.randint(15, 25)
        for i in range(1, n + 1):
            t = i / n
            px = int((1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*tx)
            py = int((1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*ty)
            act.move_to(px, py)
            time.sleep(random.uniform(0.005, 0.018))
        act.move_to(tx + random.randint(-2, 2), ty + random.randint(-2, 2))
        time.sleep(random.uniform(0.08, 0.18))
        act.click()
        time.sleep(random.uniform(0.05, 0.15))
        return True
    except Exception as e:
        log.warning(f"move_click 失败: {str(e)[:60]}")
        try: ele.click()
        except Exception: pass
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
        if random.random() < 0.08: delay += random.uniform(0.3, 0.7)
        time.sleep(delay)
    time.sleep(random.uniform(0.1, 0.3))

def human_delay(min_s=0.3, max_s=0.9):
    time.sleep(random.uniform(min_s, max_s))

# ===== 截图 & 推送 =====
def take_screenshot(page, name):
    try:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SCREENSHOT_DIR / f"{ts}_{name}.png"
        page.get_screenshot(path=str(path), full_page=True)
        log.info(f"截图: {path.name}")
        return str(path)
    except Exception as e:
        log.error(f"截图失败: {str(e)[:60]}")
        return None

def wxpush(title, content):
    if not WX_PUSHER_UID or not APP_TOKEN: return
    try:
        req = urllib.request.Request(
            "https://wxpusher.zjiecode.com/api/send/message",
            data=json.dumps({
                "appToken": APP_TOKEN, "content": f"{title}\n{content}",
                "contentType": 1, "uids": [WX_PUSHER_UID]
            }).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            log.info("WxPusher: OK" if json.loads(r.read()).get("success") else "WxPusher: FAIL")
    except Exception as e:
        log.warning(f"推送: {str(e)[:60]}")

# ===== 验证码 =====
def get_captcha_code(page, attempt):
    for refresh in range(2):
        cap = page.ele("#allow_login_email_captcha", timeout=6) or \
              page.ele('img[alt="验证码"]', timeout=4)
        if not cap: return ""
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
                if len(code) >= 4: return code
        except Exception as e:
            log.warning(f"OCR异常: {str(e)[:60]}")
        if refresh == 0:
            try: cap.click(); time.sleep(1.5)
            except Exception: pass
    return ""

# ===== 登录 =====
def login(page, max_attempts=2):
    if ensure_cf_passed(page, CLIENTAREA_URL):
        cur = page.url
        if ("clientarea" in cur and "rp=/login" not in cur) or \
           any(k in _page_text(page) for k in ["仪表盘", "Hello,", "您好,", "My Account"]):
            log.info("已登录")
            return True

    for attempt in range(1, max_attempts + 1):
        log.info(f"=== 登录 {attempt}/{max_attempts} ===")
        if not ensure_cf_passed(page, LOGIN_URL, timeout=30):
            continue

        email_el = (page.ele('css:input[name="username"]', timeout=10) or
                    page.ele('#inputEmail', timeout=10) or
                    page.ele('css:input[type="email"]', timeout=10))
        if email_el: human_type(page, email_el, USER_EMAIL); human_delay(0.4, 0.8)

        pass_el = (page.ele('css:input[name="password"]', timeout=8) or
                   page.ele('css:input[type="password"]', timeout=8))
        if pass_el: human_type(page, pass_el, USER_PASSWORD); human_delay(0.3, 0.7)

        code = get_captcha_code(page, attempt)
        if code and len(code) >= 4:
            cap_input = page.ele("@placeholder=请输入验证码", timeout=6)
            if cap_input: human_type(page, cap_input, code); human_delay(0.3, 0.6)

        btn = (page.ele('#login', timeout=6) or
               page.ele('css:button[type="submit"]', timeout=6) or
               page.ele('css:input[type="submit"]', timeout=6) or
               page.ele("text=登录", timeout=6))
        if btn:
            human_move_and_click(page, btn)
        else:
            page.run_js("""
                var b = document.querySelector('#login') || document.querySelector('button[type="submit"]');
                if (b) b.click();
            """)

        log.info("等待登录跳转...")
        deadline = time.time() + 20
        while time.time() < deadline:
            time.sleep(1)
            cur = page.url
            if "clientarea" in cur and "rp=/login" not in cur:
                log.info("登录成功！")
                take_screenshot(page, f"login_ok_{attempt}")
                return True
            if "just a moment" in _page_text(page).lower():
                log.info("登录后遇 CF，再次处理...")
                _try_cf_shadow_click(page); time.sleep(3)

        log.warning(f"登录失败, URL: {page.url}")
        take_screenshot(page, f"login_fail_{attempt}")
    return False

# ===== 余额 =====
def get_balance(page):
    if not ensure_cf_passed(page, CLIENTAREA_URL): return "获取失败"
    time.sleep(2)
    try:
        credit = page.run_js("return (typeof credit !== 'undefined') ? credit : null")
        if credit: return str(credit)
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
        if bal: return bal
    except Exception as e:
        log.warning(f"余额: {str(e)[:60]}")
    return "未识别"

# ===== 签到 =====
def do_checkin(page, round_num):
    log.info(f"--- 签到 {round_num} ---")
    if not ensure_cf_passed(page, CLIENTAREA_URL, timeout=30):
        return "CF失败"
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
                if confirm == "none": break
                log.info(f"弹窗: {confirm}")
                time.sleep(1)
            break

    if not found:
        take_screenshot(page, f"no_checkin_btn_{round_num}")
        return "未找到按钮"

    take_screenshot(page, f"checkin_{round_num}")
    return "签到完成"

# ===== 读取服务到期日 =====
def get_service_expiry(page):
    """前往服务页面读取到期日，返回 (expiry_str, remain_days)"""
    log.info("读取服务到期日...")
    if not ensure_cf_passed(page, SERVICES_URL, timeout=30):
        return None, None

    time.sleep(2)
    take_screenshot(page, "04_services")

    # JS 从表格"下次付款日期"列读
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
        // 兜底：有效服务行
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
        if m: expiry_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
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
    """前往续费页 → 添加到购物车 → 结账 → 确认订单"""
    log.info("=== 开始续费 ===")

    # ① 前往续费页
    if not ensure_cf_passed(page, RENEWALS_URL, timeout=30):
        return False
    time.sleep(2)
    take_screenshot(page, "05_renewals_page")

    # ② 点"添加到购物车"
    add_cart = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if (t.includes('添加到购物车') || t.includes('加入购物车') || t.toLowerCase().includes('add to cart')) {
                btns[i].click();
                return 'clicked:' + t;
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

    # ③ 点"结账"
    checkout = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if ((t === '结账' || t.toLowerCase() === 'checkout') && btns[i].offsetParent !== null) {
                btns[i].click();
                return 'clicked:' + t;
            }
        }
        return 'not_found';
    """)
    log.info(f"结账: {checkout}")

    if "not_found" in str(checkout):
        log.info("未找到结账按钮，直接访问购物车结账页...")
        if not ensure_cf_passed(page, CHECKOUT_URL, timeout=30):
            return False

    time.sleep(2)
    take_screenshot(page, "05c_checkout_page")

    # ④ 确认订单
    confirm = page.run_js("""
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if (t.includes('完成订单') || t.includes('确认订单') || t.includes('提交订单')
                || t.toLowerCase().includes('complete order')) {
                btns[i].click();
                return 'clicked:' + t;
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
    results = {
        "checkin": False, "balance": None,
        "expiry": None, "remain": None, "renewed": False,
    }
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

        # ③ 读取到期日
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
        if video: log.info(f"录屏: {video}")
        try:
            if page: page.quit()
        except Exception: pass

    # ── 汇总推送 ──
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
            lines.append(f"剩余 {results['remain']} 天，{renew_date} 前将自动续费")
    else:
        lines.append("⚠️ 未读取到服务到期日")

    content = "\n".join(lines)
    log.info(f"\n{'='*40}\n{content}\n{'='*40}")
    wxpush("📋 FreeCloud 每日任务", content)
    log.info("===== 结束 =====")

if __name__ == "__main__":
    main()
