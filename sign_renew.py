#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
使用 SeleniumBase + CDP 模式绕过 Cloudflare Turnstile

功能：
  1. 正确处理 GitHub Actions 环境：
     - 使用 headless=True 和 setup-chrome 自动获取 Chrome 路径
  2. 精准处理 Cloudflare Challenge：直接通过 CDP 操作 Shadow DOM
  3. 邮箱 + 密码登录
  4. 自动向下滚动找到"每日签到"按钮
  5. 到期前 N 天自动续费
  6. WxPusher / Telegram 推送结果

环境变量：
  EMAIL                - 登录邮箱
  PASSWORD             - 登录密码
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

# ── Cloudflare Managed Challenge 处理（CDP 模式核心） ─────
def handle_cloudflare(sb, timeout: int = 90):
    """使用 CDP 模式直接操作 Cloudflare Challenge iframe"""
    passed_keywords = [
        "邮件地址", "邮箱", "密码", "登录用户中心",
        "仪表盘", "产品服务", "财务管理", "购买服务",
        "clientarea",
    ]

    def already_passed():
        try:
            cur = sb.get_current_url()
            pg  = sb.execute_script(r"return document.body.innerText || ''")
            return any(kw in pg for kw in passed_keywords) or "clientarea" in cur
        except Exception:
            return False

    def is_cf_page():
        try:
            cur  = sb.get_current_url()
            page = sb.execute_script(r"return document.body.innerText || ''")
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

        try:
            # 等待 iframe 出现
            cf_iframe = sb.find_element("iframe[title*='challenge']", timeout=10)
            
            # 切换到 iframe 并点击 checkbox
            sb.switch_to_frame(cf_iframe)
            checkbox = sb.find_element("input[type='checkbox'][aria-label*='bot']", timeout=5)
            
            if checkbox:
                sb.click(checkbox)
                log("✅ 点击 Cloudflare 验证 checkbox")
                time.sleep(3)
                
                # 检查挑战是否通过
                if already_passed():
                    log("✅ CF 已通过（CDP 操作）")
                    sb.switch_to_default_content()
                    return True
                    
                # 处理二次验证（如拼图验证）
                if sb.is_element_visible("img[alt*='challenge']"):
                    log("检测到二次验证，等待手动解决...")
                    # CDP 无法自动处理拼图，此处需人工验证
                    # 实际项目中可添加超时等待逻辑
                    while not already_passed():
                        time.sleep(10)
                    
            sb.switch_to_default_content()
            return True

        except Exception as e:
            warn(f"CDP 处理 CF 失败: {e}")
            # 重试：重新导航
            current_url = sb.get_current_url()
            sb.open(current_url)
            time.sleep(3)

    warn("Cloudflare 处理超时，继续尝试...")
    return True  # 即使失败也继续后续流程

# ── 导航到指定 URL 并处理 CF ─────────────────────────────
def goto(sb, url: str):
    log(f"导航: {url}")
    sb.open(url)
    sb.activate_cdp_mode()  # 🔑 启用 CDP 模式
    handle_cloudflare(sb)

# ── 关闭弹窗 ─────────────────────────────────────────────
def dismiss_popups(sb):
    for _ in range(5):
        result = sb.execute_script(r"""
            var btns = document.querySelectorAll('button, [role="button"], a');
            for (var i = 0; i < btns.length; i++) {
                var t = (btns[i].innerText || '').trim();
                var tl = t.toLowerCase();
                if (tl === 'close' || tl === '×' || tl === 'x' || tl === '关闭') {
                    if (btns[i].offsetParent !== null) {
                        btns[i].click();
                        return 'closed:' + t;
                    }
                }
                if (t === '继续') {
                    if (btns[i].offsetParent !== null) {
                        btns[i].click();
                        return 'dismissed_tg_popup:继续';
                    }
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
    goto(sb, LOGIN_URL)
    snap(sb, "01_login_page")

    cur = sb.get_current_url()
    page = sb.execute_script(r"return document.body.innerText || ''")

    already_logged = (
        "clientarea" in cur and "rp=/login" not in cur
    ) or any(kw in page for kw in ["仪表盘", "Hello,", "您好,", "My Account"])
    if already_logged:
        log("✅ 已是登录状态，跳过登录")
        return True

    log("填写登录表单...")

    filled_email = sb.execute_script(rf"""
        var el = document.querySelector('input[name="username"]')
               || document.querySelector('#inputEmail')
               || document.querySelector('input[type="email"]')
               || document.querySelector('input[placeholder*="邮"]');
        if (!el) return 'no_email_field';
        el.focus();
        el.value = {json.dumps(EMAIL)};
        el.dispatchEvent(new Event('input', {{bubbles:true}}));
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        return 'ok:' + (el.name || el.id);
    """)
    log(f"邮箱填写: {filled_email}")
    time.sleep(0.4)

    filled_pass = sb.execute_script(rf"""
        var el = document.querySelector('input[name="password"]')
               || document.querySelector('input[type="password"]');
        if (!el) return 'no_pass_field';
        el.focus();
        el.value = {json.dumps(PASSWORD)};
        el.dispatchEvent(new Event('input', {{bubbles:true}}));
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        return 'ok';
    """)
    log(f"密码填写: {filled_pass}")
    time.sleep(0.4)

    # 临时遮罩邮箱
    sb.execute_script(r"""
        var el = document.querySelector('input[name="username"]') || document.querySelector('#inputEmail');
        if (el) { el.setAttribute('data-real', el.value); el.value = '●●●●●●●●●●●●'; el.type = 'text'; }
    """)
    snap(sb, "01b_before_submit")
    sb.execute_script(r"""
        var el = document.querySelector('input[name="username"]') || document.querySelector('#inputEmail');
        if (el && el.getAttribute('data-real')) { el.value = el.getAttribute('data-real'); el.removeAttribute('data-real'); }
    """)

    clicked = sb.execute_script(r"""
        var btn = document.querySelector('#login')
                  || document.querySelector('button[type="submit"]')
                  || document.querySelector('input[type="submit"]');
        if (btn) { btn.click(); return 'clicked:' + (btn.id || btn.type); }
        return 'not_found';
    """)
    log(f"登录按钮点击: {clicked}")

    # 等待跳转 clientarea
    deadline = time.time() + 20
    while time.time() < deadline:
        if "clientarea" in sb.get_current_url():
            break
        time.sleep(1)

    cur = sb.get_current_url()
    page = sb.execute_script(r"return document.body.innerText || ''")
    if ("clientarea" in cur and "rp=/login" not in cur) or any(kw in page for kw in ["仪表盘", "Hello,", "您好,", "My Account"]):
        log("✅ 登录成功")
        snap(sb, "02_after_login")
        return True

    warn(f"登录失败，当前: {cur}")
    snap(sb, "02_login_failed")
    return False

# ── 每日签到 ─────────────────────────────────────────────
def do_checkin(sb) -> str | None:
    goto(sb, CLIENTAREA)
    dismiss_popups(sb)
    snap(sb, "03_clientarea")

    log("向下滚动寻找签到按钮...")
    for scroll_y in [300, 600, 900, 1200, 1500]:
        sb.execute_script(f"window.scrollTo(0, {scroll_y});")
        time.sleep(0.7)

        if sb.is_element_visible("button:contains('每日签到'), button:contains('+1积分'), button:contains('签到')"):
            sb.click("button:contains('每日签到'), button:contains('+1积分'), button:contains('签到')")
            log("✅ 点击签到按钮")
            time.sleep(2)
            break

    snap(sb, "03c_after_checkin")

    # 读取积分
    balance = sb.execute_script(r"""
        var els = document.querySelectorAll('*');
        for (var i = 0; i < els.length; i++) {
            var t = els[i].innerText.trim();
            var m = t.match(/([\d.]+)\s*积分/);
            if (m) return m[1];
        }
        return null;
    """)
    log(f"当前积分: {balance}")
    return balance

# ── 读取服务到期日 ────────────────────────────────────────
def get_service_expiry(sb) -> tuple[str | None, int | None]:
    goto(sb, SERVICES_URL)
    snap(sb, "04_services_page")

    expiry_str = sb.execute_script(r"""
        // 查找包含"付款"或"到期"标题的表格列
        var headers = document.querySelectorAll('th');
        var colIdx = -1;
        for (var i = 0; i < headers.length; i++) {
            if (headers[i].innerText.includes('付款') || headers[i].innerText.includes('到期')) {
                colIdx = i; break;
            }
        }
        if (colIdx < 0) return null;
        
        // 查找日期单元格
        var cells = document.querySelectorAll('tbody tr td');
        for (var i = 0; i < cells.length; i++) {
            if (i % headers.length === colIdx) {
                var t = cells[i].innerText.trim();
                var m = t.match(/(\d{4})[\/\-](\d{2})[\/\-](\d{2})/);
                if (m) return m[1] + '-' + m[2] + '-' + m[3];
            }
        }
        return null;
    """)

    if not expiry_str:
        page = sb.execute_script(r"return document.body.innerText || ''")
        m = re.search(r'(\d{4})[/\-](\d{2})[/\-](\d{2})', page)
        expiry_str = m.group(0) if m else None

    if not expiry_str:
        log("⚠️ 未找到服务到期日")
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
    goto(sb, RENEWALS_URL)
    snap(sb, "05_renewals_page")

    if not sb.is_element_visible("button:contains('添加到购物车'), button:contains('加入购物车')"):
        warn("未找到'添加到购物车'按钮")
        snap(sb, "05b_no_add_cart")
        return False
    sb.click("button:contains('添加到购物车'), button:contains('加入购物车')")
    log("✅ 点击添加购物车")
    time.sleep(2)
    snap(sb, "05b_after_add_cart")

    if not sb.is_element_visible("button:contains('结账'), button:contains('checkout')"):
        goto(sb, f"{BASE_URL}/cart.php?a=checkout")
    else:
        sb.click("button:contains('结账'), button:contains('checkout')")
        log("✅ 点击结账")
    time.sleep(2)
    snap(sb, "05c_checkout_page")

    if sb.is_element_visible("button:contains('完成订单'), button:contains('提交订单')"):
        sb.click("button:contains('完成订单'), button:contains('提交订单')")
        log("✅ 点击确认订单")
        time.sleep(3)
        snap(sb, "05d_after_confirm")
    else:
        log("⚠️ 未找到确认订单按钮，跳过")

    # 验证续费成功
    page = sb.execute_script(r"return document.body.innerText || ''")
    if "成功" in page or "success" in page.lower() or "invoice" in sb.get_current_url():
        log("✅ 续费成功")
        return True
    warn(f"续费结果不确定，当前: {sb.get_current_url()}")
    return False

# ── 录屏（截图序列 → ffmpeg MP4）────────────────────────
class ScreenRecorder:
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
        self._thread = threading.Thread(target=self._loop, daemon=True)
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
        if self._thread: self._thread.join(timeout=5)
        if not self._frames: return None
        return self._compile(name)

    def _compile(self, name: str) -> str | None:
        if not shutil.which("ffmpeg"):
            warn("ffmpeg 未安装，录屏帧保留在 screenshots/rec/")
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

    # 💡 关键修复：使用 headless=True 并正确设置 Chrome 路径
    driver = Driver(
        uc=True,
        headless=True,  # ✅ CI环境必须使用 headless=True
        chromium_arg=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--window-size=1280,800",
            f"--proxy-server={PROXY}",
            f"--binary={os.environ.get('GOOGLE_CHROME_BIN', '/usr/bin/google-chrome')}",
        ],
        # 防止SeleniumBase自动下载驱动（避免版本不匹配）
        driver_version="120",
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
                if do_renew(sb):
                    time.sleep(2)
                    _, new_remain = get_service_expiry(sb)
                    if new_remain is not None:
                        results["remain"] = new_remain
            elif remain is not None:
                log(f"✅ 剩余 {remain} 天，无需续费")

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
