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

# ── Cloudflare Managed Challenge / Turnstile 处理（核心）─
def _wait_for_cf_iframe(sb, timeout: int = 15) -> bool:
    """等待 CF challenge iframe 出现在 DOM 里，最多等 timeout 秒。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if sb.is_element_present("iframe[src*='challenges.cloudflare.com']"):
                return True
            if sb.is_element_present("iframe[title*='cloudflare']"):
                return True
            if sb.execute_script(
                "return !!document.querySelector('iframe[id^=\"cf-\"]')"
            ):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _click_cf_checkbox_by_coord(sb) -> bool:
    """
    通过计算 iframe 在屏幕上的绝对坐标，用 pyautogui 直接点击 checkbox。
    这是处理 Managed Challenge 独立验证页的核心方案：
    checkbox 在 <iframe> 内，uc_gui_click_captcha() 的坐标计算以整个页面为基准，
    在独立验证页上会打偏。这里先拿到 iframe 的 boundingClientRect，
    再加上浏览器窗口在屏幕上的偏移，得到真实屏幕坐标后用 pyautogui 点击。
    """
    try:
        import pyautogui
        pyautogui.FAILSAFE = False

        # 获取 iframe 元素的屏幕位置
        rect = sb.execute_script("""
            var selectors = [
                "iframe[src*='challenges.cloudflare.com']",
                "iframe[title*='cloudflare']",
                "iframe[title*='Cloudflare']",
                "iframe[id^='cf-']"
            ];
            for (var i = 0; i < selectors.length; i++) {
                var el = document.querySelector(selectors[i]);
                if (el) {
                    var r = el.getBoundingClientRect();
                    return {x: r.left, y: r.top, w: r.width, h: r.height, found: true};
                }
            }
            return {found: false};
        """)

        if not rect or not rect.get("found"):
            warn("未找到 CF iframe 元素，无法计算坐标")
            return False

        # 获取浏览器窗口在屏幕的位置（Chrome DevTools Protocol）
        win_pos = sb.execute_script("""
            return {
                outerWidth:  window.outerWidth,
                innerWidth:  window.innerWidth,
                outerHeight: window.outerHeight,
                innerHeight: window.innerHeight,
                screenX:     window.screenX || window.screenLeft || 0,
                screenY:     window.screenY || window.screenTop  || 0,
                devicePixelRatio: window.devicePixelRatio || 1
            };
        """)

        # 计算 chrome toolbar 高度（outerHeight - innerHeight）
        toolbar_h = win_pos["outerHeight"] - win_pos["innerHeight"]
        win_x     = win_pos["screenX"]
        win_y     = win_pos["screenY"]
        dpr       = win_pos["devicePixelRatio"]

        # Checkbox 在 iframe 左侧约 17px，垂直居中
        iframe_x   = rect["x"]
        iframe_y   = rect["y"]
        iframe_h   = rect["h"]

        # checkbox 绝对屏幕坐标（CSS px → 屏幕 px 需乘 DPR，但 pyautogui 用 CSS px）
        screen_x = int(win_x + iframe_x + 17)
        screen_y = int(win_y + toolbar_h + iframe_y + iframe_h / 2)

        log(f"  iframe 位置: ({iframe_x:.0f}, {iframe_y:.0f}), 高度:{iframe_h:.0f}")
        log(f"  窗口偏移: ({win_x}, {win_y}), toolbar:{toolbar_h}")
        log(f"  pyautogui 点击坐标: ({screen_x}, {screen_y})")

        # 移动 + 点击
        pyautogui.moveTo(screen_x, screen_y, duration=0.3)
        time.sleep(0.2)
        pyautogui.click(screen_x, screen_y)
        log("  pyautogui 点击完成")
        return True

    except ImportError:
        warn("pyautogui 未安装，跳过坐标点击策略")
        return False
    except Exception as e:
        warn(f"坐标点击异常: {e}")
        return False


def handle_cloudflare(sb, timeout: int = 60):
    """
    处理 Cloudflare Managed Challenge（独立验证页，checkbox 在 iframe 里）。

    策略（4 层，按优先级依次尝试）：
      1. uc_gui_handle_cf_turnstile()  —— SeleniumBase 内置 Turnstile 处理
      2. _click_cf_checkbox_by_coord() —— pyautogui 精确坐标点击（主力方案）
      3. uc_gui_click_captcha()        —— SeleniumBase 通用 captcha 点击（兜底）
      4. 全部失败则等 4 秒重试，最多 MAX_RETRIES 次
    """
    MAX_RETRIES = 6
    retry_count = 0
    deadline    = time.time() + timeout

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

    while time.time() < deadline and retry_count < MAX_RETRIES:
        try:
            cur_url = sb.get_current_url()
            page    = sb.execute_script("return document.body.innerText || '';")
        except Exception:
            time.sleep(1)
            continue

        if already_passed():
            log("✅ Cloudflare 验证已通过")
            return True

        is_challenge = (
            "challenge" in cur_url
            or "turnstile" in cur_url.lower()
            or "just a moment" in page.lower()
            or "verify you are human" in page.lower()
            or "performing security verification" in page.lower()
            or "enable javascript" in page.lower()
            or "checking your browser" in page.lower()
        )
        try:
            has_iframe = (
                sb.is_element_present("iframe[src*='challenges.cloudflare.com']")
                or sb.is_element_present("iframe[title*='cloudflare']")
                or sb.execute_script("return !!document.querySelector('iframe[id^=\"cf-\"]')")
            )
        except Exception:
            has_iframe = False

        if not (is_challenge or has_iframe):
            time.sleep(1)
            continue

        retry_count += 1
        log(f"检测到 Cloudflare 验证（第 {retry_count}/{MAX_RETRIES} 次）...")

        # 等 iframe 完全加载（增加到 15 秒）
        iframe_ready = _wait_for_cf_iframe(sb, timeout=15)
        if not iframe_ready:
            log("  CF iframe 尚未出现，继续等待...")
            time.sleep(3)

        # ── 策略 1：SeleniumBase 内置 Turnstile 处理 ──────
        try:
            sb.uc_gui_handle_cf_turnstile()
            log("  [策略1] uc_gui_handle_cf_turnstile 完成")
            time.sleep(2)
            if already_passed():
                log("✅ CF 已通过（策略1）")
                return True
        except Exception as e:
            warn(f"  [策略1] uc_gui_handle_cf_turnstile 异常: {e}")

        # ── 策略 2：pyautogui 精确坐标点击 checkbox ───────
        if _click_cf_checkbox_by_coord(sb):
            time.sleep(3)   # 给 CF 验证动画时间
            if already_passed():
                log("✅ CF 已通过（策略2 坐标点击）")
                return True
            # 有时候点完 checkbox 会出现二次验证图片，再等一下
            time.sleep(3)
            if already_passed():
                log("✅ CF 已通过（策略2 延迟）")
                return True

        # ── 策略 3：SeleniumBase 通用 captcha 点击 ────────
        try:
            sb.uc_gui_click_captcha()
            log("  [策略3] uc_gui_click_captcha 完成")
            time.sleep(3)
            if already_passed():
                log("✅ CF 已通过（策略3）")
                return True
        except Exception as e:
            warn(f"  [策略3] uc_gui_click_captcha 异常: {e}")

        warn(f"  第 {retry_count} 次未通过，等待 4 秒后重试...")
        time.sleep(4)

    warn("Cloudflare 处理超时，继续尝试...")
    return False

# ── 导航到指定 URL 并处理 CF ─────────────────────────────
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

    # 已登录直接跳过
    if "clientarea" in cur or any(kw in page for kw in ["仪表盘", "产品服务"]):
        log("✅ 已是登录状态，跳过登录")
        return True

    log("填写登录表单...")

    # 邮箱 —— 用 JS 赋值（比 send_keys 更不容易被 CF 检测）
    filled_email = sb.execute_script(f"""
        var el = document.querySelector('input[name="email"]')
               || document.querySelector('input[type="email"]')
               || document.querySelector('input[placeholder*="邮"]');
        if (!el) return 'no_email_field';
        el.focus();
        el.value = {json.dumps(EMAIL)};
        el.dispatchEvent(new Event('input',  {{bubbles:true}}));
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        return 'ok';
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

    snap(sb, "01b_before_submit")

    # 点击登录按钮
    clicked = sb.execute_script("""
        var btns = document.querySelectorAll('button, input[type="submit"]');
        for (var i = 0; i < btns.length; i++) {
            var t = (btns[i].innerText || btns[i].value || '').trim();
            if (t === '登录' || t.toLowerCase() === 'login' || btns[i].type === 'submit') {
                btns[i].click();
                return 'clicked:' + t;
            }
        }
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
    if "clientarea" in cur or any(kw in page for kw in ["仪表盘", "产品服务", "购买服务"]):
        log("✅ 登录成功")
        snap(sb, "02_after_login")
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
    snap(sb, "03_clientarea")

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

    snap(sb, "03c_after_checkin")

    # 刷新后读积分
    time.sleep(1)
    sb.refresh()
    time.sleep(2)
    page = sb.execute_script("return document.body.innerText || '';")

    bal = (re.search(r'您的账户余额为[：:\s]*([\d.]+)\s*积分', page)
        or re.search(r'账户余额[：:\s]*([\d.]+)\s*积分', page)
        or re.search(r'余额为[：:\s]*([\d.]+)\s*积分', page))
    balance = bal.group(1) if bal else None
    log(f"当前积分: {balance}")
    return balance

# ── 读取服务到期日 ────────────────────────────────────────
def get_service_expiry(sb) -> tuple[str | None, int | None]:
    log("前往服务页面读取到期日...")
    goto(sb, SERVICES_URL, reconnect_time=2)
    snap(sb, "04_services_page")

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

            snap(sb, "99_final")

        except Exception as e:
            err(f"异常: {e}")
            traceback.print_exc()
            snap(sb, "99_error")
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
