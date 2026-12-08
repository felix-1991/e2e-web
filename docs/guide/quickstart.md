# 安装并运行首个用例

`e2e-web` 是基于 Python Playwright 的同步网页自动化 SDK。你可以在**无需配置任何大模型或 API Key** 的前提下，先在 5 分钟内跑通第一个浏览器用例，之后再按需接入自然语言 Agent 或测试框架。

## 环境要求

| 依赖 | 最低版本 | 说明 |
| --- | --- | --- |
| Python | `>= 3.11` | 发行包名 `e2e-web`，Python 导入名 `e2e_web` |
| Playwright | `>= 1.51` | 安装 SDK 时自动安装，另需下载 Chromium 二进制 |

## 1. 安装 SDK 与 Chromium

推荐在独立虚拟环境中安装，并一次性拉取 Playwright 管理的 Chromium。

::: code-group

```bash [macOS / Linux (uv)]
git clone https://github.com/felix-1991/e2e-web.git
cd e2e-web
uv venv --python '>=3.11'
source .venv/bin/activate
uv pip install -e '.[test]'
python -m playwright install chromium
```

```powershell [Windows PowerShell (uv)]
git clone https://github.com/felix-1991/e2e-web.git
cd e2e-web
uv venv --python '>=3.11'
.\.venv\Scripts\Activate.ps1
uv pip install -e '.[test]'
python -m playwright install chromium
```

```bash [pip]
git clone https://github.com/felix-1991/e2e-web.git
cd e2e-web
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m playwright install chromium
```

:::

::: tip 可选依赖说明
- `.[test]`：附带 `pytest`，适合编写与运行测试用例；如果仅作为脚本库使用，可去掉 `[test]`。
- `.[state]`：附带 `cryptography`，仅在需要加密导出/导入登录态快照（`SessionState.export()`）时安装。
- Linux 服务器若缺少系统图形库，可执行 `python -m playwright install --with-deps chromium`。
:::

安装完成后，可以用内置自检确认浏览器是否就绪：

```bash
python -c "from e2e_web import Web; print(Web().doctor())"
```

看到 `status='pass'` 即表示环境准备完毕。

## 2. 运行第一个浏览器用例

将以下代码保存为 `quickstart.py`。该示例会在本地 Chromium 中渲染一段 HTML 表单、填写姓名并做断言，无需外部网络或 API Key：

<!--@include: ../../README.md#quickstart-example-->

在虚拟环境中执行：

```bash
python quickstart.py
```

终端打印 `浏览器操作通过` 即表示运行成功。

::: tip 想亲眼看到浏览器操作？
把 `Web()` 改为 `Web(headless=False)`，或者在运行目录的 `.env` 中写入 `E2E_HEADLESS=false`，再次运行即可弹出可视窗口观察执行过程。
:::

## 3. 三分钟理清核心对象

在改写成自己的业务用例前，先记住 `e2e-web` 的三个层次：

| 对象 | 作用 | 生命周期建议 |
| --- | --- | --- |
| `Web()` | 浏览器宿主，负责启动本地 Chromium 或连接 CDP | 整个脚本或测试会话复用一个实例 |
| `web.session(...)` | 隔离的浏览器上下文（独立 Cookie / Storage / 缓存 / 证据） | 每个业务用例创建一个，用 `with` 自动清理 |
| `session.screen` / `session.expect` / `session.agent` | 分别负责确定性定位、自动重试断言、自然语言 Agent 操作 | 在同一个 `session` 内自由混用 |

::: warning 注意超时单位差异
- `e2e-web` 的所有 `timeout` 参数均以 **秒（`float`）** 为单位，例如 `timeout=8.0`。
- 若直接调用原生 Playwright 的 `session.page.*` 方法，其超时参数仍遵循 Playwright 习惯（**毫秒**）。
:::

## 4. 换成你自己的网站

将 `set_content()` 换成 `session.goto(...)`，配合 `base_url` 和 `artifacts_dir`，即可开始自动化真实站点并保留排错记录：

```python
from e2e_web import Web

with Web(headless=False) as web, web.session(
    name="login-check",
    app_identity="my-app",
    base_url="https://your-app.example",
    artifacts_dir=".e2e/evidence/login-check",
) as session:
    session.goto("/login")
    session.screen.get_by_label("邮箱").fill("demo@example.test")
    session.screen.get_by_role("button", "下一步").click(timeout=5)
    session.wait_for_url("/login/verify")
    heading = session.screen.get_by_role("heading")
    session.expect(heading).to_have_text("安全验证")
```

运行结束后，`.e2e/evidence/login-check/steps.json` 会记录每一步的操作耗时、状态和页面日志，方便回溯。

## 下一步做什么？

<div class="next-steps-grid">
  <a class="next-step-card" href="/guide/locators">
    <strong>掌握定位器与确定性断言 →</strong>
    <span>系统学习 session.screen 查询、软断言、轮询断言、截图基线与网络拦截。</span>
  </a>
  <a class="next-step-card" href="/guide/agent">
    <strong>用自然语言操作页面 →</strong>
    <span>接入 DeepSeek 或 OpenAI 兼容模型，用 act / wait_for / assert_ / extract 完成复杂任务。</span>
  </a>
  <a class="next-step-card" href="/guide/testing">
    <strong>接入 pytest / unittest →</strong>
    <span>配置 fixture、复用登录态，或用 Web.attach() 接入已有的 pytest-playwright 项目。</span>
  </a>
  <a class="next-step-card" href="/guide/troubleshooting">
    <strong>遇到报错？查看排错手册 →</strong>
    <span>快速解决 Chromium 缺失、模型鉴权、超时和缓存未生效等高频问题。</span>
  </a>
</div>
