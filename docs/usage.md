# e2e-web 使用参考

本页是 `e2e-web` 的完整配置与 API 参考手册。初次上手建议先看 [快速开始](/guide/quickstart)、[AI 语义模式](/guide/agent)、[定位与页面控制](/guide/locators)、[断言与等待](/guide/assertions) 与 [结构化提取](/guide/extraction)；可运行示例见 [examples/README.md](https://github.com/felix-1991/e2e-web/blob/main/examples/README.md)。

::: info 定位与运行要求
`e2e-web` 面向浏览器中的网页与 Web 应用，要求 **Python >= 3.11** 和 **Playwright >= 1.51**。测试发现、编排与重试交由调用方使用 `pytest`、`unittest` 或自定义宿主管理。
:::

## 环境变量与优先级

SDK 自动从进程环境和当前工作目录的 `.env` 读取配置。优先级由高到低为：

1. 代码中传入的**显式参数**
2. 浏览器 `launch_options` 中的同名选项（仅针对浏览器启动项）
3. 当前进程的**环境变量**
4. 当前工作目录的 **`.env` 文件**
5. **SDK 内置默认值**

完整配置模板见 [`.env.example`](https://github.com/felix-1991/e2e-web/blob/main/.env.example)。仓库的 `.gitignore` 默认忽略 `.env` 和 `.e2e/`（后者可能包含登录态、缓存、步骤记录和截图）。

| `.env` 配置 | 内置默认值 | 生效范围 |
| --- | --- | --- |
| `E2E_HEADLESS=false` | `true` | `Web()` 启动的本地浏览器；设为 `false` 时显示窗口 |
| `E2E_CHROMIUM_EXECUTABLE=/path/to/chrome` | Playwright 安装的 Chromium | `Web()` 启动的本地 Chromium；传 `Web(executable_path="")` 可跳过该环境变量 |
| `E2E_VISION=true` | `false` | `act`、`assert_`、`wait_for`、`extract` 的会话默认值；开启后模型请求可附带截图 |
| `E2E_OBSERVATION_MAX_NODES=1500` | `200` | 单次结构化观察的语义节点数上限（范围 `1` ～ `100000`） |
| `E2E_OBSERVATION_MAX_BYTES=1048576` | `65536`（64 KiB） | 单次结构化观察序列化后的字节数上限（范围 `4096` ～ `1048576`） |
| `DEEPSEEK_SUPPORTS_VISION=true` | `false` | 为确实支持图像的 DeepSeek 模型或网关声明视觉能力 |

::: tip 环境变量细节
- 布尔配置支持 `true` / `false`、`1` / `0`，留空使用默认值。
- 会话可用 `AgentConfig(vision=False)` 覆盖 `E2E_VISION`，单次调用仍可指定 `vision=True` 或 `vision=False`。
- `.env` 默认仅从**当前工作目录**加载；如需指定其他路径，在创建 SDK 对象前调用 `load_env("config/test.env")`（传 `override=True` 可覆盖已有进程变量）。
:::

## 语义断言

### `assert_()` 与视觉证据

`session.agent.assert_()` 接收自然语言预期和可选的 `params`，调用模型依据当前页面的结构化观察判定是否通过（方法名末尾的下划线用于避开 Python 关键字 `assert`）。

- **可验证的内容**：可见文本、列表内容、控件是否可编辑、复选框是否勾选等页面可观察状态。
- **视觉模式**：
  - `vision=True`：支持图像的模型同时参考结构化观察与页面截图。
  - `vision="only"`：仅以页面截图作为判定或提取的页面证据。
- **保存截图证据**：`assert_(..., screenshot=True)` 会保存当前截图，路径记入 `session.steps`。
- **结果与等待**：判定失败抛出 `AssertionFailed`。如果目标状态需要等待异步加载，使用 `session.agent.wait_for()` 轮询同一条件；需要精确比较控件值或 URL 时，优先用 `session.expect()` 或 `session.verify()`。

### 滚动探索模式：`explore=True`

当断言需要检查长页面多个位置（例如页头与页脚）时，可开启探索模式：

```python
session.agent.assert_("列表顶部和底部分别显示开始和结束标记", explore=True)
```

- 探索模式允许模型执行滚动、查找目标以及调用显式注册的**只读工具**。
- 默认上限为最多 10 次滚动、6 次模型调用（受会话总预算约束），探索结束后保留当前滚动位置。
- 证据不足时抛出 `ASSERTION_INCONCLUSIVE`；看到明确反例时抛出 `ASSERTION_FAILED`。

### 有状态增量对话机制

内置 `ChatCompletionsExecutor` / `DeepSeekExecutor` 在 `act` 步骤（包含纯文本与 `vision=True` / `vision="on_demand"`）默认开启有状态多轮对话（`AgentConfig(stateful=False)` 可关闭）：

- 首轮发送完整屏幕观察，后续轮次仅发送增量 `changes`（`added` / `changed` / `removed` / `unchanged`）和新增动作历史；节点别名在整个步骤内保持稳定，iframe 节点通过本轮帧表定位。
- 列表换序或中间插入时通过 `changes.order` 携带新顺序；字段消失记在 `unset`；本轮对话框与下载事件随屏幕一同发送。
- 截断观察也可发送新增与变化，但不会据此错误推断节点被移除；增量过大或变化过多时自动回退发送整屏。
- 启用视觉时自动折叠陈旧截图（默认保留最新 2 张，累积 3 张陈旧图时批量折叠，输入预算紧张时进一步收紧）。
- 仅在探索断言、格式修复请求或无节点屏幕时回退为独立请求；历史超预算或服务商返回上下文溢出时，适配器会用当前整屏与有界历史重启会话并沿用节点别名。

## 确定性操作与验证

### `session.screen` 定位器与 `session.page`

`session.page`（同 `session.browser`）是原生同步 Playwright `Page`，可直接使用全部原生 API。常规脚本优先推荐通过 `session.screen` 定位与操作：

- 所有 `session.screen` 动作、读取与断言均自动记录到步骤事件，使用当前活动页与剩余会话预算，**`timeout` 单位为秒**。
- 调用 `session.set_default_timeout(8.0)` 可设置后续确定性操作和页面断言的默认超时（单次 `timeout` 可覆盖，仍受会话总预算限制；Agent 步骤沿用 `AgentConfig` 预算）。
- 作为弹窗、下载或网络响应触发器时，共享外层等待的截止时间；CDP 重连后原定位器可继续读取，已派发的动作不会因重连重复执行。
- 可随时调用 `session.screen.tree()` 读取主页面与已观察 iframe 的语义树，用于调试。

```python
screen = session.screen
invoice = screen.get_by_role("row").filter(has_text="Invoice 42")
invoice.get_by_role("button", "Pay").click(timeout=4)
session.expect(invoice.get_by_role("status")).to_have_text("Paid")

email = screen.frame_locator("iframe#billing").get_by_label("Email")
email.fill("demo@example.test")
session.expect(email).to_have_value("demo@example.test")
```

**查询与组合能力**：
- 支持 CSS、role、label、placeholder、text、test ID 和当前显示值（`get_by_display_value`）。
- 文本查询默认精确匹配，支持 `exact=False`、`re.Pattern` 和 `visible=True`。
- 支持 `filter(has=..., has_text=...)`、`or_()`、`first`、`last`、`nth(index)` 组合（同一 `frame_locator` 文档内同样支持嵌套 `filter(has=...)` 与 `or_()`）。
- 跟踪定位器的 `wait_for(state=...)` 支持 `visible`、`hidden`、`attached`、`detached`，成功后确认前置录制（iframe 宿主隐藏时，其内部节点仍可处于 `attached` 状态）。
- SDK 自有会话支持显示值与已跟踪闭合 Shadow DOM；读取或断言敏感字段（密码/验证码/已登记 Secret）的文本、值或属性会抛出 `POLICY_DENIED`。
- 需要原生 Playwright `Locator` / `FrameLocator` 时可使用 `session.locator()` 和 `session.frame_locator()`。

### 导航、多标签与弹窗

- **导航 API**：`goto()`、`reload()`、`back()`、`forward()` 和 `wait_for_url()` 共用会话 URL 策略与超时边界。`goto()` 默认 `wait_until="load"`，可选 `"commit"`、`"domcontentloaded"`、`"load"`、`"networkidle"`。
- **URL 等待**：`wait_for_url(pattern, timeout=None, ignore_case=None)` 在活动标签提交匹配 URL 后返回并自动确认前置 `act` 录制。字符串按 `base_url` 解析并在规范化后精确匹配（不展开 glob，`?` 视为查询分隔符）；正则匹配请传 `re.Pattern`。
- **标签页管理**：
  - `tabs()` 返回标签摘要；`tab(number=None)` 和 `tab_handles()` 返回稳定的 `BrowserTab` 句柄（提供 `number`、`is_active`、`is_closed`、`url()`（含首文档加载中的待定 URL）、`title()`、`activate()`、`close()`）。
  - `new_tab()`、`switch_tab()`、`close_tab()` 和 `set_viewport(width, height)` 可直接控制标签与视口。
  - `wait_for_popup(trigger)` 等待应用打开新标签并激活，返回标签编号。
- **子会话弹窗 `open_popup()`**：明确知道某动作会打开新标签并希望独立操作时使用：

```python
with Web() as web:
    session = web.session(name="catalog", app_identity="shop", executor=model)
    session.page.goto("https://your-app.example/catalog")
    popup = session.open_popup("点击第一条商品链接，在新标签页打开详情。", name="product")
    print(popup.page.title())
```

`open_popup()` 先监听原页面再执行动作，等待新页面 `DOMContentLoaded` 后返回子会话（共用单次默认浏览器超时）；子会话继承模型、Agent 与缓存配置，父会话关闭时自动一并清理，单独关闭子会话也会关闭对应标签。

在同一个 `act()` 内也可通过 `{"op": "switch_tab", "tab": 2}` 和 `{"op": "close_tab", "tab": 2}` 操作弹窗（`observation.tabs` / `active_tab` 提供标签编号）。切换后 `session.page` 指向新活动页，旧节点和截图引用失效；最后一个标签与 `Web.attach()` 借用的初始页受保护。

### 断言、截图基线与缓存确认

```python
session.page.get_by_label("Email").fill("demo@example.test")
session.expect(session.page.get_by_role("status")).to_have_text("Saved")

# 整页和元素截图自动遮罩敏感字段；update=True 在连续截图稳定后写入基线
session.expect(session.screen).to_have_screenshot("baselines/profile.png", max_diff_ratio=0.01)
session.expect(screen.get_by_role("navigation")).to_have_screenshot("baselines/nav.png", max_diff_pixels=20)

# 软断言：失败先累计，可随时 assert_no_soft_errors() 或在 session.close() 时统一抛出
session.expect_soft(session.page.get_by_role("heading")).to_have_text("Profile")
session.assert_no_soft_errors()

# 通用轮询断言：支持 to_equal / to_be_truthy / to_be_falsy / to_contain / to_match / to_satisfy 及 .not_
session.expect_poll(lambda: len(session.cookies()), timeout=5).to_equal(2)

# 将已有 pytest / unittest / Playwright 断言纳入缓存确认
session.verify(lambda: existing_assertion(), label="Saved state")
```

::: warning 哪些验证会确认 `act()` 缓存录制？
只有以下调用通过时会确认之前的 `act` 录制：
- `session.expect()`（含 `to_have_screenshot`）与通过的 `session.expect_soft()`
- `session.expect_poll()`、`session.verify()`、`session.wait_for_url()`、跟踪定位器的 `wait_for()`
- 通过的 Agent 判断（`session.agent.assert_()`、`session.agent.wait_for()`）

SDK 无法识别外部普通 Python `assert`。原生 `session.page` 调用不计入 SDK 动作预算和步骤事件；`verify()` 回调内不要重入 `session.observe()` 等 SDK 步骤。
:::

对 `session.screen` 定位器调用 `to_have_screenshot()` 时，SDK 会先滚动到目标并以 CSS 像素裁剪视口内区域（超出视口的旧基线需用 `update=True` 重新生成）；传原生 Playwright `Locator` 时使用原生元素截图尺寸。

### 存储状态、登录态与上下文重置

- **`capture_state(envelope=False)`**：基于 Playwright >= 1.51 的 `indexed_db=True` 保存 cookies、localStorage 与 IndexedDB；`envelope=True` 输出版本化封套 `e2e-web-storage-state@1`。原生快照与封套均可传给 `restore_state(state)` 或 `web.session(..., storage_state=state)`（不接受文件路径字符串）。
- **`save_state(expires_in=3600)`**：返回绑定 `app_identity` 的 `SessionState`（含存储快照与已登记 Secret），同样可直接传给 `restore_state()` 或 `storage_state=...`。安装 `e2e-web[state]` 后，可用 `state.export(key=key)` 加密导出为字节，再用相同 32 字节密钥通过 `SessionState.from_bytes(data, key=key)` 导入（过期、认证失败或 `app_identity` 不匹配均会拒绝）。
- **上下文控制**：自有普通上下文支持 `reset()`（新建空白上下文）与 `restart()`（重开标签但保留上下文存储）；`fill_secret(target, secret)` 可直接向授权控件填入敏感值。

### 网络路由、响应与下载

- **会话级网络路由 `session.route(pattern, handler)`**：
  - 返回幂等注销回调；`unroute(pattern)` / `unroute_all()` 移除用户路由（`unroute_all()` 保留受保护应用凭据头）。
  - `pattern` 支持 glob（`*` / `**` / `?` / `\` 转义）和 `re.Pattern`。
  - 回调接收 `WebRoute`，支持 `fulfill(status=200, headers=..., content_type=..., json=..., body=..., path=...)`（`json=None` 返回 JSON `null`）、`continue_(url=..., method=..., headers=..., post_data=...)`（请求头值为 `None` 表示移除，并自动合并受保护应用头）、`fallback()`、`abort()` 和 `fetch()`。
  - 每条请求强制单次决策；回调未决或抛异常时自动 `abort` 并将错误锁存至下一步骤或 `session.close()`。CDP 重连后自动重装已注册路由。
- **等待响应 `wait_for_response(pattern, trigger=...)`**：先监听活动标签再执行可选同步回调（如 `trigger=lambda: session.goto("/stream", wait_until="commit")`）。匹配超时仅针对响应头；`body()` / `text()` / `json()` 每次读取使用独立预算（默认 `AgentConfig.action_timeout`，受会话预算约束），读取超时后可重试继续接收同一响应体。
- **等待下载 `wait_for_downloads()`**：按下载启动顺序返回 `DownloadedFile`（同名文件自动分配不同路径，整批失败时自动清理本次写出的文件）。远程 Chromium 下载可配置 `remote_dir` 和 `remote_read(path, suggested_filename)` 复制远端文件到本地。

### 脚本求值、Cookie、对话框与受保护应用

- **`session.evaluate(expression, arg=..., timeout=None)`**：在页面代码运行前构造自包含 JSON 编码器，抗 `window.JSON` / `Object.keys` 篡改，结果自动脱敏。CDP 场景中只派发一次，派发后断线报 `ACTION_MAY_HAVE_COMMITTED`；页面异常报 `EVALUATE_FAILED`，非有限数字或循环引用报 `INVALID_ARGUMENT`。
- **样式与环境**：`session.read_style(target, properties)` 直接读取计算样式不触发可操作性等待；`session.environment` 提供浏览器版本与 User-Agent 诊断。
- **Cookie 与原生对话框**：`session.cookies()` / `set_cookies()` / `clear_cookies(name=..., domain=..., path=...)` 管理上下文 Cookie；`session.on_dialog(handler)` 注册 LIFO 堆叠对话框处理器（`"accept"` / `"dismiss"` / 回调）并返回幂等注销函数，未决或异常时自动 dismiss 并锁存错误。
- **受保护应用与上下文配置**：
  - `base_url` 仅接受 HTTPS 或环回地址 HTTP，不可包含凭据、查询串或片段。
  - `headers` 与 `basic_auth=(username, password)` 配合 `base_url` / `credential_origins` 按来源隔离，值均支持 `Secret` 并自动脱敏；配置 `headers` 时强制 `service_workers="block"`，按初始请求目标来源注入。
  - `web.session()` 支持 `user_agent`、`locale`（BCP 47）、`timezone_id`（IANA 时区）、`color_scheme`、`reduced_motion` 和按浏览器校验的 `permissions`（与 `context_options` 或 `headers` 冲突时拒绝）。
  - 运行期可用 `session.emulate_media(color_scheme=..., reduced_motion=...)` 跨所有标签页与 CDP 重连持久化媒体仿真。
- **调试断点**：创建会话时传入 `on_pause=lambda session: breakpoint()`，在代码中调用 `session.screen.pause()` 暂停执行（回调期间自动暂停会话计时；省略回调时直接返回）。

## Agent 与模型

### `AgentConfig` 会话预算与配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `timeout` | `30`（秒） | `act` / `act_once` 步骤默认总超时 |
| `judgment_timeout` | `30`（秒） | `assert_` / `wait_for` / `extract` 默认超时 |
| `action_timeout` | `20`（秒） | 单个浏览器操作超时；控件未就绪时失败信息交还给模型 |
| `max_actions` | `50` | 单步最多执行的浏览器动作数 |
| `max_model_calls` | `60` | 单步最多发起的模型调用次数 |
| `max_input_tokens` | `None` | 单次请求的输入 Token 估算上限（含系统提示、历史、观察与图像） |
| `vision` | `None` | 会话默认视觉模式（`bool` / `"on_demand"` / `"only"`），可覆盖 `E2E_VISION` |
| `stateful` | `True` | 内置 HTTP 执行器在 `act` 中保持多轮增量对话 |
| `context` / `name` | `""` / `"default"` | 附加业务上下文文本与 Agent 名称（进入缓存键） |
| `on_before_action` / `on_action` | `None` | 动作前/动作后钩子回调（单次 `act` 可覆盖） |

会话还可指定总 `timeout` 和 `Cancellation`。并行测试时应为每个线程创建独立的 `Web` 与 `WebSession`。在 `act` 中若连续观察长期无新证据或反复回到同一画面，SDK 会提醒模型换路或结束，持续循环将抛出 `STEP_NO_CONCLUSION`。

### 五大 Agent 方法

- **`act(instruction, params=None, *, timeout=None, max_actions=None, max_model_calls=None, vision=None, cache_key=None, cache=None)`**
  - 返回 `ActResult(summary, actions, model_calls, cache)`。
  - 单次模型决策最多可批量返回 8 个动作，依次校验目标并执行（导航、交互目标变化或动作失败时自动重观察）。
  - 相同指令可用不同 `cache_key` 独立录制；`cache=False` 让单步跳过缓存读写。
- **`act_once(instruction, params=None, timeout=None, max_model_calls=None, vision=None)`**
  - 执行单个动作成功后即返回 `ActResult`，适合立即衔接确定性断言。
- **`assert_(instruction, params=None, timeout=None, vision=None, explore=False, screenshot=False)`**
  - 执行实时语义断言；模型输出格式不符时至多请求修复一次。探索模式可额外指定 `max_actions` / `max_model_calls`。
- **`wait_for(instruction, params=None, timeout=None, interval=1, max_model_calls=None, vision=None)`**
  - 轮询实时判断：先判断一次，静止页面只在本地观察，首次变化时立即判断，持续变化时按 `interval` 节流；开启视觉时同时比较截图。
- **`extract(instruction, schema=None, *, params=None, timeout=None, vision=None)`**
  - 默认返回 `str`；第二参数（可位置或关键字传入）支持原生标量（`int`/`float`/`bool`/`Decimal`/`date`/`UUID`）、泛型容器（`list[T]`/`dict[K, V]`/`tuple[...]`）、`Literal`/`Enum`、`@dataclass`、`TypedDict`、Pydantic v2 `BaseModel`、`Annotated[T, Field(...)]`、`TypeAdapter`，并继续兼容字典和布尔值形式的 JSON Schema。
  - 顶层类型为可选（如 `str | None`、`OrderSummary | None`）时，页面缺失目标信息直接返回 `None`；非可选类型缺失时抛出 `AssertionFailed("ASSERTION_INCONCLUSIVE")`。
  - 支持 `params` 模板参数与脱敏投影；校验失败至多自动修复一次。`extract` 不确认缓存录制。

### 执行器与协议约束

- **`ChatCompletionsExecutor`**：向完整 `/chat/completions` 地址发送非流式请求，解析 `choices[0].message.content` 中的 JSON 对象。`api_key` 留空时省略鉴权头；支持 `json_mode=True`、`native_tools=True`、`max_input_tokens` 与 `price_per_mtok`。
- **内置重试与提示缓存**：
  - 对 5xx、429 和连接超时按指数退避重试，分块 `read1()` 收紧每次 socket 超时，严格遵守截止时间与 120 秒 stall 上限。
  - 上下文超长归类为 `CONTEXT_OVERFLOW` 并触发一次收缩重试；内容审查拒答归类为 `MODEL_REFUSED`。
  - 对 Anthropic / OpenRouter / Bedrock Claude 自动注入 `ephemeral` 提示缓存断点，对官方 OpenAI / Azure OpenAI 注入 `prompt_cache_key` 和 `store=False`。
- **费用与推理记录**：`price_per_mtok` 支持 `(输入, 输出)` 或 `(输入, 输出, 缓存输入)` 元组；`session.total_usage` 汇总整场用量（含 `peak_prompt_tokens`、`cache_write_tokens`、`estimated_cost_usd`、`token_accounting`）；`StepRecord.reasoning` 保留脱敏后的推理摘录（最多 600 字节）。
- **独立判断模型**：在 `web.session(..., judge=model2)` 可为 `assert_` / `wait_for` / `extract` 单独配置判断模型。
- **接入自定义模型 SDK（`FunctionExecutor`）**：

```python
from e2e_web import FunctionExecutor

def decide(request, *, timeout):
    # 接入现有 SDK；必须遵守 timeout，并返回决策 JSON 字典
    return your_model_sdk.decide(request, timeout=timeout)

executor = FunctionExecutor(decide)
```

- **请求与返回协议**：请求含 `kind`、脱敏的 `instruction/params/context/observation`；`act` 另含历史动作、最多 8 KiB 前序步骤摘要 `prior_steps` 和项目工具（判断与提取不接收历史摘要）。完整返回协议见 [ALIGNMENT.md](https://github.com/felix-1991/e2e-web/blob/main/ALIGNMENT.md)。
- **容错与效果校验**：结构不合法响应、未知工具或参数错误会作为 `dispatched=False` 写回历史，连续三次拒绝后停止；策略拒绝或动作执行失败立即停止；模型网络错误不会被误报为应用断言失败。点击或按键后页面无变化时，下一轮自动附带 `action_effect` 提示模型核对结果；主文档导航或重载后拒绝用旧观察派发动作。

### 整步执行器

将定义了 `name` 和 `run_step(context)` 的 Python 对象传给 `executor=`，即可接管 `act()`、`act_once()` 和 `assert_()` 的整步执行：

- 通过 `context.observe(tree=True)` 获取新观察，通过 `context.actions` 与页面交互，用 `context.read(node_id, style=["display"])` 查看允许的 CSS 属性，用 `hit_test(x, y)` 查询视口 CSS 像素坐标命中的已观察节点，用 `context.attach_turns()` 保存有限数量的脱敏模型轮次。
- 继承会话缓存模式（设 `cache="off"` 让每步直接进入 `run_step()`）；`name` 区分执行器，`version` 变化使旧录制失效；部分回放后通过 `context.replayed_prefix` 获取已执行前缀与停止原因。裸坐标动作与宿主写工具实时派发。
- 可提供 `model` 或 `judge` 决策适配器供 `wait_for()` 与 `extract()` 使用（会话的 `judge=` 也可单独提供）。

## Web 动作与扩展工具

### 支持的 Agent 动作

- **导航与视口**：`navigate`（仅允许有效 http/https URL 和 `about:blank`，相对路径按 `base_url` 解析）、`back`、`forward`、`reload`、`resize_viewport`（200 ～ 4096 整数 CSS 像素，实时执行，旧截图和引用失效）。
- **鼠标与指针**：`click`、`double_click`、`right_click`（三者均支持 `modifiers`，如 `["Shift"]`、`["ControlOrMeta"]`）、`long_press`（默认 500 ms，可设 `duration_ms` 100 ～ 10000 ms）、`hover`、`drag`。
- **表单与键盘**：`fill`、`type`、`press`、`focus`、`blur`、`check`、`uncheck`、`select`、`upload`、`fill_secret`。
- **观察与滚动**：`observe`（重新读取变化中的页面，占模型轮次但不计动作数）、`scroll`、`scroll_to`、`scroll_find`、`wait`、`dialog`。

**动作行为细则**：
- **`select`**：支持标签字符串、单项描述符（`{"label": "North"}`、`{"value": "N"}`、`{"index": 0}`、`{"group": "South", "label": "Office"}`），原生 `<select multiple>` 可传数组（`[]` 清空）。动作预算内等待缺失选项并在变更前校验全部选项。
- **无目标键盘操作**：`press` 和 `type` 可省略 `target` 直接作用于当前键盘焦点（可进入 iframe 与已跟踪闭合 Shadow DOM），省略 `target` 的 `type` 支持 `"replace": true`；含无目标键盘动作的步骤不缓存录制。`press` 支持 `times`（1 ～ 20 次连按，实时执行）。当前焦点文本选区通过 `selection` 暴露（密码、验证码与登记 Secret 会话隐藏）。
- **`check` / `uncheck`**：已在目标状态时直接返回，否则点击一次并在动作超时内等待状态更新（适配延迟更新的 ARIA 开关）。
- **`popovertarget`**：原生触发器可用 `click` 开关，观察通过 `expanded` 与 `controls` 暴露关联面板。
- **目标定位范围**：支持 `role/name`、`text`、`label`、`placeholder`、`test_id`、`CSS`、`nth` 及 `frame`（单个选择器或由外到内列表）；除 CSS 外均覆盖可读取的闭合 Shadow DOM。广度优先最多观察 20 个 iframe、最深 8 层。

### 初始化脚本与应用日志

- **初始化脚本**：自建会话可通过 `init_scripts=("JS 源码", Path("init.js"))` 在建页前注入到所有后续页面、弹窗和 iframe；也可用 `session.add_init_script("config => { window.appConfig = config; }", {"locale": "zh-CN"})` 传单个 JSON 参数。
- **应用日志 `session.app_log`**：读取所属页面最近 60 条控制台消息、未捕获异常和网络错误；每个 `StepRecord.app_log` 收录该步期间日志并在配置 `artifacts_dir` 后写入 `steps.json`（截断前脱敏，网络 URL 仅保留来源和路径）。

### 文件上传与受信任业务工具

- **文件上传**：可指向 `<input type="file">`、关联 `<label>` 或点击后触发文件选择器的控件。默认允许当前工作目录（拒绝隐藏路径与根外路径），可通过 `upload_roots=(...)` 收紧（传 `()` 禁止项目文件）。内置样本无需本地文件：`sample:photo.png`、`sample:photo.jpg`、`sample:document.pdf`、`sample:notes.txt`、`sample:table.csv`、`sample:empty.txt`。要录制上传步骤，需在 `params` 中逐个传入文件路径。
- **扩展工具 `Tool`**：`Tool(name, description, schema, handler, mutates=False)` 注册受信任业务工具，参数按 JSON Schema 校验。`mutates=True` 的变更型工具占动作预算，回放到工具前交接给模型；只读工具可出现在录制步骤中，且 `assert_(explore=True)` 仅允许调用只读工具。

## 结构化观察、视觉与 closed shadow DOM

### 观察数据结构与预算

`Web.session()` 和 `Web.attach()` 自动读取 `E2E_OBSERVATION_MAX_NODES` 与 `E2E_OBSERVATION_MAX_BYTES`，也可传入 `observation=ObservationConfig(...)` 单独覆盖：

```python
session = web.session(name="checkout", app_identity="shop", executor=model)
observation = session.observe()
# observation: id / nodes / tree / frames / truncated / visited / url / title / viewport
#              active_tab / tabs / tab_count / dialogs / downloads
# nodes: id / parent_id / role / name / text / test_id / value / disabled / editable /
#        readonly / checked / indeterminate / selected / expanded / pressed /
#        focused / secure / purpose / attributes / active_descendant / scrollable /
#        input_type / placeholder / bounds / in_viewport / frame
```

- **结构与模态框**：无原生角色的可见图标可通过 `data-testid` 进入观察；`parent_id` 与缩进树展示表格行、列表项、`aria-owns` 及 iframe 边界。配置了 HTTP(S) `base_url` 时，iframe 同站筛选以 `base_url` 为基准。原生 `<dialog>` 通过 `showModal()` 打开时，只读取最上层模态框内容。
- **名称与属性**：可访问名称与 `description` 遵循 [AccName 1.2 算法](https://www.w3.org/TR/accname-1.2/)（上限各 512 字符，支持自引用、ARIA 元素反射、`ElementInternals` 默认语义、表单嵌入值及 CSS 生成文本，省略密码/验证码值）。`select` 节点提供 `multiple` 及最多 32 项 `options`；`controls` 关联弹窗或面板节点；`scrollable` 标识可滚动轴（`x` / `y` / `xy` / `""`）。
- **原生对话框与失败反馈**：原生 `alert` / `confirm` / `prompt` / `beforeunload` 默认被 dismiss，需要确认时模型先返回 `{"op": "dialog", "action": "accept"}`（`prompt` 可带最多 1024 字符的 `text`），结果记入 `observation.dialogs`。单个动作失败（目标缺失、不可操作、`NODE_STALE`）会写回模型历史让模型改道（同一动作连续失败 2 次或整步失败 5 次停止）。
- **节点引用与语义重定位**：Agent 优先使用 `{"by": "ref", "value": "节点 id", "observation": "observation.id"}`；`NODE_STALE` 时可尝试一次唯一语义重定位。同名控件录制时自动附带唯一祖先范围（如 `within: {"role": "row", "test_id": "account-lin"}`）。`truncated=True` 时可调大预算或滚动。

### 视觉模式、坐标动作与滚动搜索

- **按需截图**：`vision=True` 每轮附图；`vision="on_demand"` 先发语义观察，模型可返回 `{"action": {"op": "screenshot"}}` 按需请求截图（无交互节点时首轮自动附图）。已登记 Secret 时禁用视觉。
- **坐标动作**：支持 `click_at`、`double_click_at`、`right_click_at`、`long_press_at`、`hover_at`、`drag_at`、`swipe_at`、`type_at`（支持 `replace: true`）、`press_at`、`select_at`（长按/拖拽/滑动支持 `duration_ms`）。SDK 截图按长边 768 降采样，执行前按 `visual.scale` 映射回视口并核对 URL、范围与像素变化；语义观察超时时可提供遮罩截图并标记 `tree_unavailable`。
- **坐标回放**：要求开启视觉；带唯一元素锚点且有可确认语义/路由/标签变化的点击、悬停和拖拽按元素相对位置回放（遮挡或命中偏移前停止），纯像素交互则逐动作核对截图与终态画面。
- **滚动与搜索**：`scroll_to(target)` 滚入视口；带 `target` 的 `scroll` 从实际命中点向上寻找可滚动祖先；`scroll_find(target, direction, steps, container?)` 支持四向最多 800 次滚动（到边缘时短暂等待懒加载追加），有可验证终态变化时支持录制与回放。

### closed Shadow DOM 支持

- **Chromium**：通过 DevTools 原生读取 `<template shadowrootmode="closed">` 和已创建的闭合根（包括 `Web.attach()` 借用页面和同站 iframe）。自有 Context 截图自动遮罩闭合根内的敏感字段；借用页面发现闭合根内含敏感字段时拒绝截图。
- **Firefox / WebKit**：通过初始化脚本跟踪动态 `attachShadow()`。借用页面需在导航前手动安装：

```python
from e2e_web.semantics import SEMANTIC_INIT

page.add_init_script(script=SEMANTIC_INIT)
page.goto(APP_URL)
with Web.attach(page, name="borrowed", app_identity="shop", executor=model) as session:
    session.agent.act("操作组件内的控件")
```

## DeepSeek 模型配置

DeepSeek 官方 [API 快速开始](https://api-docs.deepseek.com/) 与 [视觉说明](https://api-docs.deepseek.com/guides/vision/) 使用支持图像的 `deepseek-flash`（JSON 输出见 [DeepSeek JSON 文档](https://api-docs.deepseek.com/guides/json_mode/)，函数调用见 [DeepSeek 函数调用文档](https://api-docs.deepseek.com/guides/tool_calls/)）。

```bash
export DEEPSEEK_API_KEY='你的 API Key'
export DEEPSEEK_MODEL='deepseek-flash'
```

```python
from e2e_web import AgentConfig, DeepSeekExecutor, Web

model = DeepSeekExecutor(request_options={"max_tokens": 4096})
with Web() as web:
    with web.session(
        name="search",
        app_identity="my-app",
        executor=model,
        agent=AgentConfig(timeout=120, judgment_timeout=60),
    ) as session:
        session.page.goto("http://localhost:3000")
        session.agent.act("搜索 Python 文档")
        session.agent.assert_("显示相关搜索结果")
```

- **默认行为**：`DeepSeekExecutor` 默认开启 JSON 输出、关闭 thinking；模型名、API Key 与 `DEEPSEEK_BASE_URL` 优先取构造参数，其次取环境变量/`.env`。确认模型支持图像时，同时设置 `DEEPSEEK_SUPPORTS_VISION=true` 和 `E2E_VISION=true`。
- **原生工具调用**：开启 `DeepSeekExecutor(native_tools=True)` 或 `ChatCompletionsExecutor(..., native_tools=True)` 后，由 SDK 管理工具定义与响应格式（单轮 `act` 最多批量调用 8 次 `web_action`；若供应商返回 400 不支持 `tool_choice="required"` 自动降级为 `"auto"`；DeepSeek thinking 自动回传推理消息）。
- **输入预算**：内置 HTTP 适配器与 `AgentConfig` 均支持 `max_input_tokens`（同时配置取较小值），按 UTF-8 字节与 28×28 图像块估算；超预算时优先保留焦点、视口内控件及祖先并设 `truncated`，彻底放不下时在请求前抛出 `STEP_BUDGET_EXHAUSTED`。
- **兼容服务示例**：`ChatCompletionsExecutor(endpoint="https://你的网关/v1/chat/completions", model="模型名", api_key=..., json_mode=True, request_options={"max_tokens": 4096})`（`request_options` 不可覆盖 `model`/`messages`/`stream`）。
- **仓库示例与实测脚本**：[examples/deepseek_example.py](https://github.com/felix-1991/e2e-web/blob/main/examples/deepseek_example.py)、[examples/deepseek.env.example](https://github.com/felix-1991/e2e-web/blob/main/examples/deepseek.env.example) 与 [scripts/live_web_validation.py](https://github.com/felix-1991/e2e-web/blob/main/scripts/live_web_validation.py)。

## Secret、动态参数与隐私

```python
from e2e_web import Secret, Unique

session.agent.act("填写凭据", {
    "password": Secret("password", os.environ["TEST_PASSWORD"], purpose="password"),
})
session.agent.act("创建记录", {"name": Unique(run_specific_name)})
```

- **`Secret` 约束与脱敏**：
  - 仅向 executor 暴露名称和用途，通过 `fill_secret` 在执行边界填入；`purpose="password"` 仅允许密码框，默认 `purpose="credential"` 为通用敏感值。
  - 每次 `act`（含缓存回放）都必须在本次 `params` 传入对应 `Secret` 授权；自定义 `Engine` 须实现 `fill_secret(descriptor, secret, timeout=...)` 并执行相同检查。
  - 值至少 6 个字符；也可在 `web.session(..., secrets=(...))` 提前登记页面已有敏感值。
  - 已登记值从观察、历史、错误和步骤文件自动脱敏，缓存仅存名称；自有 Playwright 会话截图自动遮罩密码框、一次性验证码框和 SDK 填过敏感值的字段（但应用回显在字段外的像素无法自动识别）。
- **`Unique` 动态参数**：将本次运行唯一字符串替换为模板槽位以复用录制；拒绝重叠或重复的 `Unique` 值，应使用足够独特的值避免与页面无关文本子串碰撞。
- **安全边界声明**：`e2e-web` 不是第三方 Python 代码沙箱。自定义工具、executor、原生 `session.page` 调用、`storage_state` 和 Playwright 原生 trace/video 由宿主自行管理，未登记的敏感信息不会自动脱敏。

## 缓存、CI 和证据

### 缓存模式与键构成

- **模式**：本地默认 `read-write`；`CI=true` 且未指定 `mode` 时自动 `read-only`；支持 `off`、`read-only`、`read-write`，`strict=True` 强制只读。
- **目录与重试**：默认 `.e2e/cache`（不读取 Node/CLI 配置），通过 `CacheConfig(directory=...)` 修改。重试时传 `CacheConfig(attempt=1)` 跳过刚失败的旧录制重新录制。
- **缓存键维度**：包含 project、会话 `name`、`app_identity`、引擎协议、agent、脱敏上下文、指令、模板参数、同签名出现序号、非 Chromium 浏览器维度（`firefox`/`webkit`）及自定义 `test_id_attribute`；不含 Secret 明文。
- **存储与版本**：支持自定义 `CacheStore`（可提供 `entries()` 供严格模式扫描旧 key）。本地文件上限 1 MiB、`0600` 原子写入，独立于 Node 的 trace-1 格式。当前 Playwright 缓存 policy 为 `27`（自定义引擎为 `9`），升级后请在 `read-write` 模式重跑确认再用于 `strict=True`。

### 录制校验、验证码与自愈回放

- **确认与暂存**：新录制暂存至后续通过的实时验证确认后，在 `session.close()` 落盘（未确认条目在读写模式删除，先前已验证录制不受后续独立失败影响）。多动作 `act` 仅看到输入回显时跳过录制；单动作 `act_once` 可用控件自身值/状态变化作为证据。
- **一次性验证码保护**：对 `autocomplete="one-time-code"` 字段的填充或焦点键盘输入会自动遮蔽值和历史，回放执行前置动作后把验证码留作合法运行时缺口（严格模式也接受）；若普通录制目标变为验证码字段，回放会拒绝写入旧值。
- **锚点与自愈**：
  - 回放核对起止来源、路由、文档版本（含 iframe 与同 URL 重载）和终态语义行/复合控件状态变化，并检测新增告警；忽略无关文本变化。
  - `test_id` 中的 UUID、长十六进制片段和时间戳可按形状模糊降级匹配（精确值优先）；原 `test_id` 消失后也可按唯一语义身份回放。
  - 普通模式失配时自动交接给模型续跑，原因记入 `StepRecord.cache["detail"]`：`end-mismatch` 若模型无需修复即确认完成，自动刷新终态锚点与 `end_wait_ms` 自愈；若执行了修复动作则在读写模式下合并新录制。严格模式对过期记录抛出 `REPLAY_STALE`。

### 证据、AI Trace 与录屏

- **`artifacts_dir`**：关闭会话时写出 `steps.json`（含观察、模型、动作、策略事件，以及确定性导航/标签/状态步骤自动采集的 `trace_screen` 快照）。同时设置 `trace_models=True` 额外生成 DevTools 格式的脱敏 `ai-trace.json`。也可通过 `session.steps`、`on_step` 和 `session.screenshot(path)` 接入自有报告系统。
- **录屏**：支持 Playwright `Page.screencast` 的环境可配置 `web.session(..., video="on"|"retain-on-failure", video_size=(w, h), video_quality=0..100, video_dir=...)` 或调用 `start_video(...)` / `stop_video()`（返回 `VideoSegment(path, started_at, url=None)` 元组）。远程浏览器可用 `session.attach_provider_video(stop_recording, retain_on_failure=False)` 接入原生录屏。视频无字段遮罩，注册 Secret 前应先停止录屏。
- **CI 实践**：缓存目录应与 steps/视频等证据目录分开；CI 常规回归使用已提交缓存 + `CacheConfig(strict=True)`，预热任务显式设 `read-write`。模型断言始终实时执行，缓存节省的是操作决策而非断言本身。

## 结构化错误与生命周期

捕获 `E2EError` 并检查 `.code`。其中 `AssertionFailed` 同时继承自 `AssertionError`，`StepTimeout` 同时继承自 `TimeoutError`。

| 分类 | 常见错误码 |
| --- | --- |
| 模型相关 | `MODEL_UNAVAILABLE`、`MODEL_PROVIDER_FAILED`、`MODEL_OUTPUT_INVALID`、`MODEL_REFUSED`、`CONTEXT_OVERFLOW` |
| 断言与预算 | `ASSERTION_FAILED`、`ASSERTION_INCONCLUSIVE`、`STEP_TIMEOUT`、`STEP_BUDGET_EXHAUSTED`、`STEP_NO_CONCLUSION` |
| 策略与执行 | `POLICY_DENIED`、`EVALUATE_FAILED`、`ACTION_MAY_HAVE_COMMITTED`、`REPLAY_STALE` |
| 连接与生命周期 | `BROWSER_CONNECTION_FAILED`、`UNSUPPORTED_CAPABILITY`、`CANCELLED`、`SESSION_CLOSED`、`CONCURRENT_OPERATION` |

同步回调与 `Cancellation` 为协作式取消，SDK 在操作前后检查截止时间并向 Playwright 及内置 HTTP 请求传递剩余时间。`session.close()` 幂等，即使证据写入失败也会完成资源释放。

### 托管 Chromium 与测试 ID

- **启动与连接选项**：`Web()` 支持 `launch_timeout`（本地启动超时，秒）、`connect_timeout`（CDP 建连超时，秒）、`chromium_sandbox`（macOS/Windows 默认开启，Linux 默认沿用 Playwright 关闭，可显式覆盖）以及 `Web().doctor()` 环境自检。
- **自定义 CDP 与 Provider**：
  - 固定或动态地址使用 `Web(cdp_url=..., cdp_headers=...)`（`cdp_url` 支持字符串或接收超时秒数的可调用 resolver，`cdp_headers` 仅用于 CDP 握手）。
  - 自定义生命周期管理器使用 `Web(provider=lease, provider_scope="host"|"session")`，进入管理器可返回 CDP 地址、`(endpoint, headers)` 或 `BrowserLease(endpoint, headers=..., reconnect_endpoint=..., persistent=False, id=None)`。
- **持久上下文与自动重连**：
  - `Web(cdp_url=endpoint, reconnect_endpoint=endpoint)` 或 `BrowserLease(..., persistent=True)` 使用专用 Chromium 默认上下文（每上下文单会话）。
  - 断线时 SDK 在观察、截图与 Agent 动作边界自动重连，校验原上下文/标签 CDP ID 与闭合 Shadow DOM 钩子，重装选择器引擎、初始化脚本、受保护应用头、路由、权限和媒体仿真。
  - 观察与截图可在重连后重试一次；动作或 `evaluate()` 派发后断线报 `ACTION_MAY_HAVE_COMMITTED` 避免重复副作用；可在步骤间显式调用 `session.reconnect(timeout=10)`。
- **自定义测试 ID 属性**：站点使用 `data-qa` 等属性时，创建 `Web(test_id_attribute="data-qa")`。Agent 观察、定位、回放和原生 `page.get_by_test_id()` 均同步使用该属性，并自动写入会话缓存身份。
