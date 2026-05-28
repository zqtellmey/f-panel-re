# FreeCloud Panel 自动签到 + 续费

自动化脚本，每天签到 `panel.freecloud.ltd` 并在服务到期前 2 天自动续费。

## 功能

- ✅ SeleniumBase UC Mode 自动绕过 Cloudflare Turnstile
- ✅ 邮箱 + 密码登录
- ✅ 自动向下滚动找到绿色"每日签到 (+1积分)"按钮并点击
- ✅ 读取 NodeJS 服务到期日，到期前 10 天自动续费
- ✅ WxPusher / Telegram 推送执行结果
- ✅ GitHub Actions 每天定时执行

## 快速开始

### 1. Fork 本仓库

### 2. 配置 Secrets

在仓库 **Settings → Secrets and variables → Actions** 中添加：

| Secret 名称             | 说明                          | 必填 |
|------------------------|-------------------------------|------|
| `FREECLOUD_EMAIL`      | panel.freecloud.ltd 登录邮箱  | ✅   |
| `FREECLOUD_PASSWORD`   | 登录密码                      | ✅   |
| `WXPUSHER_TOKEN`       | WxPusher AppToken             | 可选 |
| `WXPUSHER_UID`         | WxPusher UID（多个用逗号分隔）| 可选 |
| `TG_BOT_TOKEN`         | Telegram Bot Token            | 可选 |
| `TG_CHAT_ID`           | Telegram Chat ID              | 可选 |

### 3. 启用 Actions

进入 **Actions** 页面，启用 workflow，然后点 **Run workflow** 手动测试一次。

---

## 执行逻辑

```
登录 panel.freecloud.ltd
  │
  ├─ Cloudflare Turnstile → SeleniumBase UC Mode 自动处理
  │
  ├─ 签到
  │    向下滚动找"每日签到 (+1积分)"绿色按钮 → 点击 → 读取积分
  │
  └─ 续费检查
       读取服务列表"下次付款日期"
       剩余天数 ≤ 2 天 → 前往续费服务页 → 添加购物车 → 结账（积分支付）
```

## 调试

每次运行后可在 Actions → 对应 Run → Artifacts 下载 `screenshots-N` 查看截图。

## 定时时间

默认 UTC 01:30（北京时间 09:30），修改 `.github/workflows/freecloud-sign.yml` 中的 cron 表达式即可。


感谢原代码作者：https://github.com/ssd000012345/freecloud_panel_renew
