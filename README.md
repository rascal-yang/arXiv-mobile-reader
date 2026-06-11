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

## 项目结构

```text
arxiv-mobile-reader/
  main.py
  requirements.txt
  README.md
  .env.example

  src/
    arxiv_search.py
    html_fetcher.py
    html_cleaner.py
    translator.py
    page_builder.py
    deploy.py
    feishu_notify.py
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
