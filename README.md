# arxiv-mobile-reader

一个命令行 MVP：输入 arXiv 论文标题或 arXiv ID，自动获取 HTML 版本，清洗成适合手机阅读的单页 HTML，调用 OpenAI-compatible API 生成中文翻译，可部署到 Cloudflare Pages，并通过飞书自定义机器人推送阅读链接。

第一版只处理 arXiv 官方 HTML 和 ar5iv HTML，不解析 PDF。

## 安装

建议使用 Python 3.10+。当前工作区已经创建好项目内虚拟环境 `.venv`，如果你在这台机器上继续使用，可以直接激活它。

```bash
cd arxiv-mobile-reader
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`：

```bash
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=your_api_key
LLM_MODEL=gpt-4o-mini

# 备选翻译 API。主 LLM 失败时自动切到这里。
BACKUP_LLM_BASE_URL=https://api.deepseek.com
BACKUP_LLM_API_KEY=your_backup_api_key
DEEPSEEK_API_KEY=your_deepseek_api_key
BACKUP_LLM_MODEL=deepseek-v4-pro
BACKUP_LLM_REASONING_EFFORT=high
BACKUP_LLM_ENABLE_THINKING=true

FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxx

CLOUDFLARE_API_TOKEN=xxx
CLOUDFLARE_ACCOUNT_ID=xxx
CLOUDFLARE_PAGES_PROJECT=paper-reader
PUBLIC_BASE_URL=https://paper-reader.pages.dev
```

你可以把 `LLM_BASE_URL` 换成 DeepSeek、Qwen 或其他 OpenAI-compatible 服务的地址。备选接口也在同一个 `.env` 文件里配置；如果只想用你给的 DeepSeek 备选接口，可以填 `DEEPSEEK_API_KEY`，并保留：

```bash
BACKUP_LLM_BASE_URL=https://api.deepseek.com
BACKUP_LLM_MODEL=deepseek-v4-pro
BACKUP_LLM_REASONING_EFFORT=high
BACKUP_LLM_ENABLE_THINKING=true
```

## 使用

按标题搜索：

```bash
python main.py "WorldVLM: A Vision-Language Model for..."
```

按 arXiv ID：

```bash
python main.py --id 2401.12345
```

本地先跑通，不翻译、不部署、不推送：

```bash
python main.py --id 2401.12345 --no-translate --no-deploy --no-feishu
```

只生成本地 HTML，但保留翻译：

```bash
python main.py "paper title" --no-deploy --no-feishu
```

翻译模式参数保留为兼容入口：

```bash
python main.py "paper title" --mode summary
python main.py "paper title" --mode full
```

当前默认是 `full`，会保留并翻译从摘要到 Conclusion 的完整正文。参考文献、致谢、代码声明等尾部内容会被移除，不进入页面和翻译流程。

## Cloudflare Pages 部署

需要本机有 Node.js 和 `npx`。程序会执行：

```bash
npx wrangler pages deploy output --project-name paper-reader
```

需要环境变量：

```bash
CLOUDFLARE_API_TOKEN=
CLOUDFLARE_ACCOUNT_ID=
CLOUDFLARE_PAGES_PROJECT=paper-reader
PUBLIC_BASE_URL=https://paper-reader.pages.dev

# 可选：Cloudflare Pages 部署偶发网络失败时自动重试
CLOUDFLARE_DEPLOY_RETRIES=3
CLOUDFLARE_DEPLOY_RETRY_DELAY=3
CLOUDFLARE_DEPLOY_TIMEOUT=180
```

如果暂时没有 Cloudflare Token，用 `--no-deploy`，程序会输出本地 `file://` 链接和 `output/papers/{arxiv_id}.html`。

## 飞书推送

创建飞书群自定义机器人后，把 Webhook 写进 `.env`：

```bash
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
```

不想推送时使用：

```bash
python main.py --id 2401.12345 --no-feishu
```

## 飞书对话机器人

自定义机器人 Webhook 只能单向推送。如果要在飞书里私聊机器人，或在群里 `@机器人 2401.12345` 触发生成，需要创建飞书/Lark 自建应用并启用机器人能力。

在 `.env` 中填写自建应用配置：

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=your_feishu_app_secret

# 国内飞书默认使用 open.feishu.cn；Lark 国际版可改为 https://open.larksuite.com
FEISHU_OPEN_BASE_URL=https://open.feishu.cn

# 机器人收到消息后是否翻译、是否部署到 Cloudflare Pages
FEISHU_BOT_TRANSLATE=true
FEISHU_BOT_DEPLOY=true
FEISHU_BOT_WORKERS=1
FEISHU_BOT_UPDATE_EVERY=4
FEISHU_BOT_ACK_EMOJI=OK

# 可选：论文候选发现使用的 LLM。默认复用 BACKUP_LLM_* / DEEPSEEK_API_KEY。
DISCOVERY_LLM_BASE_URL=https://api.deepseek.com
DISCOVERY_LLM_API_KEY=your_discovery_llm_api_key
DISCOVERY_LLM_MODEL=deepseek-v4-pro
DISCOVERY_LLM_REASONING_EFFORT=low
DISCOVERY_LLM_ENABLE_THINKING=false
DISCOVERY_LLM_TIMEOUT=25
DISCOVERY_MAX_LLM_QUERIES=4
DISCOVERY_ARXIV_PER_QUERY_LIMIT=8
DISCOVERY_FAST_SCORE=120

# 可选实验：先用 DeepSeek Anthropic Web Search 找论文名，再用 arXiv 校验
DISCOVERY_WEB_SEARCH_ENABLED=false
DISCOVERY_WEB_SEARCH_BASE_URL=https://api.deepseek.com/anthropic
DISCOVERY_WEB_SEARCH_MODEL=claude-opus-4-20250514
DISCOVERY_WEB_SEARCH_TIMEOUT=25
DISCOVERY_WEB_SEARCH_MAX_USES=3
DISCOVERY_WEB_SEARCH_MAX_TOKENS=1200
DISCOVERY_WEB_SEARCH_ONLY=true
```

飞书开放平台侧需要：

```text
1. 创建自建应用，拿到 App ID 和 App Secret
2. 添加应用能力：机器人
3. 权限管理：开启接收消息事件、以机器人身份发送/回复消息、发送/删除消息表情回复权限
4. 事件与回调：选择长连接，订阅 im.message.receive_v1
5. 版本管理与发布：创建版本，提交审核，并在管理后台审核通过
```

安装依赖后可以前台启动长连接机器人，适合调试：

```bash
source .venv/bin/activate
pip install -r requirements.txt
python -m src.feishu_bot
```

长期运行建议安装成用户级 systemd 服务。脚本会根据当前仓库路径、`.venv` Python 和当前 shell 里的 `npx` 路径生成 `~/.config/systemd/user/arxiv-feishu-bot.service`，执行 `daemon-reload`，启用自启动，并重启服务：

```bash
bash scripts/install_feishu_bot_service.sh
```

脚本默认会执行 `loginctl enable-linger 当前用户`，让 SSH 断开后用户级服务继续运行。如果系统不允许当前用户设置 linger，按脚本提示执行一次：

```bash
sudo loginctl enable-linger "$USER"
```

服务维护命令：

```bash
systemctl --user status arxiv-feishu-bot.service
journalctl --user -u arxiv-feishu-bot.service -f
systemctl --user restart arxiv-feishu-bot.service
systemctl --user stop arxiv-feishu-bot.service
```

如果虚拟环境不在默认位置，可以指定 Python：

```bash
VENV_PYTHON=/path/to/.venv/bin/python bash scripts/install_feishu_bot_service.sh
```

使用方式：

```text
私聊机器人：2401.12345
群聊机器人：@机器人 2401.12345
按标题搜索：WorldVLM
领域关键词搜索：impact 具身智能 vla
确认候选：确认 1
取消候选：取消
候选不合适，继续补充：更偏 VLA
候选不合适，换一批：换一批
直接重新搜：DexVLA 2025
只生成英文页：@机器人 --no-translate 2401.12345
```

如果输入的是 arXiv ID，机器人会直接生成阅读页。如果输入的是论文标题、研究领域或关键词，机器人会先列出最多 5 个候选结果，用户回复 `确认 1`、`确认 2` 这类提示词后才开始生成。候选结果不合适时不需要先发 `取消`：可以直接输入新的论文标题、arXiv ID 或研究线索重新检索；也可以继续补充“更偏 VLA”“加上 2025”“换一批”这类短句，机器人会结合上一轮候选继续检索，并在“换一批”时避开上一轮候选。

候选发现默认使用 DeepSeek/OpenAI-compatible LLM 理解线索并生成 arXiv 检索式，再用 arXiv API 拉取真实候选，最后只在这些真实候选中筛选排序；LLM 失败时自动回退到本地 arXiv 关键词搜索。机器人会先回复“已收到”，随后先生成并部署英文阅读页，立即把链接回复到飞书；如果启用了翻译，后台会持续覆盖并部署同一个 HTML 链接。进度部署如果遇到 Cloudflare 短暂网络失败，会按 `CLOUDFLARE_DEPLOY_RETRIES` 自动重试；中间进度部署最终失败也不会打断翻译，后续进度或最终部署会继续尝试。机器人不会反复发送新链接，翻译完成后只再回复一次“翻译已完成”。用户刷新同一链接即可看到最新进度或最终中文版。

生成的手机阅读页右侧带一个浮动快速滚动把手。正常阅读时，把手在屏幕右侧的位置会对应当前全文阅读进度；按住把手上下拖动时，正文会同步快速滚动到对应位置。轻点把手会向下滚动一屏。把手只在页面开始滚动后显示，避免遮挡论文开头。

## 项目结构

```text
arxiv-mobile-reader/
  main.py
  requirements.txt
  README.md
  .env.example

  scripts/
    install_feishu_bot_service.sh

  systemd/
    arxiv-feishu-bot.service.example

  src/
    arxiv_search.py
    paper_job.py
    html_fetcher.py
    html_cleaner.py
    translator.py
    page_builder.py
    deploy.py
    feishu_notify.py
    feishu_app.py
    feishu_bot.py
    utils.py

  templates/
    mobile_paper.html
    style.css

  data/
    raw/

  output/
    papers/
```

## 目前边界

- 不解析 PDF。arXiv 官方 HTML 和 ar5iv 都失败时会直接报错。
- 不做微信公众号、飞书文档、用户系统、Web 后台、定时任务或批量队列。
- arXiv/ar5iv 的 HTML 结构并不完全一致，清洗逻辑优先保证手机可读，后续可以针对具体论文类别继续优化。
