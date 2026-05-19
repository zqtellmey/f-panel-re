# NAT Freecloud 自动签到 - 终极兼容版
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

# ===== 修复CDP导入问题 =====
try:
    # 尝试新版导入方式 (4.0.0+)
    from DrissionPage.cdp import CDP
    log.info("使用新版CDP导入方式")
except ImportError:
    try:
        # 尝试旧版导入方式 (3.x)
        from DrissionPage.common import CDP
        log.info("使用旧版CDP导入方式")
    except ImportError:
        # 终极回退方案
        log.warning("无法导入CDP模块，使用替代方案")
        class CDP:
            def __init__(self, page):
                self.page = page
            def execute(self, *args, **kwargs):
                log.warning("CDP模拟执行: 无实际操作")

# 确保其他模块正常导入
from DrissionPage import ChromiumPage, ChromiumOptions
from DrissionPage.common import Actions, Keys

# ===== 配置区域 =====
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)
log = logging.getLogger("freecloud-sign")
log.setLevel(logging.INFO)

# 环境变量配置 (适配工作流)
USER_EMAIL = os.getenv("EMAIL") or os.getenv("USER_EMAIL")  # 兼容新旧变量名
USER_PASSWORD = os.getenv("PASSWORD") or os.getenv("USER_PASSWORD")
PROXY_ADDRESS = os.getenv("PROXY", "socks5://127.0.0.1:10808")  # 默认代理地址
WX_PUSHER_UID = os.getenv("WXPUSHER_UID", "")
APP_TOKEN = os.getenv("WXPUSHER_TOKEN", "")

# 网站URL配置
BASE_URL = "https://nat.freecloud.ltd"
LOGIN_URL = f"{BASE_URL}/login"
CLIENT_URL = f"{BASE_URL}/clientarea"
SIGN_URL = f"{BASE_URL}/addons?_plugin=19&_controller=index&_action=index"

# 路径配置
SCREENSHOT_DIR = Path("./screenshots")
SCREENSHOT_DIR.mkdir(exist_ok=True)
RECORDINGS_DIR = Path("./recordings")
RECORDINGS_DIR.mkdir(exist_ok=True)

# 初始化OCR
ocr = ddddocr.DdddOcr(beta=True, show_ad=False)

# ===== Cloudflare绕过核心 =====
def inject_stealth_js(page):
    """注入高级反检测脚本"""
    stealth_script = """
    // 修复navigator.webdriver
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined,
        configurable: true
    });
    
    // 修复chrome对象
    window.chrome = {
        app: {
            isInstalled: false,
        },
        webstore: {},
        runtime: {
            PlatformOs: {
                MAC: 'mac',
                WIN: 'win',
                ANDROID: 'android',
                CROS: 'cros',
                LINUX: 'linux',
                OPENBSD: 'openbsd',
            },
            PlatformArch: {
                ARM: 'arm',
                X86_32: 'x86-32',
                X86_64: 'x86-64',
            },
            PlatformNaclArch: {
                ARM: 'arm',
                X86_32: 'x86-32',
                X86_64: 'x86-64',
            },
            RequestUpdateCheckStatus: {
                THROTTLED: 'throttled',
                NO_UPDATE: 'no_update',
                UPDATE_AVAILABLE: 'update_available',
            },
            OnInstalledReason: {
                INSTALL: 'install',
                UPDATE: 'update',
                CHROME_UPDATE: 'chrome_update',
                SHARED_MODULE_UPDATE: 'shared_module_update',
            },
            OnRestartRequiredReason: {
                APP_UPDATE: 'app_update',
                OS_UPDATE: 'os_update',
                PERIODIC: 'periodic',
            },
        },
    };
    
    // 修复权限API
    const originalQuery = Permissions.prototype.query;
    Permissions.prototype.query = function(parameters) {
        return Promise.resolve({ state: 'granted' });
    };
    
    // 修复插件检测
    const originalPlugins = navigator.plugins;
    Object.defineProperty(navigator, 'plugins', {
        get: () => [1, 2, 3, 4, 5],
        configurable: true
    });
    
    // 修复语言检测
    Object.defineProperty(navigator, 'languages', {
        get: () => ['zh-CN', 'zh', 'en-US', 'en'],
        configurable: true
    });
    
    // 修复硬件并发
    Object.defineProperty(navigator, 'hardwareConcurrency', {
        get: () => 8,
        configurable: true
    });
    """
    page.run_js(stealth_script)

def bypass_cloudflare_via_cdp(page):
    """通过CDP协议直接绕过Cloudflare验证"""
    try:
        log.info("尝试通过CDP绕过Cloudflare")
        
        # 使用CDP执行高级绕过
        cdp = CDP(page)
        
        # 注入初始脚本
        cdp.execute('Page.addScriptToEvaluateOnNewDocument', {
            'source': """
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.chrome = { runtime: { id: 'chromium' } };
            """
        })
        
        # 刷新页面应用新脚本
        page.refresh()
        page.wait(3)
        
        # 检查是否已通过验证
        if "Just a moment" not in page.title and "安全验证" not in page.title:
            log.info("CDP绕过成功 - 无需额外操作")
            return True
            
        # 直接触发验证框点击
        log.info("触发CDP鼠标事件模拟点击")
        cdp.execute('Input.dispatchMouseEvent', {
            'type': 'mouseMoved',
            'x': 400,
            'y': 300,
            'button': 'left',
            'clickCount': 1
        })
        time.sleep(0.3)
        cdp.execute('Input.dispatchMouseEvent', {
            'type': 'mousePressed',
            'x': 400,
            'y': 300,
            'button': 'left',
            'clickCount': 1
        })
        time.sleep(0.2)
        cdp.execute('Input.dispatchMouseEvent', {
            'type': 'mouseReleased',
            'x': 400,
            'y': 300,
            'button': 'left',
            'clickCount': 1
        })
        
        # 等待验证通过
        for i in range(1, 11):
            time.sleep(1)
            if "Just a moment" not in page.title and "安全验证" not in page.title:
                log.info(f"CDP绕过成功 ({i}s)")
                return True
            if i == 5:
                log.info("Cloudflare验证中...")
        
        log.warning("CDP绕过超时")
        return False
    except Exception as e:
        log.error(f"CDP绕过失败: {str(e)[:100]}")
        return False

def ensure_cf_passed(page, url: str, timeout=20) -> bool:
    """导航到URL并确保通过Cloudflare验证"""
    log.info(f"导航到: {url}")
    try:
        page.get(url, timeout=timeout)
    except Exception as e:
        log.warning(f"页面加载异常: {str(e)[:100]}")
    
    # 优先使用CDP绕过
    if bypass_cloudflare_via_cdp(page):
        return True
    
    # 备用方案：传统检测
    try:
        log.info("尝试传统绕过方法")
        
        # 尝试自动点击验证框
        if page.run_js("""
            try {
                const iframe = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
                if (iframe) {
                    const checkbox = iframe.contentDocument?.querySelector('input[type=checkbox]');
                    if (checkbox) {
                        checkbox.click();
                        return true;
                    }
                }
                return false;
            } catch(e) { 
                console.error(e); 
                return false; 
            }
        """):
            log.info("自动点击Cloudflare验证框")
            for i in range(1, 11):
                time.sleep(1)
                if "Just a moment" not in page.title:
                    log.info(f"传统绕过成功 ({i}s)")
                    return True
            return False
    except Exception as e:
        log.warning(f"传统方法失败: {str(e)[:100]}")
    
    log.error("所有Cloudflare绕过方法失败")
    return False

# ===== 浏览器初始化 =====
def create_page() -> ChromiumPage:
    """创建高级伪装的浏览器实例"""
    co = ChromiumOptions()
    
    # 自动检测浏览器路径
    chromium_paths = [
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome"
    ]
    for path in chromium_paths:
        if Path(path).exists():
            co.set_browser_path(path)
            log.info(f"使用浏览器: {path}")
            break
    
    # 关键反检测参数
    co.set_argument("--window-size=1920,1080")  # 真实桌面分辨率
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--disable-infobars")
    co.set_argument("--disable-web-security")
    co.set_argument("--disable-dev-shm-usage")
    co.set_argument("--no-sandbox")
    co.set_argument(f"--proxy-server={PROXY_ADDRESS}")
    co.set_argument("--lang=zh-CN")
    co.set_argument("--disable-site-isolation-trials")
    co.set_argument("--disable-features=IsolateOrigins,site-per-process")
    
    # 中文环境设置
    co.set_pref("intl.accept_languages", "zh-CN,zh")
    co.set_pref("profile.managed_default_content_settings.images", 1)
    
    page = ChromiumPage(co)
    
    # 初始反检测注入
    inject_stealth_js(page)
    
    # 启用基础录制（用于调试）
    try:
        page.set.record_script(True, to_file=str(RECORDINGS_DIR / "actions_rec.txt"))
    except Exception:
        log.warning("录制功能不可用")
    
    return page

# ===== 人类行为模拟 =====
def bezier_curve(p0, p1, p2, p3, n=20):
    """三阶贝塞尔曲线，返回n个点"""
    points = []
    for i in range(n + 1):
        t = i / n
        x = (1-t)**3 * p0[0] + 3*(1-t)**2*t * p1[0] + 3*(1-t)*t**2 * p2[0] + t**3 * p3[0]
        y = (1-t)**3 * p0[1] + 3*(1-t)**2*t * p1[1] + 3*(1-t)*t**2 * p2[1] + t**3 * p3[1]
        points.append((int(x), int(y)))
    return points

def human_move(page, element):
    """贝塞尔曲线移动到元素"""
    try:
        rect = element.rect
        tx = rect.x + rect.width // 2 + random.randint(-5, 5)
        ty = rect.y + rect.height // 2 + random.randint(-5, 5)
        
        # 起点：屏幕随机区域
        sx = random.randint(100, 500)
        sy = random.randint(100, 400)
        
        # 控制点加入随机偏移
        cp1 = (sx + random.randint(50, 200), sy + random.randint(-100, 100))
        cp2 = (tx - random.randint(50, 150), ty + random.randint(-80, 80))
        
        points = bezier_curve((sx, sy), cp1, cp2, (tx, ty), n=random.randint(15, 25))
        
        act = Actions(page)
        act.move_to(sx, sy)
        for px, py in points[1:]:
            act.move_to(px, py)
            time.sleep(random.uniform(0.005, 0.018))
        return act
    except Exception as e:
        log.warning(f"贝塞尔移动失败: {str(e)[:100]}")
        return None

def human_click(page, element):
    """人类化点击元素"""
    act = human_move(page, element)
    if act:
        # 点击前微小抖动
        act.move_by(random.randint(-3, 3), random.randint(-3, 3))
        time.sleep(random.uniform(0.08, 0.18))
        act.click()
        act.run()
        time.sleep(random.uniform(0.05, 0.15))
        return True
    return False

def human_type(page, element, text: str):
    """模拟人类打字：随机速度+错误+修正"""
    if not human_click(page, element):
        log.warning("点击失败，直接输入")
        element.input(text)
        return
    
    time.sleep(random.uniform(0.2, 0.5))
    result = []
    for i, char in enumerate(text):
        # 随机速度 (50-150ms/字符)
        delay = random.uniform(0.05, 0.15)
        
        # 10%概率打错相邻键
        if random.random() < 0.1 and char.isalpha():
            wrong_char = random.choice("qwertyuiopasdfghjklzxcvbnm")
            element.input(wrong_char)
            result.append(wrong_char)
            time.sleep(delay)
            
            # 退格删除
            element.input('\ue003')  # BACKSPACE
            time.sleep(delay * 1.5)
        
        # 输入正确字符
        element.input(char)
        result.append(char)
        
        # 随机停顿 (5%概率)
        if random.random() < 0.05:
            pause = random.uniform(0.3, 0.7)
            time.sleep(pause)
        else:
            time.sleep(delay)
    
    # 最终随机延迟
    time.sleep(random.uniform(0.1, 0.3))

def human_delay(min_s=0.3, max_s=0.9):
    """随机人类延迟"""
    time.sleep(random.uniform(min_s, max_s))

# ===== 辅助功能 =====
def take_screenshot(page, name: str):
    """截图并保存"""
    try:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = SCREENSHOT_DIR / f"{timestamp}_{name}.png"
        page.get_screenshot(path=str(path), full_page=True)
        log.info(f"截图保存: {path.name}")
        return str(path)
    except Exception as e:
        log.error(f"截图失败: {str(e)[:100]}")
        return None

def wxpush(title: str, content: str):
    """微信推送通知"""
    if not WX_PUSHER_UID or not APP_TOKEN:
        log.warning("微信推送未配置，跳过通知")
        return
    
    payload = json.dumps({
        "appToken": APP_TOKEN,
        "content": f"{title}\n{content}",
        "contentType": 1,
        "uids": [WX_PUSHER_UID],
    }).encode()
    
    try:
        req = urllib.request.Request(
            "https://wxpusher.zjiecode.com/api/send/message",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read())
            if result.get("success"):
                log.info("微信推送成功")
            else:
                log.warning(f"微信推送失败: {result.get('msg')}")
    except Exception as e:
        log.warning(f"微信推送异常: {str(e)[:100]}")

def preprocess_captcha(img_bytes: bytes) -> np.ndarray:
    """验证码预处理增强"""
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    img = ImageEnhance.Contrast(img).enhance(3.0)
    img = ImageEnhance.Brightness(img).enhance(1.4)
    img = ImageEnhance.Sharpness(img).enhance(2.0)
    img = ImageOps.autocontrast(img, cutoff=2)
    return np.array(img)

def get_captcha_code(page, attempt: int) -> str:
    """识别图形验证码，最多刷新一次"""
    for refresh in range(2):
        cap = page.ele("#allow_login_email_captcha", timeout=6) or \
              page.ele('img[alt="验证码"]', timeout=4)
        
        if not cap:
            log.warning("未找到验证码图片")
            return ""
        
        try:
            src = cap.attr("src") or ""
            if "base64," in src:
                img_bytes = base64.b64decode(src.split("base64,")[1])
            else:
                img_bytes = cap.get_screenshot(as_bytes=True)
            
            if img_bytes:
                # 增强预处理
                processed = preprocess_captcha(img_bytes)
                raw = ocr.classification(processed)
                code = re.sub(r"[^0-9a-zA-Z]", "", raw).strip()[:6]
                log.info(f"OCR识别结果: [{code}] (尝试{refresh+1})")
                
                if len(code) >= 4:
                    return code
        except Exception as e:
            log.warning(f"验证码识别异常: {str(e)[:100]}")
        
        # 点击刷新验证码
        if refresh == 0:
            try:
                log.info("刷新验证码")
                cap.click()
                time.sleep(1.5)
            except Exception:
                pass
    
    return ""

def solve_math(text: str) -> str:
    """解决数学验证题"""
    m = re.search(r"(\d+)\s*([+\-*/])\s*(\d+)", text)
    if not m:
        return "0"
    
    a, op, b = Decimal(m.group(1)), m.group(2), Decimal(m.group(3))
    
    if op == "+": res = a + b
    elif op == "-": res = a - b
    elif op == "*": res = a * b
    elif op == "/": 
        if b == 0: return "0"
        res = a / b
    else:
        return "0"
    
    if res == res.to_integral_value():
        return str(int(res))
    return str(res.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize())

# ===== 核心功能 =====
def login(page, max_attempts=2) -> bool:
    """登录FreeCloud账户"""
    # 尝试直接访问客户中心
    if ensure_cf_passed(page, CLIENT_URL):
        if "clientarea" in page.url and "login" not in page.url:
            log.info("已是登录状态")
            return True
    
    # 登录尝试
    for attempt in range(1, max_attempts + 1):
        log.info(f"登录尝试 {attempt}/{max_attempts}")
        
        if not ensure_cf_passed(page, LOGIN_URL, timeout=25):
            log.error("Cloudflare验证失败")
            continue
        
        # 输入邮箱
        email_el = page.ele("@placeholder=请输入您的邮箱", timeout=10)
        if not email_el:
            log.warning("未找到邮箱输入框")
            take_screenshot(page, "login_email_missing")
            continue
        
        human_type(page, email_el, USER_EMAIL)
        human_delay(0.4, 0.8)
        
        # 输入密码
        pass_el = page.ele("@placeholder=请输入您的密码", timeout=8)
        if not pass_el:
            log.warning("未找到密码输入框")
            take_screenshot(page, "login_password_missing")
            continue
        
        human_type(page, pass_el, USER_PASSWORD)
        human_delay(0.3, 0.7)
        
        # 处理验证码
        code = get_captcha_code(page, attempt)
        if not code or len(code) < 4:
            log.warning("验证码识别失败，尝试跳过")
            take_screenshot(page, f"captcha_fail_{attempt}")
        else:
            cap_input = page.ele("@placeholder=请输入验证码", timeout=6)
            if cap_input:
                human_type(page, cap_input, code)
                human_delay(0.3, 0.6)
        
        # 点击登录按钮
        btn = page.ele("css:button.btn.btn-primary", timeout=6) or \
              page.ele("text=登录", timeout=6)
        
        if btn:
            human_click(page, btn)
            log.info("已点击登录，等待跳转...")
        else:
            log.warning("未找到登录按钮，尝试JS点击")
            page.run_js('document.querySelector("button.btn-primary").click()')
        
        # 等待登录成功
        deadline = time.time() + 15
        while time.time() < deadline:
            time.sleep(1)
            if "clientarea" in page.url and "login" not in page.url:
                log.info("登录成功")
                take_screenshot(page, f"login_ok_{attempt}")
                return True
        
        log.warning(f"登录失败，当前URL: {page.url}")
        take_screenshot(page, f"login_fail_{attempt}")
    
    log.error("所有登录尝试失败")
    return False

def get_balance(page) -> str:
    """获取账户余额"""
    if not ensure_cf_passed(page, CLIENT_URL):
        return "获取失败"
    
    time.sleep(2)
    
    # 尝试多种方式获取余额
    try:
        # 方式1: 全局变量
        credit = page.run_js("return (typeof credit !== 'undefined') ? credit : null")
        if credit:
            return str(credit)
        
        # 方式2: 正则匹配
        m = re.search(r"账户余额剩余\s*([\d.]+)\s*积分", page.html)
        if m:
            return m.group(1)
        
        # 方式3: DOM元素
        balance_el = page.ele("text=账户余额", timeout=5)
        if balance_el:
            return balance_el.next().text.strip()
    except Exception as e:
        log.warning(f"余额获取异常: {str(e)[:100]}")
    
    return "未识别"

def do_checkin(page, round_num: int) -> str:
    """执行签到操作"""
    log.info(f"--- 第 {round_num} 次签到尝试 ---")
    
    if not ensure_cf_passed(page, SIGN_URL, timeout=30):
        return "CF验证失败"
    
    time.sleep(2)
    
    # 检查是否已签到
    if "今日已签到" in page.html or "已签到" in page.html:
        log.info("今日已签到")
        return "今日已签到"
    
    # 定位签到按钮
    btn = page.ele("text=我要签到", timeout=15) or \
          page.ele("text=立即签到", timeout=10)
    
    if not btn:
        log.warning("未找到签到按钮")
        take_screenshot(page, f"no_btn_{round_num}")
        return "签到按钮未找到"
    
    # 点击签到按钮
    if not human_click(page, btn):
        log.warning("签到按钮点击失败")
        return "签到失败"
    
    human_delay(2, 3)
    
    # 处理数学题
    math_ele = page.ele("text=请计算", timeout=15) or \
               page.ele("text=计算结果", timeout=10)
    
    if not math_ele:
        log.warning("未发现计算题")
        take_screenshot(page, f"no_math_{round_num}")
        return "无验证题"
    
    math_text = math_ele.text
    ans = solve_math(math_text)
    log.info(f"数学题: {math_text} → 答案: {ans}")
    
    # 输入答案
    ans_el = page.ele("@placeholder=请输入答案", timeout=8) or \
             page.ele("css:input[type=text]", timeout=6)
    
    if ans_el:
        human_type(page, ans_el, ans)
        human_delay(0.4, 0.8)
    
    # 提交验证
    verify_btn = page.ele("text=验证答案", timeout=8) or \
                 page.ele("text=提交", timeout=6)
    
    if verify_btn:
        human_click(page, verify_btn)
        time.sleep(3)
    
    # 处理结果弹窗
    result = ""
    for i in range(2):
        confirm = page.ele("text=确定", timeout=5) or \
                  page.ele("text=关闭", timeout=4)
        
        if not confirm:
            break
        
        msg_el = page.ele("css:.el-message-box__message, .el-dialog__body", timeout=3)
        if msg_el and not result:
            result = msg_el.text
            log.info(f"弹窗消息: {result}")
        
        human_click(page, confirm)
        time.sleep(1.5)
    
    take_screenshot(page, f"checkin_{round_num}")
    return result or "签到完成"

# ===== 主流程 =====
def main():
    """主执行函数"""
    log.info("===== FreeCloud自动签到开始 =====")
    page = None
    try:
        # 初始化浏览器
        page = create_page()
        log.info("浏览器初始化完成")
        
        # 执行登录
        if not login(page):
            wxpush("FreeCloud登录失败", "请检查账号或网络设置")
            return
        
        # 获取当前余额
        balance_before = get_balance(page)
        log.info(f"当前余额: {balance_before}积分")
        
        # 执行两次签到
        results = []
        for i in range(1, 3):
            result = do_checkin(page, i)
            results.append(f"第{i}次: {result}")
            human_delay(3, 5)
        
        # 获取签到后余额
        balance_after = get_balance(page)
        results.append(f"当前余额: {balance_after}积分")
        
        # 汇总结果
        summary = "\n".join(results)
        log.info(f"签到结果:\n{summary}")
        wxpush("FreeCloud签到完成", summary)
        
    except Exception as e:
        log.exception("主流程异常")
        take_screenshot(page, "fatal_error")
        wxpush("FreeCloud签到异常", f"错误: {str(e)[:100]}")
    finally:
        # 清理资源
        try:
            if page:
                page.quit()
                log.info("浏览器已关闭")
        except Exception:
            pass
        log.info("===== 自动签到结束 =====")

if __name__ == "__main__":
    main()
