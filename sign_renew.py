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
# 录屏帧分析结论：
#   - checkbox 不在 challenges.cloudflare.com iframe 里（selector 全部失效）
#   - checkbox 渲染在主文档（或 shadow DOM）中，位置稳定
#   - 截图分辨率 1050x693，窗口 1280x800，checkbox CSS 坐标约 (147, 388)
#   - 窗口从屏幕 (0,0) 开始，无需加 screenX/Y 偏移（Xvfb 环境）

def _js_click_cf_checkbox(sb) -> bool:
    """
    策略A：通过 JS 找到 CF checkbox 元素直接 dispatch click 事件。
    覆盖 shadow DOM 场景（CF Turnstile widget 常用 shadow root 封装）。
    """
    result = sb.execute_script("""
        // 方式1：直接找 input[type=checkbox]
        var cb = document.querySelector('input[type="checkbox"]');
        if (cb) { cb.click(); return 'direct-checkbox'; }

        // 方式2：穿透 shadow DOM（CF Turnstile 常见结构）
        function deepQuery(root, sel) {
            var el = root.querySelector(sel);
            if (el) return el;
            var all = root.querySelectorAll('*');
            for (var i = 0; i < all.length; i++) {
                if (all[i].shadowRoot) {
                    var found = deepQuery(all[i].shadowRoot, sel);
                    if (found) return found;
                }
            }
            return null;
        }
        var cb2 = deepQuery(document, 'input[type="checkbox"]');
        if (cb2) { cb2.click(); return 'shadow-checkbox'; }

        // 方式3：找 CF widget div/span 容器直接点
        var widget = document.querySelector(
            '[class*="cf-turnstile"], [id*="cf-turnstile"], ' +
            '[class*="challenge"], [id*="challenge-stage"], ' +
            '[class*="chl-body"]'
        );
        if (widget) { widget.click(); return 'widget-click:' + widget.tagName; }

        return 'not_found';
    """)
    log(f"  [JS点击] 结果: {result}")
    return result != 'not_found'


def _pyautogui_click_cf(sb) -> bool:
    """
    策略B：用 pyautogui 在 checkbox 的固定屏幕坐标直接点击。
    坐标来源：录屏帧像素分析（1050x693截图 → checkbox中心(126,336)）
    截图分辨率 == CSS px（DevicePixelRatio=1），无需乘缩放系数。
    screen_x = win_x + cb_css_x
    screen_y = win_y + toolbar_h + cb_css_y
    实测（win=(20,54), toolbar=87）: screen=(146,477)
    """
    try:
        import pyautogui
        pyautogui.FAILSAFE = False

        # 动态获取 toolbar 高度（更准确）
        try:
            dims = sb.execute_script("""
                return {
                    outerH: window.outerHeight,
                    innerH: window.innerHeight,
                    screenX: window.screenX || 0,
                    screenY: window.screenY || 0
                };
            """)
            toolbar_h = dims['outerH'] - dims['innerH']
            win_x     = dims['screenX']
            win_y     = dims['screenY']
        except Exception:
            toolbar_h, win_x, win_y = 74, 0, 0

        # checkbox 固定 CSS 坐标（录屏帧像素直读，1050x693截图即为CSS px，不乘缩放）
        cb_css_x = 126
        cb_css_y = 336

        screen_x = win_x + cb_css_x
        screen_y = win_y + toolbar_h + cb_css_y

        log(f"  [pyautogui] toolbar={toolbar_h}, win=({win_x},{win_y}), 点击=({screen_x},{screen_y})")
        pyautogui.moveTo(screen_x, screen_y, duration=0.4)
        time.sleep(0.3)
        pyautogui.click(screen_x, screen_y)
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

    录屏帧分析结论：
      - iframe selector 在此页面全部失效（checkbox 不在 CF iframe 里）
      - uc_gui_handle_cf_turnstile 在 Driver(uc=True) 模式下不存在
      - checkbox 位置稳定，可用固定坐标点击
      - 每次重试前先重新导航，让 CF 给新的 Ray ID（换 session 更易过）

    策略顺序（每轮）：
      A. JS 穿透 shadow DOM 点击 checkbox
      B. pyautogui 固定坐标点击
      C. uc_gui_click_captcha 兜底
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

        # 等页面完全渲染（checkbox 出现）
        time.sleep(2)

        # ── 策略 A：JS shadow DOM 点击 ───────────────────
        if _js_click_cf_checkbox(sb):
            time.sleep(4)
            if already_passed():
                log("✅ CF 已通过（策略A JS点击）")
                return True

        # ── 策略 B：pyautogui 固定坐标点击 ───────────────
        if _pyautogui_click_cf(sb):
            time.sleep(4)
            if already_passed():
                log("✅ CF 已通过（策略B 坐标点击）")
                return True
            # 等待可能的二次验证
            time.sleep(3)
            if already_passed():
                log("✅ CF 已通过（策略B 延迟）")
                return True

        # ── 策略 C：uc_gui_click_captcha 兜底 ────────────
        try:
            sb.uc_gui_click_captcha()
            log("  [策略C] uc_gui_click_captcha 完成")
            time.sleep(4)
            if already_passed():
                log("✅ CF 已通过（策略C）")
                return True
        except Exception as e:
            warn(f"  [策略C] uc_gui_click_captcha 异常: {e}")

        warn(f"  第 {attempt} 次未通过，重新导航后重试...")
        # 重新导航让 CF 给新 Ray ID（换 session 更容易通过）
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
                    n.textContent = n.textContent.replace(/[A-Za-z0-9][A-Za-z0-9\s,\.#-]{2,}/g, '████');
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
                if (/#\d+\s+[A-Z]/.test(t)) maskEl(el.parentElement || el);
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
    然后立刻调用 handle_cloudflare，再自动关闭所有弹窗。
    """
    log(f"导航: {url}")
    sb.uc_open_with_reconnect(url, reconnect_time=reconnect_time)
    time.sleep(2)            # 等页面开始渲染
    handle_cloudflare(sb)
    dismiss_popups(sb)       # 每次导航后统一清除弹窗

# ── 关闭弹窗 ─────────────────────────────────────────────
def dismiss_popups(sb):
    """
    统一弹窗处理：关闭所有遮挡操作的弹窗。
    包括群组推广弹窗（"继续"按钮）和普通关闭按钮。
    每次导航后自动调用，最多循环5次直到没有弹窗为止。
    """
    for attempt in range(5):
        result = sb.execute_script("""
            var btns = document.querySelectorAll('button, [role="button"], a');
            for (var i = 0; i < btns.length; i++) {
                if (btns[i].offsetParent === null) continue; // 跳过不可见元素
                var t = (btns[i].innerText || '').trim();
                var tl = t.toLowerCase();
                // 群组推广弹窗的"继续"按钮
                if (t === '继续' || tl === 'continue') {
                    btns[i].click();
                    return 'dismissed:继续';
                }
                // 普通关闭按钮
                if (tl === 'close' || t === '×' || t === 'x' || t === '关闭') {
                    btns[i].click();
                    return 'dismissed:' + t;
                }
            }
            return 'none';
        """)
        if result == 'none':
            break
        log(f"[弹窗] 第{attempt+1}次: {result}")
        time.sleep(0.8)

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
            var m = t.match(/([\d.]+)\s*积分/);
            if (m) return m[1];
        }
        return null;
    """)
    if not balance:
        bal = (re.search(r'([\d.]+)\s*积分', page))
        balance = bal.group(1) if bal else None
    log(f"当前积分: {balance}")
    return balance

# ── 只读积分（不签到，续费后用）────────────────────────────
def do_checkin_balance_only(sb) -> str | None:
    """续费成功后重新读取积分余额，不执行签到操作。"""
    try:
        goto(sb, CLIENTAREA_URL, reconnect_time=2)
        sb.execute_script("window.scrollTo(0, 0);")
        time.sleep(1)
        page = sb.execute_script("return document.body.innerText || '';")
        balance = sb.execute_script("""
            var els = document.querySelectorAll('*');
            for (var i = 0; i < els.length; i++) {
                var t = els[i].childNodes.length === 1 && els[i].childNodes[0].nodeType === 3
                        ? els[i].innerText.trim() : '';
                var m = t.match(/([\d.]+)\s*积分/);
                if (m) return m[1];
            }
            return null;
        """)
        if not balance:
            bal = re.search(r'([\d.]+)\s*积分', page)
            balance = bal.group(1) if bal else None
        log(f"续费后积分: {balance}")
        return balance
    except Exception as e:
        warn(f"读取积分失败: {e}")
        return None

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
                        var m = ct.match(/(\d{4})[\/\-](\d{2})[\/\-](\d{2})/);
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
                var m = rt.match(/(\d{4})[\/\-](\d{2})[\/\-](\d{2})/);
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

    # 弹窗已由 goto() 自动处理，此处仅截图记录
    snap(sb, "05c2_after_popup")

    # ── 步骤2: 确认购物车有商品（右侧显示5.00积分）────────────────────
    cart_total = sb.execute_script("""
        var el = document.querySelector('.order-total, #orderSummary, .panel-summary');
        return el ? el.innerText.trim().substring(0, 100) : 'not_found';
    """)
    log(f"[结账流程] 步骤2: 购物车状态: {cart_total}")

    # ── 步骤3: 滚动到底部，勾选服务条款──────────────────────────────
    log("[结账流程] 步骤3: 滚动到底部 + 勾选TOS")
    sb.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(1.5)

    # 找 iCheck-helper 的屏幕坐标，用 pyautogui 点击
    tos_result = sb.execute_script("""
        var cb = document.querySelector('input[data-tos-checkbox]');
        var helper = cb ? cb.parentElement.querySelector('.iCheck-helper') : null;
        if (!helper) {
            var wrappers = document.querySelectorAll('.checkbox-styled, #tos-checkbox, [id*="tos"]');
            for (var i = 0; i < wrappers.length; i++) {
                helper = wrappers[i].querySelector('.iCheck-helper');
                if (helper) break;
            }
        }
        var target = helper || cb;
        if (!target) return 'not_found';
        target.scrollIntoView({block: 'center'});
        var rect = target.getBoundingClientRect();
        var checked = cb ? cb.checked : false;
        return 'coords:' + Math.round(rect.left + rect.width/2) + ':' + Math.round(rect.top + rect.height/2) + ':checked=' + checked;
    """)
    log(f"[结账流程] TOS元素: {tos_result}")

    if tos_result and tos_result.startswith('coords:'):
        parts = tos_result.split(':')
        cx, cy = int(parts[1]), int(parts[2])
        already_checked = 'checked=True' in tos_result
        if already_checked:
            log("[结账流程] TOS已勾选，跳过点击")
        else:
            offset = sb.execute_script("""
                return {
                    ox: window.screenX + (window.outerWidth - window.innerWidth) / 2,
                    oy: window.screenY + (window.outerHeight - window.innerHeight)
                };
            """)
            screen_x = int(offset['ox']) + cx
            screen_y = int(offset['oy']) + cy
            import pyautogui
            pyautogui.click(screen_x, screen_y)
            log(f"[结账流程] TOS pyautogui点击: viewport=({cx},{cy}) screen=({screen_x},{screen_y})")
            time.sleep(1)
            # 验证是否勾上
            checked_now = sb.execute_script("var cb = document.querySelector('input[data-tos-checkbox]'); return cb ? cb.checked : null;")
            log(f"[结账流程] TOS勾选验证: {checked_now}")
    else:
        log(f"[结账流程] TOS未找到，跳过")

    snap(sb, "05c3_after_tos")

    # ── 步骤4: 点击右侧"结账"按钮提交订单────────────────────────────
    log("[结账流程] 步骤4: 点击结账/提交订单按钮")
    time.sleep(1)

    # 列出当前所有可见按钮（调试用）
    visible_btns = sb.execute_script("""
        var btns = document.querySelectorAll('button, a.btn, input[type="submit"]');
        var result = [];
        for (var i = 0; i < btns.length; i++) {
            if (btns[i].offsetParent !== null) {
                result.push((btns[i].innerText || btns[i].value || '').trim().substring(0, 30));
            }
        }
        return result.join(' | ');
    """)
    log(f"[结账流程] 当前可见按钮: {visible_btns}")

    confirm = sb.execute_script("""
        // 优先：右侧 sidebar 内的结账/提交按钮
        var sidebar = document.querySelector('.sidebar-sticky, .order-summary, #orderSummary, .panel-summary');
        if (sidebar) {
            var sideBtn = sidebar.querySelector('a.btn, button, input[type="submit"]');
            if (sideBtn && sideBtn.offsetParent !== null) {
                var st = (sideBtn.innerText || sideBtn.value || '').trim();
                sideBtn.scrollIntoView({block: 'center'});
                sideBtn.click();
                return 'clicked:sidebar:' + st;
            }
        }
        // 次选：文字匹配
        var btns = document.querySelectorAll('button, a, input[type="submit"]');
        var keywords = ['完成订单','确认订单','提交订单','结账','checkout','complete order','place order'];
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim().toLowerCase();
            for (var k = 0; k < keywords.length; k++) {
                if (t.includes(keywords[k]) && btns[i].offsetParent !== null) {
                    btns[i].scrollIntoView({block: 'center'});
                    btns[i].click();
                    return 'clicked:text:' + t;
                }
            }
        }
        return 'not_found';
    """)
    log(f"[结账流程] 步骤4结果: {confirm}")
    time.sleep(5)
    snap(sb, "05d_after_confirm")

    cur_url = sb.get_current_url()
    page_title = sb.execute_script("return document.title || '';")
    page = sb.execute_script("return document.body.innerText || '';")

    log(f"[续费结果] URL: {cur_url}")
    log(f"[续费结果] 标题: {page_title}")
    log(f"[续费结果] 含'成功': {'成功' in page} | 含'invoice'/'order': {'invoice' in cur_url or 'order' in cur_url}")
    log(f"[续费结果] 跳出cart: {'cart' not in cur_url.lower()}")

    # cart.php?a=complete 是 WHMCS 标准成功页，单独判断
    is_cart_complete = 'cart.php' in cur_url.lower() and 'a=complete' in cur_url.lower()
    # 其他成功URL（已跳出购物车）
    SUCCESS_URLS = ['invoice', 'order', 'dashboard', 'clientarea', 'thankyou']
    SUCCESS_TEXTS = ['成功', '续费成功', '订单已', 'order placed', 'thank you', 'order confirmed', 'payment successful']

    url_ok = is_cart_complete or (any(k in cur_url.lower() for k in SUCCESS_URLS) and 'cart' not in cur_url.lower())
    text_ok = any(k in page.lower() for k in SUCCESS_TEXTS)

    log(f"[续费结果] cart_complete={is_cart_complete}, url_ok={url_ok}, text_ok={text_ok}")

    if url_ok or text_ok:
        log(f"✅ 续费成功（url_ok={url_ok}, text_ok={text_ok}）")
        return True
    warn(f"续费结果不确定，当前: {cur_url} | 标题: {page_title}")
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
        "old_expiry":  None,
        "old_balance": None,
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
                old_expiry = expiry_str
                old_remain = remain
                old_balance = balance
                ok = do_renew(sb)
                results["renewed"] = ok
                if ok:
                    time.sleep(3)
                    # 续费成功后重新读取积分和到期日
                    new_balance = do_checkin_balance_only(sb)
                    new_expiry, new_remain = get_service_expiry(sb)
                    results["old_expiry"] = old_expiry
                    results["old_balance"] = old_balance
                    if new_expiry:
                        results["expiry"] = new_expiry
                        results["remain"] = new_remain
                    if new_balance:
                        results["balance"] = new_balance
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
            lines.append("✅ 续费成功")
            if results.get("old_expiry") and results["old_expiry"] != results["expiry"]:
                lines.append(f"  到期日：{results['old_expiry']} → {results['expiry']}")
            if results.get("old_balance") and results["old_balance"] != results["balance"]:
                lines.append(f"  积分：{results['old_balance']} → {results['balance']}")
        elif results["renewed"] is False:
            lines.append("❌ 续费失败，请手动检查")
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
