# NAT Freecloud 自动签到 - Cloudflare穿透终极版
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

# ===== log 必须最先初始化 =====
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

BASE_URL = "https://nat.freecloud.ltd"
LOGIN_URL = f"{BASE_URL}/login"
CLIENT_URL = f"{BASE_URL}/clientarea"
SIGN_URL = f"{BASE_URL}/addons?_plugin=19&_controller=index&_action=index"

SCREENSHOT_DIR = Path("./screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)

ocr = ddddocr.DdddOcr(beta=True, show_ad=False)

# ===== Cloudflare 绕过（从原版恢复） =====
CF_PASS_KEYWORDS = ["email", "登录", "请输入邮箱", "用户中心", "clientarea",
                    "当前余额", "我要签到", "账户余额"]

def _cf_passed(page):
    """检查是否已通过 CF"""
    try:
        title = page.title or ""
        if "Just a moment" in title or "安全验证" in title:
            return False
        body = (page.doc_ele.text or "") if hasattr(page, 'doc_ele') else ""
        if any(k in body for k in CF_PASS_KEYWORDS):
            return True
        if "verify you are human" in body.lower():
            return False
        return True
    except Exception:
        return False

def _try_cf_shadow_click(page):
    """Shadow DOM 穿透点击 CF Turnstile checkbox"""
    log.info("尝试 Shadow DOM 穿透点击 CF checkbox...")

    # 方法一：JS 查找 checkbox 坐标
    result = page.run_js("""
    try {
        function findCFIframe(root) {
            var els = root.querySelectorAll('*');
            for (var i = 0; i < els.length; i++) {
                var el = els[i];
                if (el.shadowRoot) {
                    var found = findCFIframe(el.shadowRoot);
                    if (found) return found;
                }
                if (el.tagName === 'IFRAME' && el.src && el.src.indexOf('challenges.cloudflare.com') > -1) {
                    return el;
                }
            }
            return null;
        }
        var iframe = findCFIframe(document);
        if (!iframe) return 'no_iframe';
        // 尝试直接点击 iframe 内的 checkbox
        var iDoc = iframe.contentDocument || iframe.contentWindow.document;
        if (!iDoc) return 'no_idoc';
        var body = iDoc.body;
        if (!body) return 'no_body';
        var innerShadow = body.shadowRoot;
        if (!innerShadow) {
            for (var j = 0; j < body.children.length; j++) {
                if (body.children[j].shadowRoot) {
                    innerShadow = body.children[j].shadowRoot;
                    break;
                }
            }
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

    log.info(f"CF JS 结果: {str(result)[:200]}")

    if result and isinstance(result, str) and result.startswith("{"):
        try:
            coords = json.loads(result)
            x, y = coords["x"], coords["y"]
            log.info(f"CF checkbox: ({x}, {y})")
            act = Actions(page)
            sx, sy = random.randint(200, 600), random.randint(200, 500)
            act.move_to(sx, sy)
            # 贝塞尔曲线
            cp1 = (sx + random.randint(50, 150), sy + random.randint(-80, 80))
            cp2 = (x - random.randint(30, 100), y + random.randint(-50, 50))
            n = random.randint(15, 25)
            for i in range(1, n + 1):
                t = i / n
                px = (1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*x
                py = (1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*y
                act.move_to(int(px), int(py))
                time.sleep(random.uniform(0.005, 0.015))
            time.sleep(random.uniform(0.1, 0.2))
            act.click()
            log.info("已点击 CF checkbox")
            return True
        except Exception as e:
            log.warning(f"坐标点击失败: {str(e)[:80]}")

    # 方法二：DrissionPage shadow_root API
    log.info("尝试 DrissionPage shadow_root API...")
    try:
        wrapper = page.ele("@name=cf-turnstile-response", timeout=3)
        if wrapper:
            wrapper = wrapper.parent()
        if not wrapper:
            for div in page.eles("tag:div")[:50]:
                try:
                    if div.shadow_root and div.shadow_root.ele("tag:iframe", timeout=0.3):
                        wrapper = div
                        break
                except Exception:
                    continue
        if wrapper:
            sr = wrapper.shadow_root
            if sr:
                iframe = sr.get_frame("t:iframe", timeout=5)
                if iframe:
                    body_el = iframe.ele("tag:body", timeout=5)
                    if body_el:
                        inner_sr = body_el.shadow_root
                        if inner_sr:
                            for sel in ["tag:input", "css:span.cb-i", "css:.ctp-checkbox-label"]:
                                try:
                                    cb = inner_sr.ele(sel, timeout=2)
                                    if cb:
                                        tx = cb.rect.x + cb.rect.width // 2
                                        ty = cb.rect.y + cb.rect.height // 2
                                        sx, sy = random.randint(200, 600), random.randint(200, 500)
                                        act = Actions(page)
                                        act.move_to(sx, sy)
                                        n = random.randint(15, 25)
                                        cp1 = (sx + random.randint(50, 150), sy + random.randint(-80, 80))
                                        cp2 = (tx - random.randint(30, 100), ty + random.randint(-50, 50))
                                        for i in range(1, n + 1):
                                            t = i / n
                                            px = (1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*tx
                                            py = (1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*ty
                                            act.move_to(int(px), int(py))
                                            time.sleep(random.uniform(0.005, 0.015))
                                        time.sleep(random.uniform(0.1, 0.2))
                                        act.click()
                                        log.info(f"CF 点击 ({sel})")
                                        return True
                                except Exception:
                                    continue
    except Exception as e:
        log.warning(f"shadow_root API 失败: {str(e)[:80]}")

    log.warning("未找到 CF checkbox")
    return False

def ensure_cf_passed(page, url, timeout=30):
    """导航并确保通过 CF，最多等待 timeout 秒"""
    log.info(f"导航: {url}")
    try:
        page.get(url)
    except Exception as e:
        log.warning(f"get 异常: {str(e)[:80]}")

    # 等 3 秒看自动过
    time.sleep(3)
    if _cf_passed(page):
        log.info("CF 自动通过")
        return True

    # 尝试点击
    log.info("CF 未自动通过，开始穿透点击...")
    clicked = _try_cf_shadow_click(page)

    # 等待结果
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
    co.set_argument("--window-size=1920,1080")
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

# ===== 人类行为 =====
def human_move_and_click(page, ele):
    try:
        r = ele.rect
        tx = r.x + r.width // 2 + random.randint(-4, 4)
        ty = r.y + r.height // 2 + random.randint(-3, 3)
        sx, sy = random.randint(100, 400), random.randint(100, 400)
        cp1 = (sx + random.randint(50, 200), sy + random.randint(-100, 100))
        cp2 = (tx - random.randint(50, 150), ty + random.randint(-80, 80))
        act = Actions(page)
        act.move_to(sx, sy)
        n = random.randint(15, 25)
        for i in range(1, n + 1):
            t = i / n
            px = (1-t)**3*sx + 3*(1-t)**2*t*cp1[0] + 3*(1-t)*t**2*cp2[0] + t**3*tx
            py = (1-t)**3*sy + 3*(1-t)**2*t*cp1[1] + 3*(1-t)*t**2*cp2[1] + t**3*ty
            act.move_to(int(px), int(py))
            time.sleep(random.uniform(0.005, 0.018))
        act.move_to(tx + random.randint(-2, 2), ty + random.randint(-2, 2))
        time.sleep(random.uniform(0.08, 0.18))
        act.click()
        time.sleep(random.uniform(0.05, 0.15))
        return True
    except Exception as e:
        log.warning(f"move_click 失败: {str(e)[:60]}")
        try:
            ele.click()
            return True
        except Exception:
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

# ===== 截图 & 推送 =====
def take_screenshot(page, name):
    try:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SCREENSHOT_DIR / f"{ts}_{name}.png"
        page.get_screenshot(path=str(path), full_page=True)
        log.info(f"截图: {path.name}")
    except Exception as e:
        log.error(f"截图失败: {str(e)[:60]}")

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
        log.warning(f"推送: {str(e)[:60]}")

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
                code = re.sub(r"[^0-9a-zA-Z]", "", ocr.classification(preprocess_captcha(img_bytes))).strip()[:6]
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
        log.info(f"=== 登录 {attempt}/{max_attempts} ===")
        if not ensure_cf_passed(page, LOGIN_URL, timeout=30):
            log.error("CF 验证失败")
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
            human_move_and_click(page, btn)
        else:
            page.run_js('document.querySelector("button.btn-primary").click()')
        log.info("等待登录跳转...")
        deadline = time.time() + 15
        while time.time() < deadline:
            time.sleep(1)
            if "clientarea" in page.url and "login" not in page.url:
                log.info("登录成功！")
                take_screenshot(page, f"login_ok_{attempt}")
                return True
        log.warning(f"登录失败, URL: {page.url}")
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
    if not human_move_and_click(page, btn):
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
        human_move_and_click(page, verify_btn)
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
        human_move_and_click(page, confirm)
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
        log.info(f"\n{'='*30}\n{summary}\n{'='*30}")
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
