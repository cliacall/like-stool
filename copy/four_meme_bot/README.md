# Four Meme 自动发币机器人

自动化监控 Twitter (X) 账号，在检测到新推文（含图片）后，按预设延时在 [Four.Meme](https://four.meme) 平台发行代币，同步发布推广推文，并通过 Telegram 全程通知。

## 功能概览

- **Twitter 监控**：多账号、增量拉取、媒体下载、去重
- **延时发币**：APScheduler 定时任务，支持取消与重启恢复
- **Four Meme 集成**：登录 → 上传图片 → 创建代币 → BSC 链上提交
- **推文同步**：发币成功后自动发推广帖
- **Telegram**：启动/告警/成功通知 + `/status`、`/tasks`、`/cancel` 等命令

## 环境要求

- Python 3.10+
- Twitter Developer 账号（API v2 + OAuth 1.0a 发帖权限）
- Telegram Bot Token
- BSC 钱包私钥（用于 Four Meme 登录与链上 `createToken`）

## 快速开始

### 1. 克隆并进入目录

```bash
cd four_meme_bot
```

### 2. 创建虚拟环境并安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env，填入 Twitter、Telegram、钱包等配置
```

### 4. 运行

```bash
python main.py
```

## 配置说明

| 变量 | 说明 |
|------|------|
| `X_API_BEARER_TOKEN` | Twitter API v2 Bearer（读推文） |
| `X_API_KEY` / `X_API_SECRET` | OAuth 1.0a（发帖、上传媒体） |
| `X_ACCESS_TOKEN` / `X_ACCESS_TOKEN_SECRET` | 发帖用户令牌 |
| `MONITOR_ACCOUNTS` | 监控账号列表，逗号分隔 |
| `MENTION_ACCOUNTS` | 推广推文中 @ 的账号 |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | Telegram 通知 |
| `FOUR_MEME_WALLET_PRIVATE_KEY` | BSC 钱包私钥（**切勿泄露**） |
| `FOUR_MEME_API_BASE_URL` | 默认 `https://four.meme/meme-api/v1` |
| `MONITOR_INTERVAL` | 轮询间隔（秒），默认 30 |
| `DEFAULT_DELAY_MINUTES` | 发币默认延时（分钟），默认 5 |

完整项见 [.env.example](.env.example)。

## 项目结构

```
four_meme_bot/
├── config/settings.py      # 配置加载
├── core/
│   ├── twitter_monitor.py  # Twitter 监控
│   ├── four_meme_api.py    # Four Meme API + 链上
│   ├── task_scheduler.py   # 延时任务
│   └── telegram_bot.py     # Telegram
├── database/               # SQLite
├── utils/                  # 日志、工具、校验
├── main.py                 # 入口
├── requirements.txt
└── .env.example
```

## Telegram 命令

在配置的 `TG_CHAT_ID` 对话中发送：

| 命令 | 说明 |
|------|------|
| `/status` | 系统运行状态 |
| `/tasks` | 待执行任务 |
| `/cancel <id>` | 取消任务 |
| `/add_account <user>` | 添加监控账号 |
| `/remove_account <user>` | 移除监控账号 |
| `/help` | 帮助 |

## 工作流程

```mermaid
flowchart LR
    A[轮询 Twitter] --> B{新推文?}
    B -->|是| C[保存推文/图片]
    C --> D[创建延时任务]
    D --> E[Telegram 通知]
    E --> F[到时执行]
    F --> G[Four Meme 发币]
    G --> H[发布推广推文]
    H --> I[Telegram 成功通知]
```

## 安全提示

- **私钥仅保存在 `.env` 本地**，不要提交到 Git
- 建议使用**小额专用钱包**进行发币操作
- Four Meme 发币涉及真实链上资产，请自行评估风险

## 常见问题

### Q: 提示 Twitter 配置无效？

需要同时配置 `X_API_BEARER_TOKEN`（读）和 OAuth 1.0a 四套凭证（写）。在 [Twitter Developer Portal](https://developer.twitter.com/) 创建 App 并开启读写权限。

### Q: 没有图片的推文会发币吗？

不会。Four Meme 要求上传代币图片；机器人仅在有下载成功的图片时才会在任务执行阶段发币，否则会失败并进入重试/失败状态。

### Q: 重启后任务会丢失吗？

不会。未完成的任务保存在 SQLite，启动时由 `TaskScheduler.recover_tasks()` 重新注册到 APScheduler。

### Q: Four Meme API 返回错误？

确认 `FOUR_MEME_API_BASE_URL` 为官方地址，钱包内有足够 BNB 支付 Gas，且 `FOUR_MEME_RAISED_AMOUNT` 与公开配置一致（默认 24）。

### Q: 如何只监控带图推文？

当前逻辑：无图推文仍会创建任务，但执行时会因缺少图片失败。可在 `main.py` 的 `_on_new_tweet` 中增加 `if not tweet.media_paths: return` 过滤。

## 许可证

MIT — 仅供学习与研究，使用链上功能需自行承担风险。
