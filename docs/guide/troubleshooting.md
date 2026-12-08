# 常见问题与排错

遇到报错时，可以先按下面分类快速定位。绝大多数安装、模型配置和超时问题都能在 1 分钟内找到原因。

## 排错第一步：运行环境体检

在项目虚拟环境中运行内置自检，确认本地浏览器和初始化脚本是否就绪：

```bash
python -c "from e2e_web import Web; print(Web().doctor())"
```

如果 `status` 为 `warn` 或 `fail`，按提示信息修复后再运行用例。

## 环境与安装

### `ModuleNotFoundError: No module named 'e2e_web'`

- **原因**：未激活安装 SDK 时使用的虚拟环境，或混淆了包名与导入名。
- **解决**：确认已激活 `.venv`（macOS/Linux 执行 `source .venv/bin/activate`，Windows PowerShell 执行 `.\.venv\Scripts\Activate.ps1`）。注意安装名是 `e2e-web`，Python 中导入名是 `e2e_web`。

### 找不到 Chromium / 浏览器启动失败

- **原因**：仅安装了 Python 包，尚未下载 Playwright 浏览器二进制，或 Linux 缺少系统依赖。
- **解决**：
  ```bash
  python -m playwright install chromium
  # Linux 若提示缺少共享库（libgbm / libnss 等）：
  python -m playwright install --with-deps chromium
  ```
- 如需使用本机已有的 Chrome，可在 `.env` 中设置 `E2E_CHROMIUM_EXECUTABLE=/path/to/chrome`。

### 运行时看不到浏览器窗口

- **原因**：`Web()` 默认以无头模式（`headless=True`）启动。
- **解决**：改为 `Web(headless=False)`，或在运行目录 `.env` 中写入 `E2E_HEADLESS=false`。

## 模型配置与 Agent 调用

### `MODEL_UNAVAILABLE` 或 401 / 404 鉴权与路径错误

逐项检查以下三点：

1. **`.env` 位置**：SDK 默认只读取**当前工作目录**下的 `.env`。如果在其他目录执行脚本，请在创建 SDK 对象前显式调用 `load_env("path/to/.env")`。
2. **Endpoint 路径是否完整**：
   - `ChatCompletionsExecutor` 使用的 `E2E_MODEL_ENDPOINT` **必须包含完整的 `/chat/completions`**（例如 `https://api.openai.com/v1/chat/completions`）。
   - `DeepSeekExecutor` 使用的 `DEEPSEEK_BASE_URL` 则是**基础地址**（例如 `https://api.deepseek.com`），不要重复加 `/chat/completions`。
3. **环境变量优先级**：进程环境变量优先于 `.env` 文件；若终端里曾经 `export` 过旧的 Key，会覆盖 `.env` 中的值。

### 开启了视觉但模型没收到截图，或报不支持图片

- 使用 `DeepSeekExecutor` 时，需同时确认所选模型支持图像输入，并在 `.env` 同时开启：
  ```dotenv
  E2E_VISION=true
  DEEPSEEK_SUPPORTS_VISION=true
  ```
- 如果会话中登记了 `Secret`，出于防泄露保护，SDK 会自动禁用 Agent 视觉截图。

### `CONTEXT_OVERFLOW` 或 `STEP_BUDGET_EXHAUSTED`

- **原因**：页面语义树过于庞大，或步骤历史超出了 `max_input_tokens` 预算。
- **解决**：
  - 适当调大或收紧 `ObservationConfig(max_nodes=..., max_bytes=...)` / 环境变量 `E2E_OBSERVATION_MAX_NODES`。
  - 把超长任务拆分为 2～3 个更聚焦的 `act()` 步骤，每步写清完成条件。
  - 若供应商不支持多轮增量对话，可尝试 `AgentConfig(stateful=False)`。

## 定位、超时与安全策略

### 等待或断言意外很快超时

- **高频陷阱**：`e2e-web` 的所有 `timeout` 单位都是**秒（`float`）**，而原生 Playwright `session.page.*` 的 `timeout` 是**毫秒**。
  - 正确：`session.screen.get_by_role("button", "提交").click(timeout=5)`（5 秒）
  - 正确：`session.set_default_timeout(10.0)`（10 秒）
- 也请检查是否受外层 `web.session(..., timeout=...)` 总超时预算限制。

### 读输入框值或文本时抛出 `POLICY_DENIED`

- **原因**：目标控件属于密码框、一次性验证码框或已登记敏感字段。出于隐私保护，SDK 禁止读取或断言其明文值。
- **解决**：改用页面上的业务结果来验证（例如提交后出现「登录成功」或 URL 跳转到 `/dashboard`）。

### 创建 `Secret` 报错

- `Secret` 的值至少需要 **6 个字符**，避免短字符串在全链路脱敏时误伤正常页面文本。

## 缓存与回放

### `act()` 执行成功了，但 `.e2e/cache` 里没有生成缓存文件

- **原因**：录制必须经过**后续独立验证步骤**通过后，才会在 `session.close()` 时写入磁盘。单独的 `act()` 或 `extract()` 不会确认录制。
- **解决**：在 `act()` 后补上 `session.expect(...)`、`session.wait_for_url(...)`、`session.verify(...)` 或 `session.agent.assert_(...)`。
- 同时检查当前是否处于 `CI=true` 环境（该环境下未显式指定 `mode` 时默认为 `read-only`）。

### CI 中抛出 `REPLAY_STALE`

- **原因**：启用了 `CacheConfig(strict=True)`，而页面控件或路由发生了变化，导致已有录制过期。
- **解决**：在本地以默认 `read-write` 模式重跑并验证通过，更新 `.e2e/cache` 录制文件后提交；如果只需查看具体失配原因，检查 `steps.json` 中的 `cache.detail` 字段。

## 调试失败用例的「三板斧」

当一个用例表现不符合预期，又不确定卡在哪一步时，推荐按以下顺序排查：

1. **保存完整步骤证据**：给 `web.session()` 加上 `artifacts_dir=".e2e/evidence/debug"` 和 `trace_models=True`，跑完直接查看 `steps.json` 中的动作记录、耗时和 `app_log`（页面控制台与网络错误）。
2. **打印语义树**：在卡住的位置前调用 `print(session.screen.tree())`，直观核对 SDK 实际看到的控件角色、名称和层级。
3. **可视化 + 断点暂停**：结合 `Web(headless=False)` 与 `on_pause=lambda s: breakpoint()`，在代码中调用 `session.screen.pause()` 暂停执行并检查实时页面状态（暂停期间会话计时自动挂起）。

完整错误码清单（如 `ASSERTION_INCONCLUSIVE`、`STEP_NO_CONCLUSION`、`ACTION_MAY_HAVE_COMMITTED` 等）请见 [SDK 使用参考 — 结构化错误与生命周期](/usage#结构化错误与生命周期)。
