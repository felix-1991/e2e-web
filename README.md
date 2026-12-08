# e2e-web

e2e-web 是基于 Python Playwright 的同步网页自动化 SDK。你可以用定位器操作页面、断言结果，也可以接入模型，用自然语言执行任务和提取数据。适用于 Python 脚本、pytest 和 unittest。

[快速开始](docs/guide/quickstart.md) · [模型配置](docs/guide/agent.md) · [接入测试项目](docs/guide/testing.md) · [常见问题](docs/guide/troubleshooting.md) · [SDK 使用参考](docs/usage.md)

## 快速开始

需要 Python 3.11 或更新版本和 Playwright 1.51 或更新版本。安装 SDK 时会自动安装兼容的 Playwright。发行包名称为 `e2e-web`，Python 导入名称为 `e2e_web`。

### 从源码安装

<!-- #region install-from-source -->
先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，再运行以下命令。

```bash
git clone https://github.com/felix-1991/e2e-web.git
cd e2e-web
uv venv --python '>=3.11'
source .venv/bin/activate
uv pip install -e '.[test]'
python -m playwright install chromium
```
<!-- #endregion install-from-source -->

Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1` 激活虚拟环境。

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

运行 `python quickstart.py`，终端会输出「浏览器操作通过」。把 `Web()` 改为 `Web(headless=False)` 可以看到浏览器里的操作。

接入自己的站点时，把 `set_content()` 换成 `session.page.goto("https://your-app.example")`，再按页面上的标签、角色或测试 ID 定位控件。[完整上手指南](docs/guide/quickstart.md)

## 用自然语言操作页面

可以先用 DeepSeek 运行内置表单。参考模板填写 `.env` 中的 `DEEPSEEK_API_KEY` 和 `DEEPSEEK_MODEL`，在仓库根目录执行 `python examples/deepseek_example.py`。[配置模板](examples/deepseek.env.example)

<details>
<summary>查看兼容 Chat Completions 的站内搜索示例</summary>

在运行脚本的目录创建 `.env`，填入完整 Chat Completions 地址、模型 ID 和 API Key，并将 `APP_URL` 改为自己的站内搜索页。

<!-- #region agent-environment -->
```dotenv
APP_URL=https://your-app.example/search
E2E_MODEL_ENDPOINT=https://api.openai.com/v1/chat/completions
E2E_MODEL=your-model-id
E2E_MODEL_API_KEY=your-api-key
```
<!-- #endregion agent-environment -->

将以下代码保存为 `search.py`，在同一目录执行 `python search.py`。搜索结果会打印到终端，操作记录写入 `.e2e/evidence/search/steps.json`。

<!-- #region agent-search-example -->
```python
import os

from e2e_web import CacheConfig, ChatCompletionsExecutor, Web

model = ChatCompletionsExecutor()
search_params = {"query": "分布式系统"}
result_schema = {
    "type": "array",
    "maxItems": 3,
    "items": {
        "type": "object",
        "properties": {"title": {"type": "string"}, "url": {"type": "string"}},
        "required": ["title", "url"],
    },
}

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
    result = session.agent.extract("提取前三条结果", schema=result_schema)

print(result)
```
<!-- #endregion agent-search-example -->

</details>

配置兼容服务、使用 DeepSeek 或了解各个 Agent 方法的用途，见 [用自然语言操作页面](docs/guide/agent.md)。

## 接入现有 Playwright 页面

`Web.attach()` 可以借用已有的同步 Playwright Page。以下测试中的 `page` 由 `pytest-playwright` 提供。原有 Page、Context 和 Browser 仍由调用方管理。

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

更多 pytest fixture 和 unittest 用法见 [接入测试项目](docs/guide/testing.md)。仓库还提供可运行的模型用例。[完整示例指南](examples/README.md)

## 本地预览帮助文档

安装 Node.js 22 或更新版本，在仓库根目录运行以下命令，再打开终端打印的本地地址。

```bash
npm ci
npm run docs:dev
```

用 `npm run docs:build` 生成静态站点到 `docs/.vitepress/dist/`，用 `npm run docs:preview` 本地预览构建产物。

## 参考资料

- 浏览器和模型配置、定位器与断言、视觉、缓存、录屏、CDP 和错误码。[SDK 使用参考](docs/usage.md)
- 上游能力对照及 executor 请求和响应协议。[Web 能力对照](ALIGNMENT.md)
- SDK 参考了上游 `@e2e-dev/web` 的浏览器与 Agent 语义。[上游 e2e 项目](https://github.com/e2e-inc/e2e)

## 运行项目测试

在已从源码安装测试依赖的环境中执行。

```bash
python -m pytest -q -m "not browser"
E2E_WEB_BROWSER_TESTS=1 python -m pytest -q
```

第二条命令启用 Chromium 集成测试，覆盖本页的表单和站内搜索示例。搜索示例测试使用本地模拟模型服务。
