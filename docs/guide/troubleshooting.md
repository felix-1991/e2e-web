# 排错指南

先跑环境自检确认浏览器就绪：

```bash
python -c "from e2e_web import Web; print(Web().doctor())"
```

## 模型与 AI 语义模式

### `MODEL_UNAVAILABLE` 或 401 / 404

- **`.env` 路径**：默认只读当前工作目录 `.env`；其他路径请先调用 `load_env("path/to/.env")`。
- **地址格式**：`DEEPSEEK_BASE_URL` 填基础地址（如 `https://api.deepseek.com`）；`E2E_MODEL_ENDPOINT` 必须带完整 `/chat/completions`。
- **环境变量优先级**：终端里 `export` 过的变量会覆盖 `.env`。

### 视觉未生效或报不支持图片

- 使用 `DeepSeekExecutor` 时需同时设 `E2E_VISION=true` 和 `DEEPSEEK_SUPPORTS_VISION=true`。
- 会话已登记 `Secret` 时，为防止泄露会自动禁用 Agent 视觉截图。

### `CONTEXT_OVERFLOW` / `STEP_BUDGET_EXHAUSTED`

- 调整 `ObservationConfig(max_nodes=..., max_bytes=...)` 或 `E2E_OBSERVATION_MAX_NODES`。
- 将超长任务拆成多个聚焦的 `act()`，或把固定前置步骤改为 `session.screen` 操作。
- 网关不支持多轮增量对话时设 `AgentConfig(stateful=False)`。

### `ASSERTION_INCONCLUSIVE`

- 目标在折叠区或长页底部时改用 `session.agent.assert_(..., explore=True)`。
- 页面仍在异步加载时先 `session.agent.wait_for(...)`；精确值比对优先用 `session.expect(...)`。

## 缓存与回放

### `act()` 成功了但 `.e2e/cache` 没生成文件

- 录制必须经后续断言/等待确认后才在 `session.close()` 落盘，请在 `act()` 后补 `expect` / `wait_for_url` / `verify` / `assert_`。
- 检查是否处于 `CI=true`（未显式设 `mode` 时默认 `read-only`）。

### CI 报 `REPLAY_STALE`

- `strict=True` 检测到页面控件或路由变更。在本地默认 `read-write` 模式重跑更新 `.e2e/cache` 后提交；具体失配原因见 `steps.json` 中的 `cache.detail`。

## 定位、超时与隐私

- **很快超时**：`e2e-web` 超时单位是**秒**（如 `timeout=5`），原生 `session.page.*` 是**毫秒**；同时检查外层 `web.session(..., timeout=...)` 总预算。
- **`POLICY_DENIED`**：禁止读取或断言密码框、验证码框或已登记敏感字段的明文，请改验证业务结果（如跳转 URL 或成功提示）。
- **`Secret` 创建报错**：敏感值长度须 `>= 6` 字符。

## 环境与安装

- **`No module named 'e2e_web'`**：确认已通过 `uv run` 执行或已激活 `.venv`（包名 `e2e-web`，导入名 `e2e_web`）。
- **找不到 Chromium**：运行 `uv run playwright install chromium`（或激活 `.venv` 后运行 `python -m playwright install chromium`，Linux 加 `--with-deps`），或设 `E2E_CHROMIUM_EXECUTABLE`。
- **看不到窗口**：传 `Web(headless=False)` 或 `.env` 设 `E2E_HEADLESS=false`。

## 快速调试三步

1. 开 `artifacts_dir` + `trace_models=True`，先看 `steps.json` 的耗时、缓存详情与 `app_log`。
2. 卡住位置前打印 `print(session.screen.tree())`，核对实际语义节点。
3. 开 `Web(headless=False)` + `on_pause=lambda s: breakpoint()`，在代码中调用 `session.screen.pause()` 现场检查页面。

完整错误码见 [SDK 参考 — 结构化错误与生命周期](/usage#结构化错误与生命周期)。
