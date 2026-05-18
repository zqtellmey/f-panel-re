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

SCREENSHOT_DIR = Path("screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)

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
def _wait_for_cf_iframe(sb, timeout: int = 10) -> bool:
    """等待 CF challenge iframe 出现在 DOM 里，最多等 timeout 秒。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if sb.is_element_present("iframe[src*='challenges.cloudflare.com']"):
                return True
            # Managed Challenge 独立页的 iframe 可能没有 src 属性，用 title 或 id 兜底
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


def handle_cloudflare(sb, timeout: int = 40):
    """
    处理两种 Cloudflare 验证：
      A) Turnstile（嵌入式 widget，通常在登录页内）
      B) Managed Challenge（独立验证页，checkbox 在 iframe 里）

    策略（参考 witchly 的成功逻辑）：
      1. 检测已通过 → 直接返回 True
      2. 检测到 CF 特征 → 先等 iframe 完全加载
      3. 尝试 uc_gui_handle_cf_turnstile()（处理 Turnstile widget）
      4. 再尝试 uc_gui_click_captcha()（点击 Managed Challenge checkbox）
      5. 两者都失败则等 3 秒继续重试，最多重试 MAX_RETRIES 次
    """
    MAX_RETRIES = 5
    retry_count = 0
    deadline    = time.time() + timeout

    # 已通过验证的标志：看到登录表单 或 已登录的用户中心内容
    passed_keywords = [
        "邮件地址", "邮箱", "密码", "登录用户中心",   # 登录页内容
        "仪表盘", "产品服务", "财务管理", "购买服务",  # 已登录内容
        "clientarea",                                   # URL 特征
    ]

    while time.time() < deadline and retry_count < MAX_RETRIES:
        try:
            cur_url = sb.get_current_url()
            page    = sb.execute_script("return document.body.innerText || '';")
        except Exception:
            time.sleep(1)
            continue

        # ── 已通过验证 ──────────────────────────────────
        if any(kw in page for kw in passed_keywords) or "clientarea" in cur_url:
            log("✅ Cloudflare 验证已通过")
            return True

        # ── 检测是否在 CF 验证页面 ───────────────────────
        is_challenge = (
            "challenge" in cur_url
            or "turnstile" in cur_url.lower()
            or "just a moment" in page.lower()
            or "verify you are human" in page.lower()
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
            # 页面还在加载，稍等
            time.sleep(1)
            continue

        retry_count += 1
        log(f"检测到 Cloudflare 验证（第 {retry_count}/{MAX_RETRIES} 次尝试）...")

        # ── 等待 iframe 完全加载（Managed Challenge 需要）──
        if not _wait_for_cf_iframe(sb, timeout=10):
            log("CF iframe 未出现，页面可能还在加载，稍等...")
            time.sleep(2)

        # ── 策略 1：uc_gui_handle_cf_turnstile（Turnstile widget）
        try:
            sb.uc_gui_handle_cf_turnstile()
            log("uc_gui_handle_cf_turnstile() 完成")
            time.sleep(2)
        except Exception as e:
            warn(f"uc_gui_handle_cf_turnstile 不可用或异常: {e}")

        # ── 重新检测：Turnstile 可能已经解决了 ─────────────
        try:
            cur_url = sb.get_current_url()
            page    = sb.execute_script("return document.body.innerText || '';")
            if any(kw in page for kw in passed_keywords) or "clientarea" in cur_url:
                log("✅ Cloudflare 验证已通过（Turnstile）")
                return True
        except Exception:
            pass

        # ── 策略 2：uc_gui_click_captcha（Managed Challenge checkbox）
        try:
            sb.uc_gui_click_captcha()
            log("uc_gui_click_captcha() 完成")
        except Exception as e:
            warn(f"uc_gui_click_captcha 异常: {e}")

        # ── 等待验证跳转（给 CF 时间完成并重定向）──────────
        wait_deadline = time.time() + 5
        while time.time() < wait_deadline:
            try:
                cur_url = sb.get_current_url()
                page    = sb.execute_script("return document.body.innerText || '';")
                if any(kw in page for kw in passed_keywords) or "clientarea" in cur_url:
                    log("✅ Cloudflare 验证已通过（Managed Challenge）")
                    return True
            except Exception:
                pass
            time.sleep(0.8)

        # 本次重试没通过，等一会儿再试
        warn(f"第 {retry_count} 次 CF 处理未通过，等待重试...")
        time.sleep(3)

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
        try:
            # ① 登录（包含 CF 处理）
            if not login(sb):
                send_notify("❌ FreeCloud 登录失败", "请检查账号密码或网络/代理")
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
            sys.exit(1)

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
