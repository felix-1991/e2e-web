# 快速开始

要求 **Python >= 3.11** 与 **Playwright >= 1.51**（发行包名 `e2e-web`，导入名 `e2e_web`）。

## 安装

先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，再直接安装已发布的 `e2e-web` 包：

::: code-group

```bash [uv 项目（推荐）]
uv add e2e-web
uv run playwright install chromium
```

```bash [macOS / Linux (uv venv)]
uv venv --python '>=3.11'
source .venv/bin/activate
uv pip install e2e-web
python -m playwright install chromium
```

```powershell [Windows PowerShell (uv venv)]
uv venv --python '>=3.11'
.\.venv\Scripts\Activate.ps1
uv pip install e2e-web
python -m playwright install chromium
```

:::

::: tip 可选依赖
需要附带 `pytest` 时安装 `e2e-web[test]`（如 `uv add 'e2e-web[test]'` 或 `uv pip install 'e2e-web[test]'`）；需要加密导出登录态（`SessionState.export()`）时安装 `e2e-web[state]`；Linux 缺图形库运行 `uv run playwright install --with-deps chromium`（或激活 `.venv` 后运行 `python -m playwright install --with-deps chromium`）。
:::

验证浏览器环境：

```bash
uv run python -c "from e2e_web import Web; print(Web().doctor())"
```

如果使用 `uv venv` 并已激活 `.venv`，也可直接执行 `python -c "from e2e_web import Web; print(Web().doctor())"`。看到 `status='pass'` 即可继续。

## 运行第一个 AI 语义用例

在运行目录创建 `.env`（SDK 自动读取，进程环境变量优先）：

::: code-group

```dotenv [DeepSeek]
DEEPSEEK_API_KEY=your-deepseek-api-key
DEEPSEEK_MODEL=deepseek-flash
# DEEPSEEK_BASE_URL=https://api.deepseek.com
```

```dotenv [OpenAI / 兼容网关]
E2E_MODEL_ENDPOINT=https://api.openai.com/v1/chat/completions
E2E_MODEL=your-model-id
E2E_MODEL_API_KEY=your-api-key
```

:::

保存为 `quickstart_ai.py` 并运行 `uv run python quickstart_ai.py`（已激活 `.venv` 时可直接 `python quickstart_ai.py`，本地 HTML，不依赖外网）：

```python
from e2e_web import DeepSeekExecutor, Web

HTML = """
<label>姓名 <input id="name"></label>
<button onclick="document.querySelector('#msg').textContent = '欢迎，' + document.querySelector('#name').value">保存</button>
<p id="msg"></p>
"""

# OpenAI 兼容网关将 DeepSeekExecutor() 换成 ChatCompletionsExecutor()
with Web() as web, web.session(
    name="hello-ai",
    app_identity="quickstart-demo",
    executor=DeepSeekExecutor(),
) as session:
    session.page.set_content(HTML)
    session.agent.act("在姓名框输入 Ada 并点击保存")
    session.agent.assert_("页面显示「欢迎，Ada」")
    greeting = session.agent.extract("提取页面上的欢迎语")  # 默认返回 str

print(greeting)
```

传入 `Web(headless=False)` 或在 `.env` 设置 `E2E_HEADLESS=false` 可弹出浏览器窗口观察执行过程。

## 沿用传统确定性模式（无需模型）

没有配置 API Key，或场景高度固定时，可直接用确定性定位与断言编写，零模型依赖：

<!--@include: ../../README.md#quickstart-example-->

## 核心对象

| 对象 | 作用 |
| --- | --- |
| `Web()` | 浏览器宿主，整个脚本或测试会话复用一个实例 |
| `web.session(...)` | 隔离上下文（独立 Cookie / Storage / 缓存 / 证据），建议每个用例一个 |
| `session.agent` | **AI 语义模式**：自然语言操作、等待、断言与提取 |
| `session.screen` / `session.expect` | **确定性工程模式**：语义定位、自动重试断言、截图基线 |
| `session.page` | 原生同步 Playwright `Page`，可随时沿用既有代码 |

::: warning 超时单位
`e2e-web` 的 `timeout` 统一为**秒（`float`）**；直接调用原生 `session.page.*` 时仍为 Playwright 的**毫秒**。
:::
