#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
DrissionPage + CDP 绕过 Cloudflare Turnstile

URL 对齐 SeleniumBase 版本，确保地址正确。
"""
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

# ⚠️ log 必须最先初始化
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

# ===== 配置（URL 对齐 SeleniumBase 版本）=====
USER_EMAIL = os.getenv("EMAIL") or os.getenv("USER_EMAIL")
USER_PASSWORD = os.getenv("PASSWORD") or os.getenv("USER_PASSWORD")
PROXY_ADDRESS = os.getenv("PROXY", "socks5://127.0.0.1:10808")
WX_PUSHER_UID = os.getenv("WXPUSHER_UID", "")
APP_TOKEN = os.getenv("WXPUSHER_TOKEN", "")

# ⬇ 正确地址！
BASE_URL = "https://panel.freecloud.ltd"
LOGIN_URL = f"{BASE_URL}/index.php?rp=/login"
CLIENTAREA_URL = f"{BASE_URL}/clientarea.php"
SERVICES_URL = f"{BASE_URL}/clientarea.php?action=services"
RENEWALS_URL = f"{BASE_URL}/index.php?rp=/service-renewals"

SCREENSHOT_DIR = Path("./screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)
RECORDINGS_DIR = Path("./recordings")
RECORDINGS_DIR.mkdir(exist_ok=True)

ocr = ddddocr.DdddOcr(beta=True, show_ad=False)

# ===== Cloudflare 绕过 =====
CF_PASS_KEYWORDS = ["邮件地址", "邮箱", "密码", "登录用户中心",
                    "仪表盘", "产品服务", "财务管理", "购买服务",
                    "clientarea", "每日签到", "+1积分"]

def _cf_passed(page):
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

    # DrissionPage shadow_root API
    try:
        wrapper = page.ele("@name=cf-turnstile-response", timeout=3)
        if wrapper: wrapper = wrapper.parent()
        if not wrapper:
            for div in page.eles("tag:div")[:50]:
                try:
                    if div.shadow_root and div.shadow_root.ele("tag:iframe", timeout=0.3):
                        wrapper = div; break
                except Exception: pass
        if wrapper and wrapper.shadow_root:
            sr = wrapper.shadow_root
            iframe = sr.get_frame("t:iframe", timeout=5)
            if iframe:
                body_el = iframe.ele("tag:body", timeout=5)
                if body_el and body_el.shadow_root:
                    inner_sr = body_el.shadow_root
                    for sel in ["tag:input", "css:span.cb-i", "css:.ctp-checkbox-label"]:
                        try:
                            cb = inner_sr.ele(sel, timeout=2)
                            if cb:
                                tx = cb.rect.x + cb.rect.width // 2
                                ty = cb.rect.y + cb.rect.height // 2
                                act = Actions(page)
                                act.move_to(random.randint(200, 600), random.randint(200, 500))
                                for i in range(1, random.randint(15, 25)):
                                    t = i / 20
                                    act.move_to(
                                        int((1-t)*300 + t*tx),
                                        int((1-t)*300 + t*ty)
                                    )
                                    time.sleep(0.01)
                                act.click()
                                log.info(f"CF 点击 ({sel})")
                                return True
                        except Exception: pass
    except Exception as e:
        log.warning(f"shadow_root API: {str(e)[:80]}")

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

# ===== 验证码（panel 版登录表单选择器）=====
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

# ===== 登录（panel 版：input[name="username"] / input[name="password"]） =====
def login(page, max_attempts=2):
    if ensure_cf_passed(page, CLIENTAREA_URL):
        cur = page.url
        page_text = page.doc_ele.text or ""
        if ("clientarea" in cur and "rp=/login" not in cur) or \
           any(k in page_text for k in ["仪表盘", "Hello,", "您好,", "My Account"]):
            log.info("已登录")
            return True

    for attempt in range(1, max_attempts + 1):
        log.info(f"=== 登录 {attempt}/{max_attempts} ===")
        if not ensure_cf_passed(page, LOGIN_URL, timeout=30):
            log.error("CF 失败")
            continue

        # panel 版表单：input[name="username"] / input[name="password"]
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

        # panel 版提交按钮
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
            page_text = (page.doc_ele.text or "") if hasattr(page, 'doc_ele') else ""
            if "just a moment" in page_text.lower():
                log.info("登录后遇 CF，再次处理...")
                _try_cf_shadow_click(page)
                time.sleep(3)

        log.warning(f"登录失败, URL: {page.url}")
        take_screenshot(page, f"login_fail_{attempt}")
    return False

# ===== 余额 & 签到 =====
def get_balance(page):
    if not ensure_cf_passed(page, CLIENTAREA_URL):
        return "获取失败"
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
        m = re.search(r"([\d.]+)\s*积分", page.html)
        if m: return m.group(1)
    except Exception as e:
        log.warning(f"余额: {str(e)[:60]}")
    return "未识别"

def do_checkin(page, round_num):
    log.info(f"--- 签到 {round_num} ---")
    if not ensure_cf_passed(page, CLIENTAREA_URL, timeout=30):
        return "CF失败"
    time.sleep(2)

    if "今日已签" in (page.doc_ele.text or "") or "已签到" in (page.doc_ele.text or ""):
        return "今日已签到"

    # 滚动找"每日签到 (+1积分)"按钮（对齐 SeleniumBase 版本）
    found = False
    for scroll_y in [300, 600, 900, 1200, 1500, 2000, 2500]:
        page.run_js(f"window.scrollTo(0, {scroll_y});")
        time.sleep(0.7)
        result = page.run_js("""
            var all = document.querySelectorAll('button, a, div[onclick], span[onclick], input[type="button"]');
            for (var i = 0; i < all.length; i++) {
                var t = (all[i].innerText || all[i].textContent || all[i].value || '').trim();
                if (t.includes('每日签到') || t.includes('+1积分') || t === '签到') {
                    var style = getComputedStyle(all[i]);
                    if (style.display !== 'none' && style.visibility !== 'hidden') {
                        all[i].scrollIntoView({block:'center'});
                        all[i].click();
                        return 'clicked:' + t;
                    }
                }
            }
            return 'not_found';
        """)
        if result and "not_found" not in str(result):
            log.info(f"签到按钮: {result}")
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

def main():
    log.info("===== FreeCloud Panel 自动签到 =====")
    page = None
    try:
        page = create_page()
        log.info("浏览器就绪")
        if not login(page):
            wxpush("FreeCloud 登录失败", "请检查账号或网络")
            return
        balance = get_balance(page)
        log.info(f"积分: {balance}")
        results = [f"积分: {balance}"]
        for i in range(1, 3):
            results.append(f"第{i}次: {do_checkin(page, i)}")
            human_delay(3, 5)
        log.info("\n".join(results))
        wxpush("FreeCloud 签到完成", "\n".join(results))
    except Exception as e:
        log.exception("异常")
        take_screenshot(page, "fatal_error")
        wxpush("FreeCloud 异常", str(e)[:100])
    finally:
        try:
            if page: page.quit()
        except Exception: pass
        log.info("===== 结束 =====")

if __name__ == "__main__":
    main()
