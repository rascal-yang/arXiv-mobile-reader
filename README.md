# arxiv-mobile-reader

输入 arXiv 论文标题或 arXiv ID，自动获取 arXiv HTML/ar5iv HTML，清洗成适合手机阅读的单页 HTML，调用 DeepSeek 官方 API 生成中文翻译，可部署到 Cloudflare Pages，并通过飞书机器人返回阅读链接。

当前版本只处理 arXiv 官方 HTML 和 ar5iv HTML，不解析 PDF。

## 1. 安装

建议使用 Python 3.10+。如果要部署到 Cloudflare Pages，还需要本机有 Node.js 和 `npx`。

```bash
cd arxiv-mobile-reader
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

如果这台机器上已经有项目内虚拟环境 `.venv`，可以直接：

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

安装后编辑项目根目录的 `.env`。本项目默认只使用一套 DeepSeek 官方接口配置：`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`。论文候选发现默认复用这套配置。

## 2. 飞书 / Cloudflare 配置

飞书有两种使用方式：

```text
1. 自定义机器人 Webhook：只用于单向推送 CLI 生成结果。
2. 飞书/Lark 自建应用机器人：用于私聊机器人或群里 @机器人 后触发生成。
```

如果只需要 CLI 生成后推送到群里，创建飞书群自定义机器人，把 Webhook 写进 `.env`：

```bash
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
```

如果要在飞书里直接对话，需要创建飞书/Lark 自建应用并启用机器人能力，然后在 `.env` 填写：

```bash
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=your_feishu_app_secret

# 国内飞书默认使用 open.feishu.cn；Lark 国际版可改为 https://open.larksuite.com
FEISHU_OPEN_BASE_URL=https://open.feishu.cn

FEISHU_BOT_TRANSLATE=true
FEISHU_BOT_DEPLOY=true
FEISHU_BOT_WORKERS=1
FEISHU_BOT_UPDATE_EVERY=4
FEISHU_BOT_ACK_EMOJI=OK
FEISHU_BOT_GROUP_REQUIRE_MENTION=true
```

飞书开放平台侧需要完成：

```text
1. 创建自建应用，拿到 App ID 和 App Secret。
2. 添加应用能力：机器人。
3. 权限管理：开启接收消息事件、以机器人身份发送/回复消息、发送/删除消息表情回复权限。
4. 事件与回调：选择长连接，订阅 im.message.receive_v1。
5. 版本管理与发布：创建版本，提交审核，并在管理后台审核通过。
6. 群聊使用时，把机器人添加到目标群。
```

Cloudflare Pages 部署需要这些环境变量：

```bash
CLOUDFLARE_API_TOKEN=xxx
CLOUDFLARE_ACCOUNT_ID=xxx
CLOUDFLARE_PAGES_PROJECT=paper-reader
PUBLIC_BASE_URL=https://paper-reader.pages.dev

# 可选：Cloudflare Pages 部署偶发网络失败时自动重试
CLOUDFLARE_DEPLOY_RETRIES=3
CLOUDFLARE_DEPLOY_RETRY_DELAY=3
CLOUDFLARE_DEPLOY_TIMEOUT=180
```

程序部署时会执行：

```bash
npx wrangler pages deploy output --project-name paper-reader
```

如果暂时没有 Cloudflare Token，可以在 CLI 使用 `--no-deploy`，程序会只生成本地 HTML，并输出 `file://` 链接和 `output/papers/{arxiv_id}.html`。

## 3. API Key 填写位置

所有密钥都填写在项目根目录 `.env`。先从模板复制：

```bash
cp .env.example .env
```

最小可用配置如下：

```bash
# DeepSeek official API. Translation and paper discovery reuse this by default.
LLM_BASE_URL=https://api.deepseek.com
LLM_API_KEY=your_deepseek_api_key
LLM_MODEL=deepseek-v4-flash
LLM_REASONING_EFFORT=high
LLM_ENABLE_THINKING=true

# CLI 生成后推送飞书群时使用
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxx

# 飞书自建应用机器人长连接模式使用
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=your_feishu_app_secret
FEISHU_OPEN_BASE_URL=https://open.feishu.cn

# Cloudflare Pages 部署使用
CLOUDFLARE_API_TOKEN=xxx
CLOUDFLARE_ACCOUNT_ID=xxx
CLOUDFLARE_PAGES_PROJECT=paper-reader
PUBLIC_BASE_URL=https://paper-reader.pages.dev
```

论文候选发现默认复用 `LLM_*`。只有想单独覆盖候选发现模型时，才填写下面这些项；保持空值就是复用 `LLM_*`：

```bash
DISCOVERY_LLM_BASE_URL=
DISCOVERY_LLM_API_KEY=
DISCOVERY_LLM_MODEL=
DISCOVERY_LLM_REASONING_EFFORT=low
DISCOVERY_LLM_ENABLE_THINKING=false
DISCOVERY_LLM_TIMEOUT=25
DISCOVERY_MAX_LLM_QUERIES=4
DISCOVERY_ARXIV_PER_QUERY_LIMIT=8
DISCOVERY_FAST_SCORE=120
```

可选实验功能：先用 DeepSeek Anthropic Web Search 找论文名，再用 arXiv 校验。

```bash
DISCOVERY_WEB_SEARCH_ENABLED=false
DISCOVERY_WEB_SEARCH_BASE_URL=https://api.deepseek.com/anthropic
DISCOVERY_WEB_SEARCH_MODEL=claude-opus-4-20250514
DISCOVERY_WEB_SEARCH_TIMEOUT=25
DISCOVERY_WEB_SEARCH_MAX_USES=3
DISCOVERY_WEB_SEARCH_MAX_TOKENS=1200
DISCOVERY_WEB_SEARCH_ONLY=true
```

运行时只读取 `LLM_*`，候选发现只按 `DISCOVERY_LLM_* -> LLM_*` 回退。

## 4. 启动服务

飞书长连接机器人必须有一个持续运行的进程，才能接收私聊或群聊里的消息。调试时可以前台启动；正式使用建议安装成用户级 `systemd` 服务，这样关闭终端或 SSH 断开后仍会继续运行。

前台启动，适合调试：

```bash
./.venv/bin/python -m src.feishu_bot
```

正式长期运行推荐用这一条命令安装并启动服务：

```bash
bash scripts/install_feishu_bot_service.sh
```

这条命令会生成用户级 `systemd` 服务、设置开机后自动启动、立即重启机器人，并尽量自动执行 `loginctl enable-linger 当前用户`。`linger` 开启后，即使关闭终端或 SSH 断开，用户级服务也会继续运行。

脚本会根据当前仓库路径、`.venv` Python 和当前 shell 里的 `npx` 路径生成：

```text
~/.config/systemd/user/arxiv-feishu-bot.service
```

如果系统不允许当前用户自动设置 `linger`，脚本会给出提示。先执行一次：

```bash
sudo loginctl enable-linger "$USER"
```

然后重新运行安装脚本：

```bash
bash scripts/install_feishu_bot_service.sh
```

如果虚拟环境不在默认位置，可以指定 Python：

```bash
VENV_PYTHON=/path/to/.venv/bin/python bash scripts/install_feishu_bot_service.sh
```

查看服务当前状态和后台信息：

```bash
systemctl --user status arxiv-feishu-bot.service --no-pager -l
```

这条命令会显示服务是否在线、主进程 PID、最近启动时间、重启情况、资源占用和最近几行后台日志。常见字段含义：

```text
Active: active (running)   表示正在运行
Active: failed             表示启动失败或运行中崩溃
Main PID: 12345            当前后台机器人进程 ID
```

只看机器可读的关键状态：

```bash
systemctl --user show arxiv-feishu-bot.service -p ActiveState -p SubState -p MainPID -p ExecMainStartTimestamp -p NRestarts
```

查看最近 80 行后台日志：

```bash
journalctl --user -u arxiv-feishu-bot.service -n 80 --no-pager
```

实时查看日志：

```bash
journalctl --user -u arxiv-feishu-bot.service -f
```

重启或停止服务：

```bash
systemctl --user restart arxiv-feishu-bot.service
systemctl --user stop arxiv-feishu-bot.service
```

修改代码或 `.env` 后，需要重启服务才会生效：

```bash
systemctl --user restart arxiv-feishu-bot.service
```

如果当前机器没有可用的用户级 `systemd`，也可以用 `nohup` 临时后台运行。下面是一条命令版本，关闭终端后仍会继续运行，但不会自动开机重启，也没有 `systemd` 的崩溃自动拉起能力：

```bash
mkdir -p logs; nohup ./.venv/bin/python -m src.feishu_bot >> logs/feishu-bot.log 2>&1 & echo $! > logs/feishu-bot.pid
```

检查 `nohup` 方式是否还在运行，并查看后台进程信息：

```bash
ps -fp "$(cat logs/feishu-bot.pid)" || echo "not running"
```

查看 `nohup` 后台日志：

```bash
tail -n 80 logs/feishu-bot.log
tail -f logs/feishu-bot.log
```

停止 `nohup` 后台进程：

```bash
kill "$(cat logs/feishu-bot.pid)"
```

## 5. 使用规则

CLI 按标题生成：

```bash
python main.py "WorldVLM: A Vision-Language Model for..."
```

CLI 按 arXiv ID 生成：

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

不推送飞书：

```bash
python main.py --id 2401.12345 --no-feishu
```

翻译模式参数保留为兼容入口：

```bash
python main.py "paper title" --mode summary
python main.py "paper title" --mode full
```

当前默认是 `full`，会保留并翻译从摘要到 Conclusion 的完整正文。参考文献、致谢、代码声明等尾部内容会被移除，不进入页面和翻译流程。

飞书机器人支持：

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

候选发现默认使用 DeepSeek 官方 LLM 理解线索并生成 arXiv 检索式，再用 arXiv API 拉取真实候选，最后只在这些真实候选中筛选排序；LLM 失败时自动回退到本地 arXiv 关键词搜索。

机器人会先回复“已收到”，随后先生成并部署英文阅读页，立即把链接回复到飞书；如果启用了翻译，后台会持续覆盖并部署同一个 HTML 链接。进度部署如果遇到 Cloudflare 短暂网络失败，会按 `CLOUDFLARE_DEPLOY_RETRIES` 自动重试；中间进度部署最终失败也不会打断翻译，后续进度或最终部署会继续尝试。机器人不会反复发送新链接，翻译完成后只再回复一次“翻译已完成”。用户刷新同一链接即可看到最新进度或最终中文版。

群聊排障：

```bash
journalctl --user -u arxiv-feishu-bot.service -f
```

在群里 `@机器人 help` 后，正常应看到类似日志：

```text
[feishu-bot] received message ... chat_type=group ... mentions=1 text='...'
```

如果日志里完全没有 `chat_type=group`，说明飞书没有把群消息事件投递给当前长连接服务。优先检查：机器人是否已经被添加到该群、应用版本是否已经发布/审核通过、事件订阅是否包含 `im.message.receive_v1`、权限是否包含接收消息事件和以机器人身份回复消息。如果能看到 `chat_type=group` 但被提示 `ignored group message without @ mention`，说明飞书返回的消息里没有可识别的 @ 信息；可以临时设置 `FEISHU_BOT_GROUP_REQUIRE_MENTION=false` 后重启服务验证，但长期建议仍保持 `true`，避免机器人响应群内所有消息。

生成的手机阅读页右侧带一个浮动快速滚动把手。正常阅读时，把手在屏幕右侧的位置会对应当前全文阅读进度；按住把手上下拖动时，正文会同步快速滚动到对应位置。轻点把手会向下滚动一屏。把手只在页面开始滚动后显示，避免遮挡论文开头。

## 6. 项目结构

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
    arxiv_search.py        # arXiv 搜索和候选基础匹配
    paper_discovery.py     # 论文候选发现、LLM query 生成和排序
    paper_job.py           # 单篇论文生成流程编排
    html_fetcher.py        # arXiv/ar5iv HTML 获取
    html_cleaner.py        # HTML 清洗和正文切块
    translator.py          # DeepSeek 翻译
    page_builder.py        # 手机阅读页生成
    deploy.py              # Cloudflare Pages 部署
    feishu_notify.py       # 飞书自定义机器人 Webhook 推送
    feishu_app.py          # 飞书开放平台 API 客户端
    feishu_bot.py          # 飞书长连接机器人
    utils.py

  templates/
    mobile_paper.html
    style.css

  data/
    raw/

  output/
    papers/
```

## 7. 未做的事

- 不解析 PDF。arXiv 官方 HTML 和 ar5iv 都失败时会直接报错。
- 不做用户系统、Web 后台、管理后台、定时任务或批量队列。
- 不做微信公众号、飞书文档同步、Notion 同步或数据库归档。
- 不做多账号、多租户或权限隔离。
- 不保证所有论文 HTML 都能完美清洗。arXiv/ar5iv 的 HTML 结构并不完全一致，当前优先保证手机可读。
- 不做参考文献、致谢、代码声明等尾部内容的翻译和展示。
- 不做论文真实性外部验证。候选发现会用 arXiv API 校验候选，但不会判断论文结论是否可靠。
