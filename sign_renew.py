#!/usr/bin/env python3
"""
FreeCloud Panel (panel.freecloud.ltd) 自动签到 + 续费脚本
增强 Cloudflare 验证处理能力

功能：
  1. 增强 Cloudflare 绕过能力
  2. 人类行为模拟输入
  3. 自动化检测规避
  4. 邮箱 + 密码登录
  5. 自动向下滚动找到"每日签到"按钮
  6. 到期前 N 天自动续费
  7. WxPusher / Telegram 推送结果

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
import random
import shutil
import threading
import subprocess
import traceback
from pathlib import Path
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import TimeoutException, NoSuchElementException, WebDriverException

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
def snap(driver, name: str) -> str | None:
    try:
        path = str(SCREENSHOT_DIR / f"{name}.png")
        driver.save_screenshot(path)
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

# ── Cloudflare 处理（增强版）───────────────────────────────
def handle_cloudflare(driver):
    """增强 Cloudflare 验证处理能力"""
    # 绕过自动化检测
    driver.execute_script("""
    // 清除浏览器自动化标志
    if (navigator.webdriver !== undefined) {
        delete navigator.__proto__.webdriver;
        delete window.__proto__.webdriver;
        Object.defineProperty(navigator, 'webdriver', { get: () => false });
    }
    
    // 修改 navigator 属性
    const originalPlugins = navigator.plugins;
    Object.defineProperty(navigator, 'plugins', { 
        get: () => originalPlugins.length > 0 ? originalPlugins : [1, 2, 3], 
        configurable: true 
    });
    
    const originalLanguages = navigator.languages;
    Object.defineProperty(navigator, 'languages', { 
        get: () => originalLanguages && originalLanguages.length > 0 ? 
            originalLanguages : ['zh-CN', 'zh', 'en-US', 'en'], 
        configurable: true 
    });
    
    // 修改屏幕分辨率报告
    Object.defineProperty(screen, 'availHeight', { 
        get: () => 800,
        configurable: true 
    });
    Object.defineProperty(screen, 'availWidth', { 
        get: () => 1280,
        configurable: true 
    });
    
    // 修改用户代理字符串
    Object.defineProperty(navigator, 'userAgent', {
        get: () => 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
        configurable: true
    });
    """)
    
    # 等待 Cloudflare 验证通过
    start_time = time.time()
    max_wait = 120  # 最大等待时间（秒）
    
    while time.time() - start_time < max_wait:
        try:
            # 检查是否出现 Cloudflare 挑战
            page_source = driver.page_source.lower()
            current_url = driver.current_url.lower()
            
            is_cf_page = (
                "challenge" in current_url or
                "cloudflare" in page_source or
                "just a moment" in page_source or
                "checking your browser" in page_source or
                "verifying you are human" in page_source
            )
            
            if is_cf_page:
                log("检测到 Cloudflare 验证页面")
                
                # 尝试点击验证按钮（如果存在）
                try:
                    iframes = driver.find_elements(By.XPATH, "//iframe[contains(@title, 'challenge') or contains(@src, 'cloudflare')]")
                    if iframes:
                        log(f"找到 {len(iframes)} 个 Cloudflare iframe")
                        driver.switch_to.frame(iframes[0])
                        
                        # 查找并点击验证复选框
                        checkbox = WebDriverWait(driver, 5).until(
                            EC.element_to_be_clickable((By.XPATH, "//input[@type='checkbox']"))
                        )
                        driver.execute_script("arguments[0].click();", checkbox)
                        log("✅ 已点击 Cloudflare 验证框")
                        time.sleep(2)
                        
                        # 处理可能的验证拼图
                        try:
                            puzzle = driver.find_element(By.XPATH, "//div[contains(@class, 'challenge')]")
                            if puzzle:
                                log("检测到验证拼图，等待人工解决...")
                                for _ in range(30):  # 等待最多30秒
                                    if not is_cf_page:
                                        break
                                    time.sleep(1)
                        except:
                            pass
                        
                        driver.switch_to.default_content()
                except Exception as e:
                    log(f"验证框处理异常: {e}")
                
                # 等待验证结果
                time.sleep(5)
                
                # 检查是否通过验证
                current_url = driver.current_url.lower()
                if "login" in current_url or "clientarea" in current_url:
                    log("✅ Cloudflare 验证已通过")
                    return True
            else:
                # 已通过验证
                log("✅ Cloudflare 验证已通过")
                return True
                
            # 随机延迟避免被检测
            time.sleep(random.uniform(1.0, 3.0))
            
        except Exception as e:
            log(f"验证检测异常: {e}")
            time.sleep(2)
    
    warn(f"⚠️ Cloudflare 验证超时（{max_wait}秒）")
    return False

# ── 导航到指定 URL 并处理 CF ─────────────────────────────
def goto(driver, url: str):
    log(f"导航: {url}")
    try:
        driver.get(url)
        return handle_cloudflare(driver)
    except Exception as e:
        warn(f"导航失败: {e}")
        return False

# ── 关闭弹窗 ─────────────────────────────────────────────
def dismiss_popups(driver):
    try:
        # 尝试关闭常见弹窗
        close_selectors = [
            "button.close", "div.popup-close", 
            "a.close", "span.close-icon",
            "button:contains('关闭')", "button:contains('取消')",
            "button:contains('继续')"
        ]
        
        for selector in close_selectors:
            try:
                close_buttons = driver.find_elements(By.CSS_SELECTOR, selector)
                for btn in close_buttons:
                    if btn.is_displayed():
                        driver.execute_script("arguments[0].click();", btn)
                        log(f"关闭弹窗: {selector}")
                        time.sleep(1)
            except:
                pass
    except Exception as e:
        warn(f"关闭弹窗失败: {e}")

# ── 登录函数（增强）───────────────────────────────────────
def login(driver) -> bool:
    """增强登录函数稳定性"""
    if not goto(driver, LOGIN_URL):
        return False
    
    snap(driver, "01_login_page")
    
    try:
        # 等待页面加载完成
        WebDriverWait(driver, 20).until(
            EC.presence_of_element_located((By.TAG_NAME, "body"))
        )
        
        # 模拟人类行为：随机延迟
        time.sleep(random.uniform(1.0, 2.0))
        
        # 填写邮箱
        email_input = WebDriverWait(driver, 15).until(
            EC.element_to_be_clickable((By.NAME, "username"))
        )
        email_input.clear()
        
        # 模拟人类输入速度
        for char in EMAIL:
            email_input.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        log("✅ 邮箱填写完成")
        
        # 随机延迟
        time.sleep(random.uniform(0.5, 1.5))
        
        # 填写密码
        password_input = driver.find_element(By.NAME, "password")
        password_input.clear()
        for char in PASSWORD:
            password_input.send_keys(char)
            time.sleep(random.uniform(0.05, 0.15))
        log("✅ 密码填写完成")
        
        # 随机延迟
        time.sleep(random.uniform(0.8, 1.8))
        
        # 点击登录按钮
        login_button = WebDriverWait(driver, 15).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "button[type='submit'], input[type='submit']"))
        )
        
        # 模拟人类点击前的移动
        driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", login_button)
        time.sleep(random.uniform(0.5, 1.2))
        
        login_button.click()
        log("✅ 已点击登录按钮")
        
        # 等待登录成功
        WebDriverWait(driver, 20).until(
            lambda d: "clientarea" in d.current_url.lower()
        )
        log("✅ 登录成功")
        snap(driver, "02_after_login")
        return True
        
    except TimeoutException as e:
        warn(f"登录超时: {e}")
        snap(driver, "02_login_failed")
    except NoSuchElementException as e:
        warn(f"元素未找到: {e}")
        snap(driver, "02_login_failed")
    except WebDriverException as e:
        warn(f"浏览器异常: {e}")
        snap(driver, "02_login_failed")
    except Exception as e:
        warn(f"登录异常: {e}")
    
    return False

# ── 每日签到 ─────────────────────────────────────────────
def do_checkin(driver) -> str | None:
    if not goto(driver, CLIENTAREA):
        return None
        
    dismiss_popups(driver)
    snap(driver, "03_clientarea")
    
    try:
        # 查找签到按钮
        checkin_button = None
        buttons = driver.find_elements(By.TAG_NAME, "button")
        for btn in buttons:
            if "每日签到" in btn.text or "+1积分" in btn.text:
                checkin_button = btn
                break
                
        if not checkin_button:
            # 尝试向下滚动查找
            for scroll_y in [300, 600, 900, 1200]:
                driver.execute_script(f"window.scrollTo(0, {scroll_y})")
                time.sleep(1)
                buttons = driver.find_elements(By.TAG_NAME, "button")
                for btn in buttons:
                    if "每日签到" in btn.text or "+1积分" in btn.text:
                        checkin_button = btn
                        break
                if checkin_button:
                    break
                
        if checkin_button:
            # 模拟人类滚动和点击
            driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", checkin_button)
            time.sleep(random.uniform(0.8, 1.5))
            checkin_button.click()
            log("✅ 点击签到按钮")
            time.sleep(3)
            snap(driver, "03c_after_checkin")
            
            # 查找积分
            balance = None
            elements = driver.find_elements(By.XPATH, "//*[contains(text(), '积分')]")
            for el in elements:
                match = re.search(r'(\d+\.?\d*)\s*积分', el.text)
                if match:
                    balance = match.group(1)
                    break
                    
            log(f"当前积分: {balance}")
            return balance
        else:
            warn("未找到签到按钮")
            return None
            
    except Exception as e:
        warn(f"签到失败: {e}")
        return None

# ── 读取服务到期日 ────────────────────────────────────────
def get_service_expiry(driver) -> tuple[str | None, int | None]:
    if not goto(driver, SERVICES_URL):
        return None, None
        
    snap(driver, "04_services_page")
    
    try:
        # 查找到期日期
        date_element = None
        elements = driver.find_elements(By.XPATH, "//*[contains(text(), '到期') or contains(text(), '续费')]")
        for el in elements:
            match = re.search(r'(\d{4}[-/]\d{2}[-/]\d{2})', el.text)
            if match:
                date_str = match.group(1).replace("/", "-")
                date_element = date_str
                break
                
        if date_element:
            try:
                expiry_date = datetime.strptime(date_element, "%Y-%m-%d")
                remain_days = (expiry_date - datetime.now()).days
                log(f"服务到期日: {date_element}，剩余 {remain_days} 天")
                return date_element, remain_days
            except ValueError:
                warn(f"日期格式错误: {date_element}")
                return date_element, None
        else:
            warn("未找到到期日期")
            return None, None
            
    except Exception as e:
        warn(f"读取到期日失败: {e}")
        return None, None

# ── 续费服务 ─────────────────────────────────────────────
def do_renew(driver) -> bool:
    if not goto(driver, RENEWALS_URL):
        return False
        
    snap(driver, "05_renewals_page")
    
    try:
        # 查找续费按钮
        renew_button = None
        buttons = driver.find_elements(By.TAG_NAME, "button")
        for btn in buttons:
            if "添加到购物车" in btn.text or "续费" in btn.text:
                renew_button = btn
                break
                
        if renew_button:
            # 模拟人类滚动和点击
            driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", renew_button)
            time.sleep(random.uniform(0.8, 1.5))
            renew_button.click()
            log("✅ 点击续费按钮")
            time.sleep(3)
            snap(driver, "05b_after_renew")
            
            # 确认续费
            confirm_button = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.XPATH, "//button[contains(text(), '确认') or contains(text(), '确定')]"))
            )
            confirm_button.click()
            log("✅ 确认续费")
            time.sleep(3)
            return True
        else:
            warn("未找到续费按钮")
            return False
            
    except Exception as e:
        warn(f"续费失败: {e}")
        return False

# ── 录屏（截图序列 → ffmpeg MP4）────────────────────────
class ScreenRecorder:
    def __init__(self, driver, interval: float = 2.0):
        self.driver    = driver
        self.interval  = interval
        self._frames   = []
        self._running  = False
        self._thread   = None
        self._frame_num = 0

    def start(self):
        if not ENABLE_RECORDING:
            return
            
        self._running = True
        self._thread = threading.Thread(target=self._capture_frames, daemon=True)
        self._thread.start()
        log("🎬 录屏已启动（设 ENABLE_RECORDING=false 可关闭）")

    def _capture_frames(self):
        while self._running:
            try:
                frame_path = REC_FRAME_DIR / f"rec_{self._frame_num:04d}.png"
                self.driver.save_screenshot(str(frame_path))
                self._frames.append(frame_path)
                self._frame_num += 1
            except Exception as e:
                warn(f"录屏帧捕获失败: {e}")
            time.sleep(self.interval)

    def stop(self, name: str = "run") -> str | None:
        if not ENABLE_RECORDING or not self._frames:
            return None
            
        self._running = False
        if self._thread:
            self._thread.join(timeout=10)
            
        return self._compile_video(name)

    def _compile_video(self, name: str) -> str | None:
        if not shutil.which("ffmpeg"):
            warn("ffmpeg 未安装，无法生成视频")
            return None
            
        concat_file = RECORDING_DIR / "frames.txt"
        with open(concat_file, "w") as f:
            for frame in self._frames:
                f.write(f"file '{frame.resolve()}'\n")
                f.write(f"duration {self.interval}\n")
            if self._frames:
                f.write(f"file '{self._frames[-1].resolve()}'\n")
                
        output_path = RECORDING_DIR / f"{name}.mp4"
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_file),
            "-vf", "fps=10,scale=1280:-1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(output_path)
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                log(f"🎬 录屏已保存: {output_path}")
                return str(output_path)
            else:
                warn(f"ffmpeg 合成失败:\n{result.stderr[:500]}")
        except Exception as e:
            warn(f"视频生成异常: {e}")
            
        return None

# ── 主流程 ────────────────────────────────────────────────
def run():
    if not EMAIL or not PASSWORD:
        raise RuntimeError("缺少环境变量: EMAIL 或 PASSWORD")

    log(f"▶ 开始执行 FreeCloud Panel 签到+续费")
    log(f"  代理: {PROXY}")
    log(f"  续费阈值: ≤ {RENEW_THRESHOLD_DAYS} 天")

    # Chrome 配置
    chrome_options = Options()
    
    # 关键配置
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--headless=new")  # 使用新的 Headless 模式
    chrome_options.add_argument("--window-size=1280,800")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument("--disable-software-rasterizer")
    chrome_options.add_argument("--disable-extensions")
    chrome_options.add_argument("--disable-blink-features=AutomationControlled")
    chrome_options.add_argument(f"--proxy-server={PROXY}")
    
    # 绕过检测
    chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
    chrome_options.add_experimental_option('useAutomationExtension', False)
    
    # 使用系统安装的 Chrome
    chrome_options.binary_location = "/usr/bin/google-chrome"
    
    # 创建 WebDriver
    driver = webdriver.Chrome(options=chrome_options)
    driver.implicitly_wait(8)  # 全局隐式等待
    
    results = {
        "checkin": False,
        "balance": None,
        "expiry":  None,
        "remain":  None,
        "renewed": False,
    }

    try:
        recorder = ScreenRecorder(driver, interval=2.0)
        recorder.start()
        
        # 登录
        if not login(driver):
            send_notify("❌ FreeCloud 登录失败", "请检查账号密码或网络/代理")
            return
            
        # 签到
        balance = do_checkin(driver)
        results["balance"] = balance
        results["checkin"] = balance is not None
        
        # 读取服务到期日
        expiry_str, remain = get_service_expiry(driver)
        results["expiry"] = expiry_str
        results["remain"] = remain
        
        # 续费判断
        if remain is not None and remain <= RENEW_THRESHOLD_DAYS:
            log(f"⚠️ 剩余 {remain} 天 ≤ {RENEW_THRESHOLD_DAYS}，触发续费")
            results["renewed"] = do_renew(driver)
            
        elif remain is not None:
            log(f"✅ 剩余 {remain} 天，无需续费")
            
        snap(driver, "99_final")
        
    except Exception as e:
        err(f"异常: {e}")
        traceback.print_exc()
        snap(driver, "99_error")
        send_notify("❌ FreeCloud 脚本异常", str(e))
    finally:
        try:
            # 停止录屏
            video_path = recorder.stop("run")
            if video_path:
                log(f"录屏保存于: {video_path}")
                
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
                        datetime.strptime(results["expiry"], "%Y-%m-%d") - 
                        timedelta(days=RENEW_THRESHOLD_DAYS)
                    ).strftime("%Y-%m-%d")
                    lines.append(f"剩余 {results['remain']} 天，{renew_date} 前将自动续费")
            else:
                lines.append("⚠️ 未读取到服务到期日")

            content = "\n".join(lines)
            log(f"\n{'='*40}\n{content}\n{'='*40}")
            send_notify("📋 FreeCloud 每日任务", content)
            
        finally:
            try:
                driver.quit()
            except:
                pass

if __name__ == "__main__":
    run()
