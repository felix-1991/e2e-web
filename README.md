# e2e-web

`e2e-web` 是基于 Python Playwright 的**同步网页自动化与 AI Agent SDK**。它把**大模型自然语言驱动**与**确定性 Playwright 定位断言**融合在同一个会话中：既能用自然语言描述复杂交互、验证语义预期和提取结构化数据，也能通过语义锚点缓存自动回放降低 CI 成本与波动，并无缝接入 Python 脚本、`pytest` 和 `unittest`。

[快速开始](docs/guide/quickstart.md) · [AI 语义模式](docs/guide/agent.md) · [定位与页面控制](docs/guide/locators.md) · [断言与等待](docs/guide/assertions.md) · [结构化提取](docs/guide/extraction.md) · [缓存、证据与隐私](docs/guide/caching.md) · [接入测试项目](docs/guide/testing.md) · [常见问题](docs/guide/troubleshooting.md) · [SDK 使用参考](docs/usage.md)

## 核心能力

| 能力维度 | 说明 |
| --- | --- |
| **自然语言 AI Agent** | 提供 `act()`、`act_once()`、`wait_for()`、`assert_()`（含 `explore=True` 自动滚动探索断言）和 `extract()`（支持任意 Python 类型、`@dataclass`、`TypedDict`、Pydantic v2 及 JSON Schema 结构化提取）。 |
| **语义树优先 + 按需视觉** | 默认向模型发送结构化页面语义树与多轮增量差异（`changes`），纯文本模型即可低成本驱动页面；复杂图形/图标场景可开启 `vision=True` 或 `vision="on_demand"` 与坐标交互。 |
| **多模型与原生工具调用** | 内置 `DeepSeekExecutor`、`ChatCompletionsExecutor`（兼容 OpenAI 及各类网关，支持 `native_tools=True`、Prompt Caching 与费用估算），也可用 `FunctionExecutor` 接入自定义 Python 模型 SDK，支持 `judge=` 独立判断模型。 |
| **录制缓存与自愈回放** | 经断言确认的 `act` 自动保存为语义锚点缓存；CI 启用只读或 `strict=True` 高速回放，页面微调时普通模式自动交接模型续跑并刷新录制。 |
| **确定性定位与断言** | 通过 `session.screen` 使用秒级统一超时定位控件（覆盖 iframe 与闭合 Shadow DOM），支持 `expect`、`expect_soft`、`expect_poll`、视觉截图基线、网络路由拦截与登录态复用。 |
| **隐私隔离与可观测证据** | `Secret` 仅在填表边界解析并全链路脱敏（截图自动遮罩密码/验证码框），`Unique` 支撑动态参数复用缓存；自动输出 `steps.json`、`ai-trace.json` 与失败录屏。 |

## 快速开始

需要 Python 3.11 或更新版本和 Playwright 1.51 或更新版本。安装 SDK 时会自动安装兼容的 Playwright。发行包名称为 `e2e-web`，Python 导入名称为 `e2e_web`。

### 安装

<!-- #region install -->
先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，再直接安装已发布的 `e2e-web` 包：

```bash
# 在 uv 项目中添加依赖
uv add e2e-web
uv run playwright install chromium
```

或在独立虚拟环境中安装：

```bash
uv venv --python '>=3.11'
source .venv/bin/activate
uv pip install e2e-web
python -m playwright install chromium
```
<!-- #endregion install -->

Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1` 激活虚拟环境。按需附带可选依赖可安装 `e2e-web[test]`（含 `pytest`）或 `e2e-web[state]`（支持 `SessionState.export()` 加密导出）。安装完成后可运行 `uv run python -c "from e2e_web import Web; print(Web().doctor())"`（或激活 `.venv` 后运行 `python -c "from e2e_web import Web; print(Web().doctor())"`）验证浏览器就绪。

### 运行第一个浏览器操作

把以下代码保存为 `quickstart.py`。示例在本地表单里填写姓名并验证输入值，无需模型、API Key 或外部网站。

<!-- #region quickstart-example -->
```python
from e2e_web import Web

with Web() as web, web.session(name="quickstart", app_identity="local-demo") as session:
    session.page.set_content('<label>Name <input type="text"></label>')
    name = session.screen.get_by_label("Name")
    name.fill("Ada")
    session.expect(name).to_have_value("Ada")

print("浏览器操作通过")
```
<!-- #endregion quickstart-example -->

运行 `uv run python quickstart.py`（已激活 `.venv` 时可直接 `python quickstart.py`），终端会输出「浏览器操作通过」。把 `Web()` 改为 `Web(headless=False)` 可观察浏览器中的实时操作；更多用法见 [快速开始](docs/guide/quickstart.md)、[定位与页面控制](docs/guide/locators.md) 和 [断言与等待](docs/guide/assertions.md)。

## 用自然语言操作页面

给会话传入模型执行器后，即可在同一个 `session` 中组合自然语言执行、异步等待、语义断言、结构化提取，并自动沉淀可复用的语义缓存与排错证据。

在脚本运行目录创建 `.env`，填入服务商提供的完整 `/chat/completions` 地址、模型 ID 和 API Key，并将 `APP_URL` 改为自己的站内搜索页（若使用 DeepSeek，可直接改用内置的 `DeepSeekExecutor()`）：

<!-- #region agent-environment -->
```dotenv
APP_URL=https://your-app.example/search
E2E_MODEL_ENDPOINT=https://api.openai.com/v1/chat/completions
E2E_MODEL=your-model-id
E2E_MODEL_API_KEY=your-api-key
```
<!-- #endregion agent-environment -->

将以下代码保存为 `search.py`，在同一目录执行 `uv run python search.py`（已激活 `.venv` 时可直接 `python search.py`）。示例会驱动页面完成搜索、等待列表渲染、执行语义断言（同时确认录制写入 `.e2e/cache`），最后按 JSON Schema 提取结果并将步骤轨迹写入 `.e2e/evidence/search/steps.json`：

<!-- #region agent-search-example -->
```python
import os
from typing import Annotated

from pydantic import Field
from typing_extensions import TypedDict
from e2e_web import CacheConfig, ChatCompletionsExecutor, Web


class SearchResult(TypedDict):
    title: str
    url: str


model = ChatCompletionsExecutor()
search_params = {"query": "分布式系统"}
TopResults = Annotated[list[SearchResult], Field(max_length=3)]

with Web() as web, web.session(
    name="search",
    app_identity="my-app",
    executor=model,
    cache=CacheConfig(directory=".e2e/cache"),
    artifacts_dir=".e2e/evidence/search",
) as session:
    session.page.goto(os.environ["APP_URL"])
    session.agent.act("在站内搜索框输入 {query} 并提交搜索，直到打开搜索结果页。", search_params)
    session.agent.wait_for("结果列表加载完成", timeout=15, interval=1)
    session.agent.assert_("搜索结果列表至少显示一条与 {query} 相关的结果。", search_params)
    result = session.agent.extract("提取前三条结果", TopResults)

print(result)
```
<!-- #endregion agent-search-example -->

### AI Agent 核心原语与安全实践

| 场景 | 方法 | 说明 |
| --- | --- | --- |
| 多步自然语言操作 | `session.agent.act()` | 根据语义树（及可选截图）循环决策执行，经后续断言确认后自动录制缓存 |
| 单步操作立即返回 | `session.agent.act_once()` | 执行一个动作后返回，适合紧接 `session.expect()` 做精确验证 |
| 异步状态等待 | `session.agent.wait_for()` | 静止页面仅本地观察，发生变化时才调用模型，节省 Token |
| 自然语言语义断言 | `session.agent.assert_()` | 判断页面是否符合预期；传 `explore=True` 可自动滚动长页面取证 |
| 结构化数据提取 | `session.agent.extract()` | 默认返回 `str`，支持原生类型、`@dataclass`、`TypedDict`、Pydantic v2 与 JSON Schema |

- **快速用 DeepSeek 体验**：复制模板 `cp -n examples/deepseek.env.example .env`，填入 `DEEPSEEK_API_KEY` 与 `DEEPSEEK_MODEL`，运行 `python examples/deepseek_example.py` 即可跑通内置表单。[DeepSeek 配置模板](examples/deepseek.env.example)
- **按需视觉与坐标操作**：支持图像的模型可配置 `E2E_VISION=true` 或单次传入 `vision="on_demand"`（语义不足时模型按需申请截图并使用坐标动作）。
- **敏感值与动态参数**：密码与令牌使用 `Secret("password", value, purpose="password")` 传入（模型不可见明文），每次运行不同的随机业务数据使用 `Unique(value)` 包装以复用同一录制。

更多模型接入、提示词经验、结构化提取、断言与缓存策略，请查看 [AI 语义模式](docs/guide/agent.md)、[断言与等待](docs/guide/assertions.md)、[结构化提取](docs/guide/extraction.md) 与 [缓存、证据与隐私](docs/guide/caching.md)。

## 接入现有 Playwright 页面

`Web.attach()` 可以借用已有的同步 Playwright Page，在不改动现有测试基础设施的前提下叠加定位、断言与 AI Agent 能力。以下测试中的 `page` 由 `pytest-playwright` 提供，原有 Page、Context 和 Browser 仍由调用方管理。

<!-- #region attach-example -->
```python
from e2e_web import Web


def test_profile_form(page):
    with Web.attach(page, name="profile", app_identity="profile-app") as session:
        session.page.set_content('<label>Email <input type="email"></label>')
        email = session.page.get_by_label("Email")
        email.fill("demo@example.test")
        session.expect(email).to_have_value("demo@example.test")
```
<!-- #endregion attach-example -->

更多 pytest fixture、登录态复用与 unittest 集成示例见 [接入测试项目](docs/guide/testing.md)，仓库可运行示例见 [完整示例指南](examples/README.md)。

## 文档站点预览与部署

安装 Node.js 22 或更新版本，在仓库根目录运行以下命令，打开终端打印的本地地址即可预览完整文档站：

```bash
npm ci
npm run docs:dev
```

使用 `npm run docs:build` 生成静态站点到 `docs/.vitepress/dist/`，使用 `npm run docs:preview` 本地预览构建产物。仓库根目录已内置 [vercel.json](vercel.json)，在 Vercel 导入仓库后保持根目录为 `.` 即可直接部署。

## 参考资料

- 浏览器和模型配置、定位器与断言、视觉、缓存、录屏、CDP 和错误码：[SDK 使用参考](docs/usage.md)
- 上游能力对照及 executor 请求和响应协议：[Web 能力对照](ALIGNMENT.md)
- SDK 参考了上游 `@e2e-dev/web` 的浏览器与 Agent 语义：[上游 e2e 项目](https://github.com/e2e-inc/e2e)

## 运行项目测试

在仓库根目录执行：

```bash
uv run --extra test pytest -q -m "not browser"
E2E_WEB_BROWSER_TESTS=1 uv run --extra test pytest -q
```

第二条命令启用 Chromium 集成测试，覆盖本页的表单与自然语言站内搜索示例（搜索示例使用本地模拟模型服务）。
