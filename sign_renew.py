# NAT Freecloud 自动签到 - 终极修复版 v5
import re
import time
import os
import json
import base64
import logging
import random
import math
import numpy as np
import urllib.request
from pathlib import Path
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from PIL import Image, ImageEnhance, ImageOps
import io
import ddddocr

# ===== ⚠️ 先初始化 log，再导入其他模块 =====
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)
log = logging.getLogger("freecloud-sign")
log.setLevel(logging.INFO)

# ===== 导入 DrissionPage + CDP 兼容处理 =====
from DrissionPage import ChromiumPage, ChromiumOptions
from DrissionPage.common import Actions, Keys

# CDP 模块 — 兼容所有版本
CDP = None
try:
    from DrissionPage.cdp import CDP
    log.info("CDP: from DrissionPage.cdp")
except ImportError:
    pass

if CDP is None:
    try:
        from DrissionPage.common import CDP
        log.info("CDP: from DrissionPage.common")
    except ImportError:
        pass

if CDP is None:
    try:
        from DrissionPage._pages.cdp import CDP
        log.info("CDP: from DrissionPage._pages.cdp")
    except ImportError:
        pass

if CDP is None:
    # 4.1.x: ChromiumPage 自带 cdp 属性，不需要单独导入
    log.warning("无法导入 CDP 类，将使用 page.cdp 属性（DrissionPage 4.1+）")

# ===== 配置区域 =====
USER_EMAIL = os.getenv("EMAIL") or os.getenv("USER_EMAIL")
USER_PASSWORD = os.getenv("PASSWORD") or os.getenv("USER_PASSWORD")
PROXY_ADDRESS = os.getenv("PROXY", "socks5://127.0.0.1:10808")
WX_PUSHER_UID = os.getenv("WXPUSHER_UID", "")
APP_TOKEN = os.getenv("WXPUSHER_TOKEN", "")

BASE_URL = "https://nat.freecloud.ltd"
LOGIN_URL = f"{BASE_URL}/login"
CLIENT_URL = f"{BASE_URL}/clientarea"
SIGN_URL = f"{BASE_URL}/addons?_plugin=19&_controller=index&_action=index"

SCREENSHOT_DIR = Path("./screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)
RECORDINGS_DIR = Path("./recordings")
RECORDINGS_DIR.mkdir(exist_ok=True)

ocr = ddddocr.DdddOcr(beta=True, show_ad=False)

# ===== Cloudflare 绕过 =====
def inject_stealth_js(page):
    page.run_js("""
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
    window.chrome = { app: { isInstalled: false }, runtime: {} };
    Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5], configurable: true });
    Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN','zh','en-US','en'], configurable: true });
    Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8, configurable: true });
    """)

def get_cdp(page):
    """获取 CDP 实例，兼容所有版本"""
    if CDP is not None:
        return CDP(page)
    # DrissionPage 4.1+: page 自带 cdp
    if hasattr(page, 'cdp'):
        return page.cdp
    if hasattr(page, '_cdp'):
        return page._cdp
    # 最后尝试 run_cdp
    if hasattr(page, 'run_cdp'):
        class _CdpWrapper:
            def __init__(self, p):
                self.page = p
            def execute(self, cmd, params=None):
                return self.page.run_cdp(cmd, **(params or {}))
        return _CdpWrapper(page)
    log.error("无法获取 CDP 实例")
    return None

def bypass_cloudflare(page):
    """绕过 Cloudflare"""
    page.wait(2)
    title = page.title or ""
    if "Just a moment" not in title and "安全验证" not in title:
        log.info("已通过 Cloudflare")
        return True

    log.info("尝试绕过 Cloudflare...")

    # 方法1：CDP 注入
    cdp = get_cdp(page)
    if cdp:
        try:
            cdp.execute('Page.addScriptToEvaluateOnNewDocument', {
                'source': 'Object.defineProperty(navigator, "webdriver", { get: () => undefined }); window.chrome = { runtime: {} };'
            })
            page.refresh()
            page.wait(3)
            if "Just a moment" not in page.title:
                log.info("CDP 绕过成功")
                return True
        except Exception as e:
            log.warning(f"CDP 方法失败: {str(e)[:80]}")

    # 方法2：JS 自动点击
    try:
        clicked = page.run_js("""
            var f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
            if (f && f.contentDocument) {
                var cb = f.contentDocument.querySelector('input[type=checkbox]');
                if (cb) { cb.click(); return true; }
            }
            return false;
        """)
        if clicked:
            log.info("JS 点击验证框")
            for _ in range(10):
                time.sleep(1)
                if "Just a moment" not in page.title:
                    return True
    except Exception:
        pass

    log.error("Cloudflare 绕过失败")
    return False

def ensure_cf_passed(page, url, timeout=20):
    log.info(f"导航: {url}")
    try:
        page.get(url, timeout=timeout)
    except Exception as e:
        log.warning(f"加载异常: {str(e)[:80]}")
    return bypass_cloudflare(page)

# ===== 浏览器 =====
def create_page():
    co = ChromiumOptions()
    for p in ["/usr/bin/chromium-browser", "/usr/bin/chromium",
              "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome"]:
        if Path(p).exists():
            co.set_browser_path(p)
            break
    co.set_argument("--window-size=1920,1080")
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--no-sandbox")
    if PROXY_ADDRESS:
        co.set_argument(f"--proxy-server={PROXY_ADDRESS}")
    co.set_argument("--lang=zh-CN")
    page = ChromiumPage(co)
    inject_stealth_js(page)
    return page

# ===== 人类行为 =====
def bezier_curve(p0, p1, p2, p3, n=20):
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1-t)**3*p0[0] + 3*(1-t)**2*t*p1[0] + 3*(1-t)*t**2*p2[0] + t**3*p3[0]
        y = (1-t)**3*p0[1] + 3*(1-t)**2*t*p1[1] + 3*(1-t)*t**2*p2[1] + t**3*p3[1]
        pts.append((int(x), int(y)))
    return pts

def human_move(page, ele):
    try:
        r = ele.rect
        tx = r.x + r.width // 2 + random.randint(-5, 5)
        ty = r.y + r.height // 2 + random.randint(-5, 5)
        sx, sy = random.randint(100, 500), random.randint(100, 400)
        cp1 = (sx + random.randint(50, 200), sy + random.randint(-100, 100))
        cp2 = (tx - random.randint(50, 150), ty + random.randint(-80, 80))
        pts = bezier_curve((sx, sy), cp1, cp2, (tx, ty), n=random.randint(15, 25))
        act = Actions(page)
        act.move_to(sx, sy)
        for px, py in pts[1:]:
            act.move_to(px, py)
            time.sleep(random.uniform(0.005, 0.018))
        return act
    except Exception as e:
        log.warning(f"移动失败: {str(e)[:60]}")
        return None

def human_click(page, ele):
    act = human_move(page, ele)
    if act:
        act.move_by(random.randint(-3, 3), random.randint(-3, 3))
        time.sleep(random.uniform(0.08, 0.18))
        act.click()
        act.run()
        time.sleep(random.uniform(0.05, 0.15))
        return True
    return False

def human_type(page, ele, text):
    if not human_click(page, ele):
        ele.input(text)
        return
    time.sleep(random.uniform(0.2, 0.5))
    for ch in text:
        if random.random() < 0.1 and ch.isalpha():
            ele.input(random.choice("qwertyuiopasdfghjklzxcvbnm"))
            time.sleep(random.uniform(0.05, 0.12))
            ele.input('\ue003')
            time.sleep(random.uniform(0.08, 0.15))
        ele.input(ch)
        time.sleep(random.uniform(0.05, 0.15))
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
    if not WX_PUSHER_UID or not APP_TOKEN:
        return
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
        log.warning(f"推送异常: {str(e)[:60]}")

# ===== 验证码 =====
def preprocess_captcha(img_bytes):
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    img = ImageEnhance.Contrast(img).enhance(3.0)
    img = ImageEnhance.Brightness(img).enhance(1.4)
    img = ImageEnhance.Sharpness(img).enhance(2.0)
    img = ImageOps.autocontrast(img, cutoff=2)
    return np.array(img)

def get_captcha_code(page, attempt):
    for refresh in range(2):
        cap = page.ele("#allow_login_email_captcha", timeout=6) or \
              page.ele('img[alt="验证码"]', timeout=4)
        if not cap:
            return ""
        try:
            src = cap.attr("src") or ""
            img_bytes = base64.b64decode(src.split("base64,")[1]) if "base64," in src else cap.get_screenshot(as_bytes=True)
            if img_bytes:
                processed = preprocess_captcha(img_bytes)
                code = re.sub(r"[^0-9a-zA-Z]", "", ocr.classification(processed)).strip()[:6]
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

def solve_math(text):
    m = re.search(r"(\d+)\s*([+\-*/])\s*(\d+)", text)
    if not m:
        return "0"
    a, op, b = Decimal(m.group(1)), m.group(2), Decimal(m.group(3))
    if op == "+": res = a + b
    elif op == "-": res = a - b
    elif op == "*": res = a * b
    elif op == "/": res = a / b if b != 0 else Decimal(0)
    else: return "0"
    return str(int(res)) if res == res.to_integral_value() else str(res.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize())

# ===== 核心 =====
def login(page, max_attempts=2):
    if ensure_cf_passed(page, CLIENT_URL):
        if "clientarea" in page.url and "login" not in page.url:
            log.info("已登录")
            return True
    for attempt in range(1, max_attempts + 1):
        log.info(f"登录 {attempt}/{max_attempts}")
        if not ensure_cf_passed(page, LOGIN_URL, timeout=25):
            continue
        email_el = page.ele("@placeholder=请输入您的邮箱", timeout=10)
        if email_el:
            human_type(page, email_el, USER_EMAIL)
            human_delay(0.4, 0.8)
        pass_el = page.ele("@placeholder=请输入您的密码", timeout=8)
        if pass_el:
            human_type(page, pass_el, USER_PASSWORD)
            human_delay(0.3, 0.7)
        code = get_captcha_code(page, attempt)
        if code and len(code) >= 4:
            cap_input = page.ele("@placeholder=请输入验证码", timeout=6)
            if cap_input:
                human_type(page, cap_input, code)
                human_delay(0.3, 0.6)
        btn = page.ele("css:button.btn.btn-primary", timeout=6) or page.ele("text=登录", timeout=6)
        if btn:
            human_click(page, btn)
        else:
            page.run_js('document.querySelector("button.btn-primary").click()')
        log.info("等待登录...")
        deadline = time.time() + 15
        while time.time() < deadline:
            time.sleep(1)
            if "clientarea" in page.url and "login" not in page.url:
                log.info("登录成功")
                take_screenshot(page, f"login_ok_{attempt}")
                return True
        take_screenshot(page, f"login_fail_{attempt}")
    return False

def get_balance(page):
    if not ensure_cf_passed(page, CLIENT_URL):
        return "获取失败"
    time.sleep(2)
    try:
        credit = page.run_js("return (typeof credit !== 'undefined') ? credit : null")
        if credit:
            return str(credit)
        m = re.search(r"账户余额剩余\s*([\d.]+)\s*积分", page.html)
        if m:
            return m.group(1)
    except Exception as e:
        log.warning(f"余额异常: {str(e)[:60]}")
    return "未识别"

def do_checkin(page, round_num):
    log.info(f"--- 签到 {round_num} ---")
    if not ensure_cf_passed(page, SIGN_URL, timeout=30):
        return "CF失败"
    time.sleep(2)
    if "今日已签到" in page.html or "已签到" in page.html:
        return "今日已签到"
    btn = page.ele("text=我要签到", timeout=15) or page.ele("text=立即签到", timeout=10)
    if not btn:
        take_screenshot(page, f"no_btn_{round_num}")
        return "无按钮"
    if not human_click(page, btn):
        return "点击失败"
    human_delay(2, 3)
    math_ele = page.ele("text=请计算", timeout=15) or page.ele("text=计算结果", timeout=10)
    if not math_ele:
        return "无验证题"
    ans = solve_math(math_ele.text)
    log.info(f"题目: {math_ele.text} → {ans}")
    ans_el = page.ele("@placeholder=请输入答案", timeout=8) or page.ele("css:input[type=text]", timeout=6)
    if ans_el:
        human_type(page, ans_el, ans)
        human_delay(0.4, 0.8)
    verify_btn = page.ele("text=验证答案", timeout=8) or page.ele("text=提交", timeout=6)
    if verify_btn:
        human_click(page, verify_btn)
        time.sleep(3)
    result = ""
    for _ in range(2):
        confirm = page.ele("text=确定", timeout=5) or page.ele("text=关闭", timeout=4)
        if not confirm:
            break
        msg_el = page.ele("css:.el-message-box__message, .el-dialog__body", timeout=3)
        if msg_el and not result:
            result = msg_el.text
            log.info(f"弹窗: {result}")
        human_click(page, confirm)
        time.sleep(1.5)
    take_screenshot(page, f"checkin_{round_num}")
    return result or "签到完成"

def main():
    log.info("===== FreeCloud 自动签到 =====")
    page = None
    try:
        page = create_page()
        log.info("浏览器就绪")
        if not login(page):
            wxpush("FreeCloud 登录失败", "请检查账号或网络")
            return
        balance_before = get_balance(page)
        log.info(f"余额: {balance_before}")
        results = []
        for i in range(1, 3):
            results.append(f"第{i}次: {do_checkin(page, i)}")
            human_delay(3, 5)
        balance_after = get_balance(page)
        results.append(f"余额: {balance_after}")
        summary = "\n".join(results)
        log.info(summary)
        wxpush("FreeCloud 签到完成", summary)
    except Exception as e:
        log.exception("异常")
        take_screenshot(page, "fatal_error")
        wxpush("FreeCloud 异常", str(e)[:100])
    finally:
        try:
            if page:
                page.quit()
        except Exception:
            pass
        log.info("===== 结束 =====")

if __name__ == "__main__":
    main()
