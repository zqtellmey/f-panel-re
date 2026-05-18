#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
使用 SeleniumBase UC Mode 绕过 Cloudflare Turnstile

功能：
  1. SeleniumBase UC Mode 自动绕过 Cloudflare Turnstile
     ── 登录页 URL 本身就带 CF 拦截，uc_open_with_reconnect 打开时立刻处理
  2. 邮箱 + 密码登录
  3. 向下滚动找到"每日签到 (+1积分)"绿色按钮并点击
  4. 检测服务到期日，到期前 N 天自动续费
  5. WxPusher / Telegram 推送结果
  6. Xray/V2Ray SOCKS5 代理（与 runfreecloud 相同方案，--proxy-server 传给 Chrome）

环境变量：
  EMAIL                - 登录邮箱
  PASSWORD             - 登录密码
  V2RAY_CONFIG         - Xray config.json（由 workflow 写入文件后启动代理）
  PROXY                - SOCKS5 代理地址，默认 socks5://127.0.0.1:10808
  WXPUSHER_TOKEN       - WxPusher AppToken（可选）
  WXPUSHER_UID         - WxPusher UID，多个用逗号分隔（可选）
  TG_BOT_TOKEN         - Telegram Bot Token（可选）
  TG_CHAT_ID           - Telegram Chat ID（可选）
  RENEW_THRESHOLD_DAYS - 到期前几天续费，默认 2
"""

import os
import re
import sys
import json
import time
import shutil
import threading
import subprocess
import traceback
from pathlib import Path
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from seleniumbase import Driver
from selenium.webdriver.remote.webelement import WebElement

# ── 环境变量 ──────────────────────────────────────────────
EMAIL                = os.environ.get("EMAIL", "").strip()
PASSWORD             = os.environ.get("PASSWORD", "").strip()
WXPUSHER_TOKEN       = os.environ.get("WXPUSHER_TOKEN", "").strip()
WXPUSHER_UID         = os.environ.get("WXPUSHER_UID", "").strip()
TG_BOT_TOKEN         = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID           = os.environ.get("TG_CHAT_ID", "").strip()
# Xray/V2Ray SOCKS5 代理（与 runfreecloud 相同，workflow 里启动 xray 后默认监听 10808）
PROXY                = os.environ.get("PROXY", "socks5://127.0.0.1:10808").strip()
RENEW_THRESHOLD_DAYS = int(os.environ.get("RENEW_THRESHOLD_DAYS", "2"))

BASE_URL     = "https://panel.freecloud.ltd"
LOGIN_URL    = f"{BASE_URL}/index.php?rp=/login"
CLIENTAREA   = f"{BASE_URL}/clientarea.php"
SERVICES_URL = f"{BASE_URL}/clientarea.php?action=services"
RENEWALS_URL = f"{BASE_URL}/index.php?rp=/service-renewals"

SCREENSHOT_DIR   = Path("screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)
REC_FRAME_DIR    = Path("screenshots/rec")
REC_FRAME_DIR.mkdir(exist_ok=True)
RECORDING_DIR    = Path("recordings")
RECORDING_DIR.mkdir(exist_ok=True)
ENABLE_RECORDING = os.environ.get("ENABLE_RECORDING", "true").strip().lower() == "true"

# ── 日志 ──────────────────────────────────────────────────
def log(msg):  print(f"[INFO]  {msg}", flush=True)
def warn(msg): print(f"[WARN]  {msg}", flush=True)
def err(msg):  print(f"[ERROR] {msg}", flush=True)

# ── 截图 ──────────────────────────────────────────────────
def snap(sb, name: str) -> str | None:
    try:
        path = str(SCREENSHOT_DIR / f"{name}.png")
        sb.save_screenshot(path)
        log(f"📸 截图: {path}")
        return path
    except Exception as e:
        warn(f"截图失败: {e}")
        return None

# ── WxPusher 推送 ─────────────────────────────────────────
def send_wx(title: str, content: str):
    if not WXPUSHER_TOKEN or not WXPUSHER_UID:
        return
    uids = [u.strip() for u in WXPUSHER_UID.split(",") if u.strip()]
    payload = {
        "appToken":    WXPUSHER_TOKEN,
        "content":     content,
        "summary":     title,
        "contentType": 1,
        "uids":        uids,
    }
    for attempt in range(3):
        try:
            req = Request(
                "https://wxpusher.zjiecode.com/api/send/message",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read())
                if result.get("success"):
                    log("WxPusher 推送成功")
                    return
                else:
                    warn(f"WxPusher 返回异常: {result.get('msg')}")
                    return
        except Exception as e:
            warn(f"WxPusher 推送失败 [{attempt+1}/3]: {e}")
            if attempt < 2:
                time.sleep(3)

# ── Telegram 推送 ─────────────────────────────────────────
def send_tg(text: str, img_path: str | None = None):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return
    try:
        if img_path and Path(img_path).exists():
            img_bytes = Path(img_path).read_bytes()
            boundary  = "----FreecloudBoundary"
            body = (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{TG_CHAT_ID}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{text}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"snap.png\"\r\n"
                f"Content-Type: image/png\r\n\r\n"
            ).encode() + img_bytes + f"\r\n--{boundary}--\r\n".encode()
            req = Request(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
        else:
            req = Request(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
                data=json.dumps({"chat_id": TG_CHAT_ID, "text": text}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        with urlopen(req, timeout=20):
            log("TG 推送成功")
    except Exception as e:
        warn(f"TG 推送失败: {e}")

def send_notify(title: str, content: str, img_path: str | None = None):
    send_tg(f"{title}\n\n{content}", img_path)
    send_wx(title, content)

# ── 等待 URL 关键字 ───────────────────────────────────────
def wait_for_url(sb, keyword: str, timeout: int = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if keyword in sb.get_current_url():
            return True
        time.sleep(0.5)
    return False

# ── Cloudflare Managed Challenge 处理（核心）────────────
# 新策略：
#   1. 优先使用 SeleniumBase UC 内置方法 uc_gui_handle_cf_turnstile()
#   2. 失败则递归遍历 iframe 和 shadow root 找到 checkbox 元素并尝试 JS 点击
#   3. 再失败则获取元素屏幕坐标，用 pyautogui 模拟真人点击（动态坐标，无硬编码）
#   4. 最后兜底 uc_gui_click_captcha

def _get_checkbox_element(sb):
    """
    递归穿透 iframe 和 shadow DOM，返回 Turnstile 的 checkbox 元素（WebElement）。
    返回 None 表示未找到。
    """
    def _find_in_frame(frame):
        try:
            # 在当前 frame 中查找所有 shadow host
            eles = frame.find_elements("css selector", "*")
            for el in eles:
                # 先查看元素自身是否是 checkbox
                if el.tag_name == "input" and el.get_attribute("type") == "checkbox":
                    # 进一步确认它属于 Turnstile（可选：检查父级 class）
                    return el
                # 穿透 shadow root
                shadow_root = sb.execute_script("return arguments[0].shadowRoot", el)
                if shadow_root:
                    # 在 shadow root 内递归查找
                    sub_eles = shadow_root.find_elements("css selector", "*")
                    for sub_el in sub_eles:
                        if sub_el.tag_name == "input" and sub_el.get_attribute("type") == "checkbox":
                            return sub_el
                        # 继续深入 shadow root（嵌套情况）
                        deeper = _find_in_frame(shadow_root)
                        if deeper:
                            return deeper
            return None
        except Exception:
            return None

    # 先处理主文档
    cb = _find_in_frame(sb)
    if cb:
        return cb

    # 遍历所有 iframe
    iframes = sb.find_elements("css selector", "iframe")
    for iframe in iframes:
        try:
            sb.switch_to.frame(iframe)
            cb_in_frame = _find_in_frame(sb)
            sb.switch_to.default_content()
            if cb_in_frame:
                return cb_in_frame
        except Exception:
            sb.switch_to.default_content()
            continue
    return None


def _click_with_js(sb, element: WebElement) -> bool:
    """通过 JS 直接点击元素，不依赖坐标"""
    try:
        sb.execute_script("arguments[0].click();", element)
        log("  [JS点击] 成功")
        return True
    except Exception as e:
        warn(f"  [JS点击] 异常: {e}")
        return False


def _click_with_pyautogui(sb, element: WebElement) -> bool:
    """
    获取元素在屏幕上的绝对坐标，用 pyautogui 模拟真人移动+点击。
    动态计算，无硬编码。
    """
    try:
        import pyautogui
        pyautogui.FAILSAFE = False

        # 获取元素位置和大小
        rect = sb.execute_script("""
            var rect = arguments[0].getBoundingClientRect();
            return {
                left: rect.left,
                top: rect.top,
                width: rect.width,
                height: rect.height,
                right: rect.right,
                bottom: rect.bottom
            };
        """, element)
        # 计算元素中心点（相对于视口）
        cx = rect['left'] + rect['width'] / 2
        cy = rect['top'] + rect['height'] / 2

        # 获取窗口在屏幕上的绝对偏移
        dims = sb.execute_script("""
            return {
                screenX: window.screenX || 0,
                screenY: window.screenY || 0,
                outerH: window.outerHeight,
                innerH: window.innerHeight
            };
        """)
        toolbar_h = dims['outerH'] - dims['innerH']
        screen_x = dims['screenX'] + cx
        screen_y = dims['screenY'] + toolbar_h + cy

        log(f"  [pyautogui] 动态坐标: ({screen_x:.0f}, {screen_y:.0f})")

        # 三段式贝塞尔曲线移动（仿人）
        def human_move(tx, ty):
            sx, sy = pyautogui.position()
            import random, math
            cp1x = sx + (tx - sx) * 0.25 + random.randint(-40, 40)
            cp1y = sy + (ty - sy) * 0.25 + random.randint(-30, 30)
            cp2x = sx + (tx - sx) * 0.75 + random.randint(-30, 30)
            cp2y = sy + (ty - sy) * 0.75 + random.randint(-20, 20)
            def bezier(t):
                mt = 1 - t
                x = mt**3*sx + 3*mt**2*t*cp1x + 3*mt*t**2*cp2x + t**3*tx
                y = mt**3*sy + 3*mt**2*t*cp1y + 3*mt*t**2*cp2y + t**3*ty
                return int(x), int(y)
            phases = [
                (0.00, 0.30, 8, 0.035, 0.060),
                (0.30, 0.75, 18, 0.012, 0.022),
                (0.75, 1.00, 10, 0.030, 0.065),
            ]
            for t_start, t_end, steps, dt_min, dt_max in phases:
                for i in range(1, steps + 1):
                    t = t_start + (t_end - t_start) * i / steps
                    x, y = bezier(t)
                    if t > 0.85:
                        x += random.randint(-1, 1)
                        y += random.randint(-1, 1)
                    pyautogui.moveTo(x, y, _pause=False)
                    time.sleep(random.uniform(dt_min, dt_max))

        # 热身移动
        warm_x = dims['screenX'] + random.randint(300, 600)
        warm_y = dims['screenY'] + toolbar_h + random.randint(80, 180)
        human_move(warm_x, warm_y)
        time.sleep(random.uniform(0.18, 0.45))

        human_move(screen_x, screen_y)
        time.sleep(random.uniform(0.20, 0.55))
        pyautogui.click()
        log("  [pyautogui] 点击完成")
        return True
    except ImportError:
        warn("  pyautogui 未安装")
        return False
    except Exception as e:
        warn(f"  [pyautogui] 异常: {e}")
        return False


def handle_cloudflare(sb, timeout: int = 90):
    """
    处理 Cloudflare Managed Challenge（独立验证页）。
    策略顺序（每轮重试）：
      A. SeleniumBase UC 原生方法 uc_gui_handle_cf_turnstile()
      B. 递归查找 checkbox 元素 + JS 点击
      C. 递归查找 checkbox 元素 + pyautogui 点击
      D. uc_gui_click_captcha 兜底
    """
    passed_keywords = [
        "邮件地址", "邮箱", "密码", "登录用户中心",
        "仪表盘", "产品服务", "财务管理", "购买服务",
        "clientarea",
    ]

    def already_passed():
        try:
            cur = sb.get_current_url()
            pg  = sb.execute_script("return document.body.innerText || '';")
            return any(kw in pg for kw in passed_keywords) or "clientarea" in cur
        except Exception:
            return False

    def is_cf_page():
        try:
            cur  = sb.get_current_url()
            page = sb.execute_script("return document.body.innerText || '';")
            return (
                "challenge" in cur
                or "performing security verification" in page.lower()
                or "verify you are human" in page.lower()
                or "just a moment" in page.lower()
                or "checking your browser" in page.lower()
            )
        except Exception:
            return False

    MAX_RETRIES = 8
    deadline    = time.time() + timeout

    for attempt in range(1, MAX_RETRIES + 1):
        if time.time() > deadline:
            break

        if already_passed():
            log("✅ Cloudflare 验证已通过")
            return True

        if not is_cf_page():
            time.sleep(1)
            if already_passed():
                log("✅ Cloudflare 验证已通过")
                return True
            if not is_cf_page():
                continue

        log(f"检测到 CF 验证页（第 {attempt}/{MAX_RETRIES} 次）...")
        time.sleep(2)

        # ── 策略 A：SeleniumBase UC 原生 Turnstile 处理 ──
        try:
            if hasattr(sb, "uc_gui_handle_cf_turnstile"):
                sb.uc_gui_handle_cf_turnstile()
                log("  [策略A] uc_gui_handle_cf_turnstile 调用完成")
                time.sleep(4)
                if already_passed():
                    log("✅ CF 已通过（策略A）")
                    return True
            else:
                warn("  [策略A] 当前 SeleniumBase 版本不支持 uc_gui_handle_cf_turnstile，请升级 >=4.30.0")
        except Exception as e:
            warn(f"  [策略A] 异常: {e}")

        # ── 策略 B：查找元素 + JS 点击 ───────────────────
        cb = _get_checkbox_element(sb)
        if cb:
            if _click_with_js(sb, cb):
                time.sleep(4)
                if already_passed():
                    log("✅ CF 已通过（策略B JS点击）")
                    return True

        # ── 策略 C：查找元素 + pyautogui 点击（动态坐标）──
        if cb:
            if _click_with_pyautogui(sb, cb):
                time.sleep(4)
                if already_passed():
                    log("✅ CF 已通过（策略C pyautogui）")
                    return True
                time.sleep(3)
                if already_passed():
                    log("✅ CF 已通过（策略C 延迟）")
                    return True

        # ── 策略 D：uc_gui_click_captcha 兜底 ────────────
        try:
            sb.uc_gui_click_captcha()
            log("  [策略D] uc_gui_click_captcha 完成")
            time.sleep(4)
            if already_passed():
                log("✅ CF 已通过（策略D）")
                return True
        except Exception as e:
            warn(f"  [策略D] 异常: {e}")

        warn(f"  第 {attempt} 次未通过，重新导航后重试...")
        try:
            cur_url = sb.get_current_url()
            sb.uc_open_with_reconnect(cur_url, reconnect_time=3)
            time.sleep(3)
        except Exception:
            time.sleep(5)

    warn("Cloudflare 处理超时，继续尝试...")
    return False


# ── 导航到指定 URL 并处理 CF ─────────────────────────────

def mask_pii(sb):
    """截图前用 JS 把用户卡片里的姓名、地址、顶栏用户名遮罩成 ████。"""
    sb.execute_script("""
        function maskEl(el) {
            if (el.dataset.piiMasked) return;
            el.dataset.piiOrig = el.innerHTML;
            el.dataset.piiMasked = '1';
            // 遮罩所有直接文本节点里的英文内容（姓名/地址）
            el.childNodes.forEach(function(n) {
                if (n.nodeType === 3 && /[A-Za-z]/.test(n.textContent)) {
                    n.textContent = n.textContent.replace(/[A-Za-z0-9][A-Za-z0-9\\s,\\.#-]{2,}/g, '████');
                }
            });
        }
        // 1. 左侧用户信息卡片（FreeCloudPanel 用 .card 包裹，h5/p 放姓名地址）
        document.querySelectorAll('.card h5, .card h4, .card p, .card address, .card-body p, .card-body h5')
            .forEach(maskEl);
        // 2. 顶栏右侧用户名下拉按钮
        document.querySelectorAll('.navbar-right a, .navbar .dropdown > a, .navbar .dropdown-toggle, [id*="nav"] .dropdown-toggle')
            .forEach(maskEl);
        // 3. 兜底：遮罩 #CLIENT_ID 行（如 "#2488 Donnell Daniel"）
        document.querySelectorAll('*').forEach(function(el) {
            if (el.children.length === 0) {
                var t = el.textContent || '';
                if (/#\\d+\\s+[A-Z]/.test(t)) maskEl(el.parentElement || el);
            }
        });
    """)

def unmask_pii(sb):
    """还原 mask_pii() 的遮罩，恢复真实 DOM。"""
    sb.execute_script("""
        document.querySelectorAll('[data-pii-masked]').forEach(function(el) {
            if (el.dataset.piiOrig !== undefined) {
                el.innerHTML = el.dataset.piiOrig;
                delete el.dataset.piiOrig;
                delete el.dataset.piiMasked;
            }
        });
    """)

def snap_safe(sb, name: str):
    """先遮罩 PII，截图，再还原。"""
    mask_pii(sb)
    snap(sb, name)
    unmask_pii(sb)

def goto(sb, url: str, reconnect_time: int = 3):
    """
    统一导航入口：
    用 uc_open_with_reconnect 打开页面（UC Mode 在重连时注入反检测脚本），
    然后立刻调用 handle_cloudflare。
    """
    log(f"导航: {url}")
    sb.uc_open_with_reconnect(url, reconnect_time=reconnect_time)
    time.sleep(2)            # 等页面开始渲染
    handle_cloudflare(sb)

# ── 关闭弹窗 ─────────────────────────────────────────────
def dismiss_popups(sb):
    for _ in range(3):
        result = sb.execute_script("""
            var btns = document.querySelectorAll('button, [role="button"], a');
            for (var i = 0; i < btns.length; i++) {
                var t = (btns[i].innerText || '').trim().toLowerCase();
                if (t === 'close' || t === '×' || t === 'x' || t === '关闭') {
                    btns[i].click();
                    return 'closed:' + btns[i].innerText.trim();
                }
            }
            return 'none';
        """)
        if result == "none":
            break
        log(f"关闭弹窗: {result}")
        time.sleep(0.5)

# ── 登录 ─────────────────────────────────────────────────
def login(sb) -> bool:
    """
    登录页 panel.freecloud.ltd/index.php?rp=/login 本身就有 CF 保护，
    goto() 打开后会立即触发 handle_cloudflare，通过后才填表单。
    """
    goto(sb, LOGIN_URL, reconnect_time=3)
    snap(sb, "01_login_page")

    cur = sb.get_current_url()
    page = sb.execute_script("return document.body.innerText || '';")

    # 已登录判断：URL 已跳转离开登录页，且页面有仪表盘等登录后才有的文字
    # 注意：登录页导航栏本身含有"产品服务"，不能用它判断登录状态！
    already_logged = (
        "clientarea" in cur and "rp=/login" not in cur
    ) or any(kw in page for kw in ["仪表盘", "Hello,", "您好,", "My Account"])
    if already_logged:
        log("✅ 已是登录状态，跳过登录")
        return True

    log("填写登录表单...")

    # 邮箱 —— 用 JS 赋值（比 send_keys 更不容易被 CF 检测）
    filled_email = sb.execute_script(f"""
        var el = document.querySelector('input[name="username"]')
               || document.querySelector('#inputEmail')
               || document.querySelector('input[type="email"]')
               || document.querySelector('input[placeholder*="邮"]');
        if (!el) return 'no_email_field';
        el.focus();
        el.value = {json.dumps(EMAIL)};
        el.dispatchEvent(new Event('input',  {{bubbles:true}}));
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        return 'ok:' + (el.name || el.id);
    """)
    log(f"邮箱填写: {filled_email}")
    time.sleep(0.4)

    # 密码
    filled_pass = sb.execute_script(f"""
        var el = document.querySelector('input[name="password"]')
               || document.querySelector('input[type="password"]');
        if (!el) return 'no_pass_field';
        el.focus();
        el.value = {json.dumps(PASSWORD)};
        el.dispatchEvent(new Event('input',  {{bubbles:true}}));
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        return 'ok';
    """)
    log(f"密码填写: {filled_pass}")
    time.sleep(0.4)

    # 截图前临时遮罩邮箱字段，避免敏感信息泄露
    sb.execute_script("""
        var el = document.querySelector('input[name="username"]') || document.querySelector('#inputEmail');
        if (el) { el.setAttribute('data-real', el.value); el.value = '●●●●●●●●●●●●'; el.type = 'text'; }
    """)
    snap(sb, "01b_before_submit")
    sb.execute_script("""
        var el = document.querySelector('input[name="username"]') || document.querySelector('#inputEmail');
        if (el && el.getAttribute('data-real')) { el.value = el.getAttribute('data-real'); el.removeAttribute('data-real'); }
    """)

    # 点击登录按钮
    clicked = sb.execute_script("""
        var btn = document.querySelector('#login')
                  || document.querySelector('button[type="submit"]')
                  || document.querySelector('input[type="submit"]');
        if (btn) { btn.click(); return 'clicked:' + (btn.id || btn.type); }
        return 'not_found';
    """)
    log(f"登录按钮点击: {clicked}")

    # 等待跳转 clientarea（可能中途还有一层 CF）
    deadline = time.time() + 20
    while time.time() < deadline:
        cur = sb.get_current_url()
        if "clientarea" in cur:
            break
        page = sb.execute_script("return document.body.innerText || '';")
        # 又遇到 CF，处理它
        if "just a moment" in page.lower() or "verify you are human" in page.lower():
            log("登录后遇到 CF，再次处理...")
            handle_cloudflare(sb)
        time.sleep(1)

    cur = sb.get_current_url()
    page = sb.execute_script("return document.body.innerText || '';")
    if ("clientarea" in cur and "rp=/login" not in cur) or any(kw in page for kw in ["仪表盘", "Hello,", "您好,", "My Account"]):
        log("✅ 登录成功")
        snap_safe(sb, "02_after_login")
        return True

    warn(f"登录失败，当前: {cur}")
    snap(sb, "02_login_failed")
    return False

# ── 每日签到 ─────────────────────────────────────────────
def do_checkin(sb) -> str | None:
    """
    clientarea.php 页面向下滚动，找绿色"每日签到 (+1积分)"按钮点击。
    """
    log("前往用户中心页面（签到）...")
    goto(sb, CLIENTAREA, reconnect_time=2)
    dismiss_popups(sb)
    snap_safe(sb, "03_clientarea")

    log("向下滚动寻找签到按钮...")
    found = False
    for scroll_y in [300, 600, 900, 1200, 1500, 2000, 2500]:
        sb.execute_script(f"window.scrollTo(0, {scroll_y});")
        time.sleep(0.7)

        result = sb.execute_script("""
            var all = document.querySelectorAll('button, a, div[onclick], span[onclick], input[type="button"]');
            for (var i = 0; i < all.length; i++) {
                var t = (all[i].innerText || all[i].textContent || all[i].value || '').trim();
                if (t.includes('每日签到') || t.includes('+1积分') || t === '签到') {
                    var style = getComputedStyle(all[i]);
                    var rect  = all[i].getBoundingClientRect();
                    if (style.display !== 'none' && style.visibility !== 'hidden' && rect.height > 0) {
                        all[i].scrollIntoView({block:'center'});
                        all[i].click();
                        return 'clicked:' + t;
                    }
                }
            }
            return 'not_found';
        """)

        if result and "not_found" not in str(result):
            log(f"✅ 点击签到按钮: {result}")
            found = True
            time.sleep(2)

            # 处理可能弹出的确认弹窗
            for _ in range(5):
                confirm = sb.execute_script("""
                    var btns = document.querySelectorAll('button, a');
                    for (var i = 0; i < btns.length; i++) {
                        var t = (btns[i].innerText || '').trim();
                        if ((t === '确定' || t === 'OK' || t === '确认') && btns[i].offsetParent !== null) {
                            btns[i].click();
                            return 'confirmed:' + t;
                        }
                    }
                    return 'none';
                """)
                if confirm == "none":
                    break
                log(f"弹窗确认: {confirm}")
                time.sleep(1)
            break

    if not found:
        page = sb.execute_script("return document.body.innerText || '';")
        if "今日已签" in page or "已签到" in page:
            log("今日已签到过了")
        else:
            warn("未找到签到按钮，截图记录")
            snap(sb, "03b_no_checkin_btn")

    sb.execute_script("window.scrollTo(0, 0);")  # 滚回顶部，让积分卡片可见
    time.sleep(0.5)
    snap_safe(sb, "03c_after_checkin")

    # 刷新后读积分
    time.sleep(1)
    sb.refresh()
    time.sleep(2)
    page = sb.execute_script("return document.body.innerText || '';")

    # 先用 JS 直接读积分 DOM（更可靠），再 fallback 到 regex
    balance = sb.execute_script("""
        // 找包含"积分"文字的元素
        var els = document.querySelectorAll('*');
        for (var i = 0; i < els.length; i++) {
            var t = els[i].childNodes.length === 1 && els[i].childNodes[0].nodeType === 3
                    ? els[i].innerText.trim() : '';
            var m = t.match(/([\\d.]+)\\s*积分/);
            if (m) return m[1];
        }
        return null;
    """)
    if not balance:
        bal = (re.search(r'([\d.]+)\s*积分', page))
        balance = bal.group(1) if bal else None
    log(f"当前积分: {balance}")
    return balance

# ── 读取服务到期日 ────────────────────────────────────────
def get_service_expiry(sb) -> tuple[str | None, int | None]:
    log("前往服务页面读取到期日...")
    goto(sb, SERVICES_URL, reconnect_time=2)
    snap_safe(sb, "04_services_page")

    # JS 优先从表格"下次付款日期"列读
    expiry_str = sb.execute_script("""
        var tables = document.querySelectorAll('table');
        for (var t = 0; t < tables.length; t++) {
            var headers = tables[t].querySelectorAll('th');
            var colIdx = -1;
            for (var i = 0; i < headers.length; i++) {
                var ht = (headers[i].innerText || '').trim();
                if (ht.includes('付款') || ht.includes('到期') || ht.includes('Next') || ht.includes('Due')) {
                    colIdx = i; break;
                }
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
        // 兜底：有效服务行里的日期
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
        page = sb.execute_script("return document.body.innerText || '';")
        m = re.search(r'(\d{4})[/\-](\d{2})[/\-](\d{2})', page)
        if m:
            expiry_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    if not expiry_str:
        log("未找到服务到期日")
        return None, None

    try:
        expiry = datetime.strptime(expiry_str, "%Y-%m-%d")
        remain = (expiry - datetime.now()).days
        log(f"服务到期日: {expiry_str}，剩余 {remain} 天")
        return expiry_str, remain
    except Exception as e:
        warn(f"日期解析失败: {e}")
        return expiry_str, None

# ── 续费服务 ─────────────────────────────────────────────
def do_renew(sb) -> bool:
    """
    前往续费页（service-renewals），点"添加到购物车" → 结账（积分支付）。
    """
    log("前往续费服务页面...")
    goto(sb, RENEWALS_URL, reconnect_time=2)
    snap(sb, "05_renewals_page")

    # 点"添加到购物车"
    add_cart = sb.execute_script("""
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
    log(f"添加购物车: {add_cart}")

    if "not_found" in str(add_cart):
        warn("未找到'添加到购物车'按钮")
        snap(sb, "05b_no_add_cart")
        return False

    time.sleep(2)
    snap(sb, "05b_after_add_cart")

    # 点"结账"
    checkout = sb.execute_script("""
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
    log(f"结账: {checkout}")

    if "not_found" in str(checkout):
        log("未找到结账按钮，直接访问购物车结账页...")
        goto(sb, f"{BASE_URL}/cart.php?a=checkout", reconnect_time=2)

    time.sleep(2)
    snap(sb, "05c_checkout_page")

    # 确认订单
    confirm = sb.execute_script("""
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
    log(f"确认订单: {confirm}")
    time.sleep(3)
    snap(sb, "05d_after_confirm")

    cur_url = sb.get_current_url()
    page    = sb.execute_script("return document.body.innerText || '';")
    if "成功" in page or "success" in page.lower() or "invoice" in cur_url or "order" in cur_url:
        log("✅ 续费成功")
        return True
    warn(f"续费结果不确定，当前: {cur_url}")
    return False

# ── 录屏（截图序列 → ffmpeg MP4）────────────────────────
class ScreenRecorder:
    """
    每隔 interval 秒截一帧存到 screenshots/rec/，
    脚本结束时用 ffmpeg 合成 MP4，方便回放调试 CF 验证过程。
    设置环境变量 ENABLE_RECORDING=false 可关闭。
    """
    def __init__(self, sb, interval: float = 2.0):
        self.sb        = sb
        self.interval  = interval
        self._frames: list[Path] = []
        self._running  = False
        self._thread: threading.Thread | None = None
        self._idx      = 0

    def start(self):
        if not ENABLE_RECORDING:
            return
        self._running = True
        self._thread  = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        log("🎬 录屏已启动（设 ENABLE_RECORDING=false 可关闭）")

    def _loop(self):
        while self._running:
            try:
                p = REC_FRAME_DIR / f"rec_{self._idx:04d}.png"
                self.sb.save_screenshot(str(p))
                self._frames.append(p)
                self._idx += 1
            except Exception:
                pass
            time.sleep(self.interval)

    def stop(self, name: str = "run") -> str | None:
        if not ENABLE_RECORDING:
            return None
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
        if not self._frames:
            warn("录屏：无帧，跳过合成")
            return None
        return self._compile(name)

    def _compile(self, name: str) -> str | None:
        if not shutil.which("ffmpeg"):
            warn("ffmpeg 未安装，录屏帧保留在 screenshots/rec/，视频未生成")
            return None
        concat = RECORDING_DIR / "frames.txt"
        with open(concat, "w") as f:
            for p in self._frames:
                f.write(f"file '{p.resolve()}'\n")
                f.write(f"duration {self.interval}\n")
            if self._frames:
                f.write(f"file '{self._frames[-1].resolve()}'\n")
        out = RECORDING_DIR / f"{name}.mp4"
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat),
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "10",
            str(out),
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if r.returncode == 0:
                log(f"🎬 录屏已保存: {out}")
                return str(out)
            else:
                warn(f"ffmpeg 合成失败:\n{r.stderr[-400:]}")
                return None
        except Exception as e:
            warn(f"ffmpeg 异常: {e}")
            return None


# ── 主流程 ────────────────────────────────────────────────
def run():
    if not EMAIL or not PASSWORD:
        raise RuntimeError("缺少环境变量: EMAIL 或 PASSWORD")

    log(f"▶ 开始执行 FreeCloud Panel 签到+续费")
    log(f"  代理: {PROXY}")
    log(f"  续费阈值: ≤ {RENEW_THRESHOLD_DAYS} 天")

    # 把代理参数传给 Chrome
    # SeleniumBase Driver(uc=True) 通过 chromium_arg 传 --proxy-server
    proxy_arg = f"--proxy-server={PROXY}"

    driver = Driver(
        uc=True,
        headless=False,      # 配合 Xvfb 使用，不能用 headless（UC Mode 限制）
        undetectable=True,
        chromium_arg=(
            f"--no-sandbox,--disable-dev-shm-usage,--disable-gpu,"
            f"--window-size=1280,800,{proxy_arg}"
        ),
    )

    results = {
        "checkin": False,
        "balance": None,
        "expiry":  None,
        "remain":  None,
        "renewed": False,
    }

    with driver as sb:
        recorder = ScreenRecorder(sb, interval=2.0)
        recorder.start()
        try:
            # ① 登录（包含 CF 处理）
            if not login(sb):
                send_notify("❌ FreeCloud 登录失败", "请检查账号密码或网络/代理")
                recorder.stop("run-login-fail")
                return

            # ② 每日签到
            balance = do_checkin(sb)
            results["balance"] = balance
            results["checkin"] = True

            # ③ 读取服务到期日
            expiry_str, remain = get_service_expiry(sb)
            results["expiry"] = expiry_str
            results["remain"] = remain

            # ④ 续费判断
            if remain is not None and remain <= RENEW_THRESHOLD_DAYS:
                log(f"⚠️ 剩余 {remain} 天 ≤ {RENEW_THRESHOLD_DAYS}，触发续费")
                ok = do_renew(sb)
                results["renewed"] = ok
                if ok:
                    time.sleep(2)
                    new_expiry, new_remain = get_service_expiry(sb)
                    if new_expiry:
                        results["expiry"] = new_expiry
                        results["remain"] = new_remain
            elif remain is not None:
                log(f"✅ 剩余 {remain} 天，无需续费")
            else:
                log("未能读取到期日，跳过续费")

            snap_safe(sb, "99_final")

        except Exception as e:
            err(f"异常: {e}")
            traceback.print_exc()
            snap_safe(sb, "99_error")
            send_notify("❌ FreeCloud 脚本异常", str(e))
            recorder.stop("run-error")
            sys.exit(1)
        finally:
            video = recorder.stop("run")
            if video:
                log(f"录屏保存于: {video}")

    # ── 汇总推送 ──────────────────────────────────────────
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
    log(f"\n{'='*40}\n{content}\n{'='*40}")
    send_notify("📋 FreeCloud 每日任务", content)


if __name__ == "__main__":
    run()
