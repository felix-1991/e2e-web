# e2e-web 使用参考

第一次使用可从 [README 的快速开始](../README.md#快速开始) 运行本地表单示例。可运行的集成示例见 [示例指南](../examples/README.md)。

SDK 面向浏览器中的网页和 Web 应用，要求 Python >= 3.11 和 Playwright >= 1.51。测试发现、编排和重试由调用方使用 pytest、unittest 或自己的测试框架管理。

## 环境变量与优先级

SDK 从进程环境和当前工作目录的 `.env` 读取配置。显式参数优先，其次是进程环境、`.env` 和 SDK 默认值。完整模板见 [环境变量示例](../.env.example)。

仓库的 `.gitignore` 会忽略本地 `.env` 和 `.e2e/`。`.e2e/` 可能包含浏览器登录态、缓存、步骤记录和截图。

| `.env` 配置 | 内置默认值 | 生效范围 |
| --- | --- | --- |
| `E2E_HEADLESS=false` | `true` | `Web()` 启动的本地浏览器。设为 `false` 时显示窗口。 |
| `E2E_CHROMIUM_EXECUTABLE=/path/to/chrome` | 使用 Playwright 安装的 Chromium | `Web()` 启动的本地 Chromium。 |
| `E2E_VISION=true` | `false` | `act`、`assert_`、`wait_for`、`extract` 的会话默认值。启用后，执行器的模型请求可附带页面截图。 |
| `E2E_OBSERVATION_MAX_NODES=1500` | `200` | 单次结构化观察的语义节点数上限。 |
| `E2E_OBSERVATION_MAX_BYTES=1048576` | `65536`（64 KiB） | 单次结构化观察序列化后的字节数上限。 |
| `DEEPSEEK_SUPPORTS_VISION=true` | `false` | 为确实支持图像的 DeepSeek 模型或网关声明图像能力。 |

浏览器启动选项依次采用 `Web` 显式参数、`launch_options` 中的同名选项、环境配置和默认值。`Web(executable_path="")` 可跳过环境中的 Chromium 路径。会话可用 `AgentConfig(vision=False)` 覆盖 `E2E_VISION`，单次调用仍可指定 `vision=True` 或 `vision=False`。布尔配置支持 `true` / `false`、`1` / `0`，留空使用默认值。

`.env` 只从当前工作目录加载。需要指定文件时，在创建 SDK 对象前调用 `load_env("config/test.env")`。传入 `override=True` 可覆盖已有环境变量。

## 语义断言


内置 Chat Completions/DeepSeek 适配器在 `act` 步骤（包含纯文本与 `vision=True` / `vision="on_demand"`）默认保持一段会话。首轮发送完整屏幕，后续发送 `changes`（added/changed/removed/unchanged）。节点别名在整个步骤内稳定，iframe 节点通过本轮帧表定位。`AgentConfig(stateful=False)` 可关闭。启用视觉时按策略折叠陈旧历史截图（默认保留最新 2 张，累积 3 张陈旧图时批量折叠，输入预算紧张时进一步收紧）。仅在探索断言、修复请求或无节点屏幕时回退到独立请求，下一次有状态轮次重新发送整屏。节点换序或插入列表中间时，`changes.order` 可携带当前别名顺序。截断的观察也可以发送新增和变化，但不据此推断节点已移除。增量达到整屏大小或节点变化过多时发送整屏。增量轮次只发新增动作历史。节点变更里的 `unset` 列出已消失的字段，本轮对话框和下载事件也会随屏幕发送。历史超出预算或服务商返回上下文溢出时，适配器可用当前整屏和有界历史重新开始会话，沿用已有节点别名。

`session.agent.assert_()` 接收自然语言预期和可选的 `params`，调用模型根据当前页面的结构化观察判断结果。预期可以描述可见文本、列表内容、控件是否可编辑或复选框是否勾选。启用 `vision=True` 时，支持图像的模型还可以使用页面截图。`vision="only"` 只把截图作为判定或提取的页面证据。`assert_(..., screenshot=True)` 保存证据截图，路径记在 `session.steps` 中。方法名末尾的下划线用于避开 Python 关键字 `assert`。

用 `session.agent.assert_("列表顶部和底部分别显示开始和结束标记", explore=True)` 可滚动取证。探索允许滚动、查找目标和调用显式注册的只读工具，默认最多 10 次滚动和 6 次模型调用，受会话上限约束。证据不足返回 `ASSERTION_INCONCLUSIVE`，已看到反例返回 `ASSERTION_FAILED`。探索结束时保留当前滚动位置。

模型判定不通过时抛出 `AssertionFailed`。预期状态需要等待时，用 `session.agent.wait_for()` 轮询同一条件。控件值、URL 等需要精确比较时，可以用 `session.expect()` 或 `session.verify()` 进行确定性断言。

## 确定性操作与验证

`session.page` / `session.browser` 是原生 Playwright Page，因此可直接使用 role/text/label/test-id/CSS 定位器、frame_locator、键盘鼠标、路由、cookies、storage_state、下载、弹窗和多标签页 API。明确知道某个动作会打开新标签时，可以使用 `open_popup()`。

`session.screen` 提供带步骤记录的确定性定位。定位器在调用动作、读取或断言时解析，使用当前活动页和剩余会话预算，`timeout` 以秒为单位。SDK 动作作为弹窗、下载或响应触发器时共享外层等待的截止时间。CDP 重连后可用原定位器继续读取，已经派发的动作不会因重连重复执行。用 `session.screen.tree()` 可读取主页面和已观察到的 iframe 语义树。

用 `session.set_default_timeout(8.0)` 可设置后续 SDK 浏览器操作和页面断言的默认超时。单次调用的 `timeout` 可以覆盖这个默认值，仍受剩余会话预算限制。Agent 步骤继续使用自己的 `AgentConfig` 预算。

```python
screen = session.screen
invoice = screen.get_by_role("row").filter(has_text="Invoice 42")
invoice.get_by_role("button", "Pay").click(timeout=4)
session.expect(invoice.get_by_role("status")).to_have_text("Paid")

email = screen.frame_locator("iframe#billing").get_by_label("Email")
email.fill("demo@example.test")
session.expect(email).to_have_value("demo@example.test")
```

查询支持 CSS、role、label、placeholder、text、test ID 和当前显示值。文本查询默认精确匹配，支持 `exact=False`、`re.Pattern` 和 `visible=True`。定位器可用 `filter(has=..., has_text=...)`、`or_()`、`first`、`last` 和 `nth(index)` 组合。SDK 自有会话支持显示值与已跟踪闭合 Shadow DOM；借用 Page 时可继续使用原生查询。敏感字段可通过角色、标签、测试 ID 或 CSS 定位，读取或断言其文本、当前值或属性会抛出 `POLICY_DENIED`。需要原生 Playwright `Locator` 或 `FrameLocator` 时可继续使用 `session.locator()` 和 `session.frame_locator()`。

```python
with Web() as web:
    session = web.session(name="catalog", app_identity="shop", executor=model)
    session.page.goto("https://your-app.example/catalog")
    popup = session.open_popup("点击第一条商品链接，在新标签页打开详情。", name="product")
    print(popup.page.title())
```

`open_popup()` 先监听原页面，再执行一个动作，等待新页面的 `DOMContentLoaded` 后返回会话。动作和等待共用一个超时，采用 SDK 浏览器操作的默认预算。子会话继承模型、Agent 和缓存配置，父会话关闭时一起清理。单独关闭子会话也会关闭它打开的标签页。

SDK 的 `goto()`、`reload()`、`back()`、`forward()` 和 `wait_for_url()` 共用会话的 URL 和超时边界。`goto()` 默认等待 `DOMContentLoaded`，可用 `wait_until` 选择 `commit`、`load` 或 `networkidle`。`wait_for_url(pattern, timeout=None, ignore_case=None)` 在活动标签提交匹配的 URL 后返回：字符串按 `base_url` 解析并在 URL 规范化后精确匹配（不展开 glob 通配符，`?` 始终视为查询分隔符），模式匹配请传 `re.Pattern`；等待成功后会自动确认此前的 `act` 录制。`wait_for_popup(trigger)` 等待应用从会话内打开标签并激活它，返回标签编号。`tabs()` 返回当前标签摘要，`tab(number=None)` 和 `tab_handles()` 返回稳定的 `BrowserTab` 句柄（提供 `number`、`is_active`、`is_closed`、`url()`（含首文档加载中的待定 URL）、`title()`、`activate()` 和 `close()`）。`new_tab()`、`switch_tab()`、`close_tab()` 和 `set_viewport(width, height)` 可直接操作标签和视口。

`capture_state(envelope=False)` 依赖 Playwright >= 1.51 的 `indexed_db=True`，保存 cookies、localStorage 和 IndexedDB；传 `envelope=True` 可输出版本化封套（`e2e-web-storage-state@1`）。原生快照和版本化封套都可用于 `restore_state(state)` 从快照重建上下文，或直接传给 `Web.session(..., storage_state=state)` 克隆新会话（不接受字符串文件路径）。自有的普通浏览器上下文还可以用 `reset()` 创建空白上下文，或用 `restart()` 重开会话标签并保留当前上下文存储。`fill_secret(target, secret)` 可直接填充经授权的敏感字段。

`save_state(expires_in=3600)` 返回绑定到 `app_identity` 的 `SessionState`，包含存储快照和已登记的 secret。它也可传给 `restore_state()` 或 `Web.session(storage_state=...)`。安装 `e2e-web[state]` 后，可用 `state.export(key=key)` 将快照加密为字节，再用同一个 32 字节密钥调用 `SessionState.from_bytes(data, key=key)` 导入。过期状态、认证失败或应用身份不匹配均会被拒绝。

`session.route(pattern, handler)` 注册会话级网络路由并返回幂等注销回调，`unroute(pattern)` 和 `unroute_all()` 移除用户路由（`unroute_all()` 保留受保护应用凭据头）。`pattern` 支持 glob（`*` / `**` / `?` / `\` 转义）和 `re.Pattern`。回调接收 `WebRoute`，支持 `fulfill(status=200, headers=..., content_type=..., json=..., body=..., path=...)`（`json=None` 返回 JSON `null`）、`continue_(url=..., method=..., headers=..., post_data=...)`（值为 `None` 移除对应请求头，并自动合并受保护应用配置头）、`fallback()`、`abort()` 和 `fetch()`。每条请求强制单次决策；回调未决或抛异常时自动 `abort` 并将错误锁存至下一步骤或 `session.close()`。已注册路由在 CDP 重连后自动重装。

`wait_for_response(pattern, trigger=...)` 先监听活动标签，再运行可选的同步回调，例如 `trigger=lambda: session.goto("/stream", wait_until="commit")`。匹配超时只负责等待响应头。`body()`、`text()` 和 `json()` 每次读取都使用独立预算，默认为 `AgentConfig.action_timeout`，也受会话默认超时和剩余会话时间约束。读取超时后可以再次调用，同一个响应体会继续接收。

`wait_for_downloads()` 按下载启动顺序返回 `DownloadedFile`。同名文件会使用不同路径，整批失败时清理本次已写出的文件。远程 Chromium 下载可在会话或单次下载中设置 `remote_dir` 和 `remote_read(path, suggested_filename)`，把远端文件复制到本地目录。

`session.evaluate(expression, arg=..., timeout=None)` 在页面代码运行前用字面量内建对象构造自包含 JSON 编码器，即使页面篡改 `window.JSON` 或 `Object.keys` 也能安全返回，结果自动脱敏。在 CDP 场景中，调用前先恢复连接且只派发一次，派发后断线报 `ACTION_MAY_HAVE_COMMITTED` 而不会重复执行脚本；页面异常报 `EVALUATE_FAILED`，非有限数字或循环引用报 `INVALID_ARGUMENT`。`session.read_style(target, properties)` 可直接读取元素的计算 CSS 样式而不触发可操作性等待。`session.cookies()`、`set_cookies()` 和 `clear_cookies(name=..., domain=..., path=...)` 管理上下文 Cookie。`session.on_dialog(handler)` 注册可堆叠（LIFO）的原生对话框处理器（支持 `"accept"`、`"dismiss"` 或回调）并返回幂等注销函数，未决或异常时自动 dismiss 并锁存错误。`session.environment` 提供浏览器版本与 User-Agent 诊断信息。

`base_url` 接受 HTTPS 或环回地址上的 HTTP，且不可包含凭据、查询串或片段。`headers` 和 `basic_auth=(username, password)` 配合 `base_url` 或 `credential_origins` 按来源隔离，值均支持 `Secret`（包括派生的 Basic Auth 令牌均自动脱敏）。配置 `headers` 时强制 `service_workers="block"`，并按初始请求的目标来源注入，随后的重定向沿用 Playwright 对该请求设置的请求头。`Web.session()` 还支持 `user_agent`、`locale`（BCP 47）、`timezone_id`（IANA 时区）、`color_scheme`、`reduced_motion` 和按浏览器校验的 `permissions`；显式参数与 `context_options` 或 `headers` 冲突时会显式拒绝。运行期可通过 `session.emulate_media(color_scheme=..., reduced_motion=...)` 跨全部标签页及 CDP 重连持久化媒体仿真。

也可以在同一个 `act` 中打开、切换和关闭弹窗。`observation.tabs` 给出会话内的标签编号，`active_tab` 标识当前页。`{"op":"switch_tab","tab":2}` 切换后，`session.page` 指向活动页，旧节点和截图引用失效。`{"op":"close_tab","tab":2}` 关闭活动页后通常返回打开它的标签。最后一个标签和借用的初始页受保护。`Web.attach` 只接纳附加后由本会话页面打开的标签。跨标签步骤回放前会核对当前标签、各标签的完整 URL 和打开关系。

```python
session.page.get_by_label("Email").fill("demo@example.test")
session.expect(session.page.get_by_role("status")).to_have_text("Saved")

# 整页和元素截图都会遮罩敏感字段，update=True 在连续截图稳定后写入基线。
session.expect(session.screen).to_have_screenshot("baselines/profile.png", max_diff_ratio=0.01)
session.expect(screen.get_by_role("navigation")).to_have_screenshot("baselines/nav.png", max_diff_pixels=20)

# 软断言：失败时累计而非立即中断，可用 assert_no_soft_errors() 提前检查或在 session.close() 统一抛出
session.expect_soft(session.page.get_by_role("heading")).to_have_text("Profile")
session.assert_no_soft_errors()

# 通用轮询断言：支持 to_equal / to_be_truthy / to_be_falsy / to_contain / to_match / to_satisfy 及 .not_
session.expect_poll(lambda: len(session.cookies()), timeout=5).to_equal(2)

# 已有的 pytest / unittest / Playwright 断言可通过 verify 纳入缓存验证。
session.verify(lambda: existing_assertion(), label="Saved state")
```

只有 `session.expect`（含 `to_have_screenshot`）、通过的 `session.expect_soft`、`session.expect_poll`、`session.verify`、`session.wait_for_url()` 或通过的 agent 判断会确认之前的 `act` 录制。SDK 无法自动识别在外部执行的普通 `assert`。原生 Page 调用不进入 SDK 的动作预算和步骤事件；`verify` 内的断言应使用原生 Page 或已有数据，不要重入 `session.observe()` 等 SDK 步骤。

对 `session.screen` 创建的定位器执行 `to_have_screenshot()` 时，SDK 会先滚动到目标，再以 CSS 像素裁剪视口内的部分。超出视口的旧元素基线需要用 `update=True` 重新生成。传原生 Playwright Locator 时采用原生元素截图的尺寸。

在同一个 `frame = session.screen.frame_locator("iframe")` 内，可以用 `frame.get_by_role("listitem").filter(has=frame.get_by_role("button", "保存"))` 定位包含按钮的行，也可以对同一文档内的定位器调用 `or_()`。跟踪定位器的 `wait_for()` 支持 `visible`、`hidden`、`attached` 和 `detached`，成功后确认此前的动作录制。iframe 宿主隐藏时，其内部节点仍可处于 attached 状态。

`session.screen.pause()` 可用于 Python 测试宿主的调试断点。创建会话时传入 `on_pause=lambda session: breakpoint()`，回调返回后继续执行。SDK 在回调期间暂停会话计时。省略回调时，`pause()` 直接返回。

## Agent 与模型

`AgentConfig` 设置 `timeout`、`judgment_timeout`、`action_timeout`、`max_input_tokens`、`max_actions`、`max_model_calls`、`context`、`name`、`stateful`、`on_before_action`、`on_action` 和 `vision`。`action_timeout` 为单个浏览器操作分配预算，默认 20 秒。控件在预算内未变为可操作时，该动作的失败会交还给模型。`max_input_tokens` 计入系统提示、历史、页面观察及图像。SDK 按预算裁剪页面观察并标记 `truncated`。会话还可指定总 `timeout` 和 `Cancellation`。并行测试应为各线程创建独立的宿主和会话。

在 `act` 中，连续观察长期没有新证据，或同一组动作反复回到同一画面时，SDK 会提醒模型换路线、结束步骤或报告阻塞。循环持续时返回 `STEP_NO_CONCLUSION`。

- `act(instruction, params=None, *, timeout=None, max_actions=None, max_model_calls=None, vision=None, cache_key=None, cache=None)` 返回 `ActResult(summary, actions, model_calls, cache)`。相同指令和参数可用不同的 `cache_key` 独立录制。`cache=False` 让单次调用直接执行并跳过缓存读写。
- `act_once(instruction, params=None, timeout=None, max_model_calls=None, vision=None)` 执行一个动作后返回 `ActResult`。动作成功后直接结束，适合再用 Playwright 断言验证结果。`act` 的 `max_actions` 仍表示预算上限。
- `assert_(instruction, params=None, timeout=None, vision=None, explore=False, screenshot=False)` 执行实时断言。默认判断对象格式不符时至多请求修复一次。探索模式可指定 `max_actions` 和 `max_model_calls`。
- `wait_for(instruction, params=None, timeout=None, interval=1, max_model_calls=None, vision=None)` 轮询实时判断。Playwright 先判断一次，静止的页面只在本地观察。静止页面首次变化时立即判断，持续变化时按 `interval` 限制模型调用频率。启用视觉时也比较截图。
- `extract(instruction, schema=None, timeout=None, vision=None)` 默认返回字符串，例如 `session.agent.extract("提取当前页面的主标题")`。提取结构化数据或限制文本格式时，可传 JSON Schema 或 Pydantic v2 模型类。结果须通过 schema 校验，失败时至多修复一次。提取不确认录制。

`act()` 可接收一次决策中的最多 8 个动作，依次验证目标并执行。导航、交互目标变化或动作失败时，模型根据最新页面重新决策。可用 `act(..., on_before_action=..., on_action=...)` 覆盖单次 hooks，`on_action` 在观察到动作后的页面时触发。

`judge=` 可单独配置判断模型。`ChatCompletionsExecutor` 使用兼容 HTTP messages 接口；`FunctionExecutor` 接入你已有的 Python 模型 SDK。内置 HTTP executor 对 5xx、429 和连接超时按指数退避重试，采用分块 `read1()` 并在每块前收紧 socket 超时，严格遵守总截止时间与 120 秒 stall 上限（防止慢速滴水响应越界）；provider 报上下文过长时归类为 `CONTEXT_OVERFLOW` 并触发一次收缩重试，内容审查拒答归类为 `MODEL_REFUSED`。对支持的端点会自动附加无损提示缓存提示：Anthropic / OpenRouter / Bedrock Claude 注入 `ephemeral` 缓存断点，官方 OpenAI / Azure OpenAI 注入 `prompt_cache_key` 和 `store=False`。`price_per_mtok` 支持 `(输入, 输出)` 或 `(输入, 输出, 缓存输入)` 元组按百万 token 单价估算费用，`session.total_usage` 汇总整场用量（含 `peak_prompt_tokens`、`cache_write_tokens`、`estimated_cost_usd` 及 `token_accounting`），`StepRecord.reasoning` 保留脱敏的推理摘录（最多 600 字节）：

```python
from e2e_web import FunctionExecutor

def decide(request, *, timeout):
    # 接入现有 SDK；必须遵守 timeout，并返回 JSON 字典。
    return your_model_sdk.decide(request, timeout=timeout)

executor = FunctionExecutor(decide)
```

`ChatCompletionsExecutor` 向完整的 `/chat/completions` 地址发送非流式请求，从 `choices[0].message.content` 解析 JSON 对象。API Key 留空时省略鉴权头，适用于允许匿名访问的兼容服务。服务支持 JSON 模式时，可用 `json_mode=True` 发送 `response_format={"type": "json_object"}`。

请求含 `kind`、脱敏 `instruction/params/context/observation`；act 还含历史动作、最多 8 KiB 的前序步骤摘要 `prior_steps` 与 project tools。判断/提取不接收历史摘要。返回协议、动作和目标格式在 [ALIGNMENT.md](../ALIGNMENT.md) 中：`act` 支持返回动作、`done`、`failed` 或带可选 `error_code` 的 `blocked`；`assert_` 支持 `inconclusive: true`；`extract` 支持 `{"found": false, "missing": "..."}`。SDK 负责动作校验、预算、记录与验证；executor 只决策。结构不合法的 act 响应、未知工具及工具参数错误会作为 `dispatched=False` 历史反馈，连续三次拒绝后停止；它们消耗模型调用预算，不执行动作。策略拒绝或动作执行失败仍直接停止。模型网络错误不会被当作应用断言失败。没有凭据时可配置脚本 executor 做确定性验证；会话仍使用调用方提供的 executor。

`ChatCompletionsExecutor` 和 `DeepSeekExecutor` 的内置提示要求模型在保存、发送或提交后检查当前页面证据。仍在处理时等待，结果无法判断时返回阻塞，看到明确失败并修正原因后才可重试。

点击或按键后，如果等待结束时的语义列表和标签页与动作前相同，下一轮请求带有 `action_effect`，提醒模型先核对提交结果。动作派发前如果主文档已导航或同地址重载，Agent 会拒绝使用旧观察派发元素或键盘动作，并在多动作步骤中重新观察。

### 整步执行器

将定义了 `name` 和 `run_step(context)` 的 Python 对象传给 `executor=`，即可驱动 `act()`、`act_once()` 和 `assert_()`。步骤通过 `context.observe(tree=True)` 获取新观测，通过 `context.actions` 与页面交互，也可用 `context.read(node_id, style=["display"])` 查看允许的 CSS 属性。坐标操作使用视口 CSS 像素，`hit_test(x, y)` 返回已观察的命中节点。可通过 `context.attach_turns()` 保存有限数量的脱敏模型轮次。

整步执行器继承会话缓存模式。设置 `cache = "off"` 可让每一步直接进入 `run_step()`。`name` 区分执行器，`version` 变化使现有录制需要重新生成。部分回放后，`context.replayed_prefix` 提供已执行动作和停止原因，后续操作从当前页面继续。裸坐标动作和宿主工具的写操作使用实时派发。

执行器可以提供 `model` 或 `judge` 决策适配器，供 `wait_for()` 和 `extract()` 使用。会话的 `judge=` 也可提供独立适配器。

## Web 动作与扩展工具

模型可在操作步骤或探索断言中返回 `{"action":{"op":"observe"}}`，重新读取正在变化的页面。该请求占用模型轮次，浏览器动作计数保持不变。

Agent 支持 navigate/back/forward/reload、click/double_click/right_click/long_press、fill/type/press、focus/blur、check/uncheck/select、hover/drag、scroll/wait、upload 和 fill_secret。click、double_click 和 right_click 可传 `modifiers`，如 `["Shift"]` 或 `["ControlOrMeta"]`。`long_press` 默认按住鼠标 500 毫秒，可用 `duration_ms` 指定 100 至 10000 毫秒。目标支持 role/name、text、label、placeholder、test_id、CSS，及 `nth` 和 iframe scope。role、text、label、placeholder 和 test_id 查询覆盖可读取的闭合 Shadow DOM。唯一性校验同时考虑浅层 DOM 和闭合根中的匹配。`frame` 可为单个选择器或从外到内的选择器列表，也可从观察原样复制。观察按广度优先读取最多 20 个 iframe、最深 8 层。

- `select` 支持标签字符串或单项描述符 `{"label":"North"}`、`{"value":"N"}`、`{"index":0}`。标签和组名按与观察相同的规则折叠空白。选项分组出现同名项时可用 `{"group":"South","label":"Office"}`，回放时会重新核对组名及标签。索引从 0 开始。原生 `<select multiple>` 可传数组，例如 `["North", {"value":"S"}, {"index":3}]`。数组表示完整选择，`[]` 清空选择。选择操作在动作预算内等待缺失选项出现，并在改变选择前核对全部选项。
- `focus` 和 `blur` 以 `target` 聚焦或移除指定控件的焦点。需要触发失焦校验或表单提交时，可以直接使用 `blur`。
- 原生 `popovertarget` 触发器可用 `click` 打开或关闭。观察通过 `expanded` 反馈状态，并在面板出现在观察中时通过 `controls` 关联其节点。
- `press` 和 `type` 可省略 `target` 操作当前键盘焦点。可在点击自定义组合框后输入，再用方向键和 Enter 选择。焦点输入可进入 iframe 和已跟踪的 closed Shadow DOM。省略 `target` 的 `type` 可加 `"replace":true` 替换可编辑字段。含无目标键盘动作的步骤不生成缓存录制。
- `press` 可用 `times` 连按 1 到 20 次，第一个按键使用指定目标，后续按键跟随焦点。每次按键计入动作预算，连按步骤实时执行。当前焦点内的文本选区通过 `selection` 暴露，密码、验证码及登记 Secret 的会话会隐藏选区。
- `check` / `uncheck` 对已处于目标状态的控件直接返回。需要变更时点击一次，并在动作超时内等待状态更新，适用于延迟更新状态的 ARIA 开关。如果确认不到目标状态，模型会收到可能已生效的反馈。
- `{"op":"resize_viewport","width":390,"height":720}` 将当前 Page 调整到指定尺寸。每边接受 200 到 4096 的整数 CSS 像素。后续观察返回 `viewport` 和调整后的语义树，旧截图和节点引用失效。包含视口调整的步骤实时执行。

Agent navigate 只允许有效 http/https URL 和精确的 `about:blank`，相对路径基于 `base_url` 解析。原生 `session.page.goto()` 是调用方自行管理的可信接口。自建会话的 `init_scripts=("JavaScript source", Path("init.js"))` 在创建页面之前安装到上下文，作用于后续页面、弹窗和 iframe。`session.add_init_script("config => { window.appConfig = config; }", {"locale": "zh-CN"})` 可为 JavaScript 函数传一个 JSON 参数。借用 Page 时也可以由调用方直接配置初始化脚本。

`session.app_log` 可读取所属页面最近 60 条控制台消息、未捕获异常和网络错误。每个 `StepRecord.app_log` 收录该步期间的记录，配置 `artifacts_dir` 后会随步骤写入 `steps.json`。日志在截断前脱敏，网络诊断中的 URL 仅保留来源和路径。

上传可指向文件输入框、通过 `for` 或嵌套关联该输入框的标签，或点击后打开文件选择器的控件。上传默认允许当前工作目录（项目根），拒绝隐藏路径和根外路径；`upload_roots=(...)` 可把允许范围收紧，传空 tuple 可禁止项目文件（内置 `sample:` 仍可用）。内置样本可用 `sample:photo.png`、`sample:photo.jpg`、`sample:document.pdf`、`sample:notes.txt`、`sample:table.csv`、`sample:empty.txt`，无需项目文件。`Tool(name, description, schema, handler, mutates=False)` 可注册受信任的业务工具；参数按 JSON Schema 校验。变更型工具占动作预算，回放到工具前会交接给模型。只读工具可出现在可录制步骤中。要录制上传，请在本次 `act` 或 `act_once` 的 `params` 中逐个传入文件路径。回放会在执行首个动作前核对路径和当前会话的 `upload_roots`，并在实际上传时再次解析文件。`assert_(explore=True)` 只会调用标记为只读的项目工具。

## 结构化观察、视觉与 closed shadow DOM

`Web.session()` 和 `Web.attach()` 在创建会话时自动采用 `E2E_OBSERVATION_MAX_NODES` 和 `E2E_OBSERVATION_MAX_BYTES`。节点数可设为 1 到 100000，字节数可设为 4096 到 1048576。需要单独配置某个会话时，可以传入 `observation=ObservationConfig(...)`，该对象优先于环境配置。

```python
session = web.session(name="checkout", app_identity="shop", executor=model)
observation = session.observe()
# observation: id / nodes / tree / frames / truncated / visited / url / title / viewport
# active_tab / tabs / tab_count
# nodes: id / parent_id / role / name / text / test_id / value / disabled / editable /
#        readonly / checked / indeterminate / selected / expanded / pressed /
#        focused / secure / purpose / attributes / active_descendant / scrollable /
#        input_type / placeholder / bounds / in_viewport / frame
# dialogs: 本步出现过的原生对话框 {type, message, action}
# downloads: 本步应用启动的下载 {suggested_filename, url}
```

无原生角色的可见图标可通过 `data-testid` 等属性进入观察。`parent_id` 和缩进文本树显示表格行、单元格、列表项及其他已采集的祖先关系，包括可见的 `aria-owns` 关系。子文档根节点通过 `parent_id` 关联 iframe 边界。配置了 HTTP(S) `base_url` 时，iframe 同站筛选始终以 `base_url` 对应的应用站点为基准，跳出至外部站点后不再读入外部站点的同站 iframe；未配置 `base_url` 时回退当前活动页 URL。`scrollable` 表示可滚动的轴（`x`、`y`、`xy` 或空字符串）。半选单独记录在 `indeterminate`，只读或禁用输入的 `editable` 为 false。

原生 `<dialog>` 通过 `showModal()` 打开时，观察只读取最上层模态框的活动内容和其中的 iframe。动作执行后 SDK 会按动作种类等待屏幕变化（点击、导航约 2 秒，输入约 0.4 秒），让延迟渲染的结果有机会进入下一次模型决策。

原生 `alert` / `confirm` / `prompt` / `beforeunload` 默认被 dismiss。需要确认时先返回 `{"op":"dialog","action":"accept"}`，`prompt` 可带 `text`（至多 1024 字符）。对话框出现后会列在 `observation.dialogs` 中，包含类型、消息和实际处理方式，因此「点了删除但其实被取消」不会再被当成成功。

动作失败（目标未出现、控件不可操作、引用失效）会把错误码写回模型历史并让模型改道，而不是终结整步；同一动作连续失败两次或整步失败五次才停止。`text` 是节点显示的行内文本（直接文本加内联后代），`secure` 表示密码或一次性验证码字段，`purpose` 取 `password` / `one-time-code` / `username`，`attributes` 按白名单给出 `type`、`autocomplete`、`required`、`placeholder` 与全部 `aria-*`。`controls` 列出本次观察中由控件关联的弹窗或面板节点，可用于区分多个同名选项。

Agent 优先使用 `{"by":"ref","value":"节点 id","observation":"本次 observation.id"}`。节点 id 在当前文档内稳定，动作只接受最新观察中的引用。目标脱离、隐藏或身份变化时反馈 `NODE_STALE`。Agent 可尝试一次语义重定位，要求原观察和当前页面都能唯一识别目标，并保留原有的表格行或列表项身份。录制自动转换为 role/name/test_id/frame 的语义锚点。同名控件可用唯一祖先缩小范围，例如 `{"by":"semantic","value":"button","name":"编辑","within":{"role":"row","test_id":"account-lin"}}`。观察截断或匹配仍有歧义时，引用动作不会录制。`truncated=True` 表示预算内只有部分页面证据，必要时增大预算或滚动。

原生搜索框、提交按钮和选择框提供对应的角色与名称。选择框节点提供 `multiple`，其 `options` 包含标签、索引、选中和禁用状态。每个选择框最多保留 32 项，优先保留已选项。节点的 `value` 提供表单内部值。自定义组件可通过 `active_descendant` 暴露键盘当前高亮的选项名称，通过 `multiselectable` 暴露 ARIA 多选状态。

可访问名称和 `description` 按 ARIA、原生标签、渲染内容和回退文本的优先级计算。支持自引用和隐藏引用、ARIA 元素反射、通过初始化脚本跟踪的 `ElementInternals` 默认语义、表单嵌入值及 CSS 生成文本。密码和一次性验证码的值从名称计算中省略。精确的 `by="label"` 查询按标签替代文本匹配，即使控件的名称还包含嵌入值。文本字段同时暴露 `placeholder`，供 Agent 和回放区分可访问名称相同的控件。[AccName 算法](https://www.w3.org/TR/accname-1.2/)

内置 HTTP 适配器的每个请求都带有当前预算内的紧凑节点表及本次观察中的对话框、下载和 iframe 信息。同一步内复用节点短编号，便于将动作历史对应到当前控件。

`agent.act(..., vision=True)` 随模型调用附上截图。`vision="on_demand"` 先发语义观察，模型可返回 `{"action":{"op":"screenshot"}}`，此后的请求附上当前截图（若页面无交互节点，`on_demand` 首轮也会自动附图）。截图请求占用一次模型调用预算，浏览器动作计数保持不变。坐标动作包括 `click_at`、`double_click_at`、`right_click_at`、`long_press_at`、`hover_at`、`drag_at`、`swipe_at`、`type_at`、`press_at` 和 `select_at`（`long_press_at`、`drag_at` 和 `swipe_at` 支持可选 `duration_ms`）。`press_at` 的 `value` 是按键，`select_at` 的 `value` 是原生选择框的可见选项标签。`type_at` 可用 `replace:true` 替换可编辑字段或自定义可聚焦键盘控件。截图参数必须匹配当前 `visual.id`。SDK 截图后按长边 768 降采样，坐标是图像像素。执行前按 `visual.scale` 映射回视口，并检查 URL、范围和像素变化。SDK 创建的浏览器会话在语义观察超时时可向模型提供遮罩截图和 `tree_unavailable` 标记。已登记 Secret 时禁用 vision。

坐标回放要求启用视觉。步骤中的点击、悬停和拖拽都有唯一的元素锚点，且步骤结果可通过语义、路由或标签页变化确认时，可以按控件边界框内的相对位置回放。拖拽会核对两个端点。回放时如果新落点被遮挡、移出视口或命中另一控件，会在派发前停止。纯像素交互、坐标键盘和选择动作及缺少可确认语义结果的步骤继续核对逐动作截图和最终画面。

`scroll_to(target)` 把已知节点滚入视口。带 `target` 的 `scroll` 从节点的实际命中点向上找可滚动祖先并滚动，选中外层 wrapper 也能生效；容器及其祖先都不能滚动时返回 `ACTION_FAILED`。`scroll_find(target,direction,steps,container?)` 支持上下左右，在动作截止时间内最多滚动 800 次。到达边缘时会短暂等待列表追加。搜索目标使用可重定位描述符，可选的 `container` 可以使用当前 ref，搜索只匹配同一 iframe 内该容器的后代。容器参数省略时使用页面滚轮。搜索产生可验证的终态变化且后续断言通过时可以录制；回放会重新定位容器，再按原方向和步数上限搜索。仅改变滚动位置的单步搜索没有语义终态差异。

Chromium 通过 DevTools 读取 `<template shadowrootmode="closed">` 及已经创建的闭合根，包括 `Web.attach()` 借用的页面和同站 iframe。Agent 可用 ref、semantic、精确角色名称、标签或测试 ID 操作其中的控件。闭合根内 iframe 的 `frame` 路径可原样传回动作。语义定位时，iframe 导航到站外会返回 `NODE_STALE`。SDK 自建 Context 的截图会遮罩闭合根中的密码和验证码字段。借用页面发现闭合根内有敏感字段时，SDK 会拒绝截图。

Firefox 和 WebKit 可通过初始化脚本跟踪 `attachShadow()` 创建的动态闭合根。对借用页面，可在导航前安装跟踪。

```python
from e2e_web.semantics import SEMANTIC_INIT
page.add_init_script(script=SEMANTIC_INIT)
page.goto(APP_URL)
with Web.attach(page, name="borrowed", app_identity="shop", executor=model) as session:
    session.agent.act("操作组件内的控件")
```

名称和描述各保留最多 512 个字符。可访问名称的上游样例核对结果及浏览器边界见 [ALIGNMENT.md](../ALIGNMENT.md)。

## DeepSeek 模型配置

DeepSeek 官方 [API 快速开始](https://api-docs.deepseek.com/)和[视觉说明](https://api-docs.deepseek.com/guides/vision/)使用 `deepseek-flash`，该模型支持图像输入。JSON 响应配置见 [DeepSeek JSON 输出文档](https://api-docs.deepseek.com/guides/json_mode/)。模型名称以服务商提供的 ID 为准，自部署服务也可通过通用 ChatCompletionsExecutor 接入。

```bash
export DEEPSEEK_API_KEY='你的 API Key'
export DEEPSEEK_MODEL='deepseek-flash'
```

```python
from e2e_web import AgentConfig, DeepSeekExecutor, Web

model = DeepSeekExecutor(request_options={"max_tokens": 4096})
with Web() as web:
    with web.session(name="search", app_identity="my-app", executor=model,
                     agent=AgentConfig(timeout=120, judgment_timeout=60)) as session:
        session.page.goto("http://localhost:3000")
        session.agent.act("搜索 Python 文档")
        session.agent.assert_("显示相关搜索结果")
```

`DeepSeekExecutor` 默认开启 JSON 输出并关闭 thinking。模型名和 API Key 来自构造参数或环境配置。确认模型能接收图像后，可在 `.env` 同时设置 `DEEPSEEK_SUPPORTS_VISION=true` 和 `E2E_VISION=true` 来发送截图。模型 HTTP timeout 与 Agent 的步骤 deadline 分别配置，实际请求取 HTTP 上限与步骤剩余时间的较小值。默认判断复用 executor，也可通过 `judge=model2` 单独配置。

通用兼容服务使用 `ChatCompletionsExecutor(endpoint="https://你的网关/v1/chat/completions", model="服务商模型名", api_key=..., json_mode=True, request_options={"max_tokens":4096})`；endpoint 是完整路径。`request_options` 可传供应商参数，但不能覆盖 model/messages/stream。SDK 默认加载当前工作目录的 `.env`。可运行示例与环境变量清单见 [examples/deepseek_example.py](../examples/deepseek_example.py) 和 [examples/deepseek.env.example](../examples/deepseek.env.example)。

支持 Chat Completions 函数调用的模型可用 `DeepSeekExecutor(native_tools=True)` 或 `ChatCompletionsExecutor(..., native_tools=True)`。SDK 按步骤提供动作、结束、失败、阻塞、判断或提取函数；普通 `act` 轮次允许一次响应批量调用最多 8 个 `web_action`，结论、单动作及判断/提取接受单个函数调用。动作权限、参数校验、缓存和预算遵循原有 Agent 协议。开启时由 SDK 管理工具选项及响应格式；如果供应商返回 400 不支持 `tool_choice="required"`，适配器会自动降级为 `"auto"`。DeepSeek thinking 使用自动工具选择，后续轮次回传供应商要求的推理消息。[DeepSeek 函数调用文档](https://api-docs.deepseek.com/guides/tool_calls/)

使用 DeepSeek API 在公开站点验证了 Python 官网导航、Python 文档搜索、PyPI 发行历史、公开下拉框和视觉坐标点击。可通过 `--env-file` 指定现有配置并用脚本复跑，报告默认写入本地 `.e2e/live/`。[在线验证脚本](../scripts/live_web_validation.py)

内置 HTTP 适配器可通过 `max_input_tokens=64000` 设置单次请求的输入预算，默认不设置。`AgentConfig(max_input_tokens=...)` 可设置会话级输入预算。使用内置浏览器和 HTTP 适配器时，两个预算同时配置则取较小值。SDK 按文本的 UTF-8 字节数和截图的 28×28 像素块估算，实际 token 用量以供应商返回值为准。超出预算时优先保留焦点、视口内控件及其祖先节点，按原观察顺序输出并设置 `truncated`。指令、历史和图片等内容占满预算时，SDK 在调用服务前抛出 `STEP_BUDGET_EXHAUSTED`。provider 返回上下文过长时归类为 `CONTEXT_OVERFLOW`，先收缩历史与节点再重试一次。

## Secret、动态参数与隐私

```python
from e2e_web import Secret, Unique

session.agent.act("填写凭据", {
    "password": Secret("password", os.environ["TEST_PASSWORD"]),
})
session.agent.act("创建记录", {"name": Unique(run_specific_name)})
```

Secret 向 executor 仅暴露名字和用途，通过 `fill_secret` 在执行边界解析。填充前检查目标可编辑且启用；`Secret(..., purpose="password")` 只允许密码输入框。默认 `purpose="credential"` 是通用敏感值，不按名字推断用途。每次 `act` 都需要在本次参数中传入对应的 `Secret` 对象才能填入其值。缓存重放也重新授权；自定义 Engine 必须实现 `fill_secret(descriptor, secret, timeout=...)` 并执行相同检查，否则拒绝填充。已注册值从观察、历史、错误和 SDK 步骤文件中脱敏；缓存只保存 secret 名称。创建会话时还可通过 `secrets=(...)` 提前登记页面已有敏感值。Secret 值至少 6 个字符。存在已登记值时，截图和视觉需要引擎提供遮罩能力。自有 Playwright 会话遮罩密码框、一次性验证码框和 SDK 填过敏感值的字段。应用在字段外显示的内容仍会出现在像素中。

Unique 将本次字符串替换为参数位置的模板槽，使新值复用录制。重叠或重复的 Unique 值拒绝使用。请使用完整且足够独特的值，避免与页面无关文本发生子串碰撞。

这不是第三方 Python 代码沙箱。自定义工具、executor、直接 Page API、storage_state 和 Playwright 原生 trace/video 由宿主管理，不受 SDK 脱敏机制保护。未登记的敏感信息也不会自动识别。

## 缓存、CI 和证据

- 本地默认 read-write；`CI=true` 且未明确指定 mode 时 read-only。支持 `off`、`read-only`、`read-write`；strict 强制只读。
- 默认 `.e2e/cache` 相对当前工作目录；通过 `CacheConfig(directory=...)` 改变。SDK 不读取 CLI 或 Node 配置文件。测试重试时传 `CacheConfig(attempt=1)`：该次尝试不读取上次的录制（那份录制刚刚失败过），只重新录制。
- key 含 project、会话 name、app_identity、引擎协议、agent、脱敏上下文、指令、模板参数和同签名出现序号；非 Chromium 浏览器（`firefox` / `webkit`）会自动写入 `browser` 维度实现跨浏览器缓存隔离，自定义 `test_id_attribute` 也会进入身份；secret 明文不进 key。
- 新录制先暂存；后续通过的实时验证确认后，session.close 才保存。未确认条目在读写模式下删除。提取与 act 自己的 done 都不算确认。先前已验证的录制不因后续独立失败被丢弃。
- Playwright Agent 对 `autocomplete="one-time-code"` 字段执行 `fill`、`type` 或 `press` 时会遮蔽字段值、动作回调和动作历史，包含跟随焦点的键盘操作。回放执行已确认的前缀后，验证码由当前运行填入，严格模式也接受显式的运行时缺口。如果普通录制的目标后来变成验证码字段，回放会在写入该字段前拒绝旧值。调用方可用 `Secret` 传入敏感参数。
- 重放检查主页面起止时的来源和路由，并在每个录制动作前核对来源和预期路由。定位或派发期间检查文档版本，包括作用于 iframe 的动作和同 URL 重载。来源由协议、主机和有效端口决定。Playwright 的导航动作也核对解析后的目的地来源。录制路径相对地址时会保存当次解析出的目标路径。跨路由后继续操作的步骤，录制和回放都以到达目标页面时的观察为基准，核对随后发生的变化。
- Playwright 在下一步实时决策或回放派发前，对上一动作的页面变化做有界等待。点击等动作还会复查语义观察是否稳定，普通填值以第一次语义变化为准。等待计入当前步骤的超时预算。
- 终态校验通过语义行的出现和消失数量验证变化，并检测主页面和已观察 iframe 新增的非预期告警。复合控件的选项和状态会按所在的具名控件及表格行或列表项校验。无关页面文本可随运行变化。
- 普通模式遇到过期目标、来源或终态时会交接给模型，已执行的动作出现在历史中，具体失配原因记录在 `StepRecord.cache["detail"]`。`end-mismatch` 交接若模型无需执行修复动作即确认完成，会自动刷新终态锚点与 `end_wait_ms` 实现自愈；若模型执行了修复动作则淘汰陈旧条目，并在读写模式下将已验证前缀和续跑动作合并为新记录，随后由断言确认。严格模式对过期记录返回 `REPLAY_STALE`，遇到合法的 `gap` 会继续交给模型。
- 新录制的 ref 可以识别 test id 中的 UUID、长十六进制片段和时间戳。录制时先确认同角色、名称和容器内的标识形状唯一。回放优先使用精确 test id，精确值消失后才尝试同形状的唯一目标。旧录制沿用精确匹配。
- 通过 ref 录制的具名控件可在原 test id 消失后按唯一语义身份回放。录制时独立检查过其语义是否唯一，回放时再次确认。保留的精确标识优先。
- Playwright 缓存 policy 为 27，自定义引擎为 9。请在读写模式下重新运行并验证用例，生成新录制后再用于严格模式。strict 会检测可枚举存储中同一步骤的旧 key。自定义 store 可提供 `entries()` 供扫描。
- 录制节点引用时会保留可唯一识别的行、列表项或具名表单组。多动作 `act` 仅看到输入回显时跳过录制。单动作 `act_once` 可用控件自身的值或状态变化作为证据。
- 支持自定义 `CacheStore`。本地文件上限 1 MiB，校验后使用，0600 原子写入。Python 缓存使用独立格式，不兼容 Node 的 trace-1 文件。
- 指定 `artifacts_dir` 时关闭会话写 `steps.json`。`session.steps` 和 `on_step` 可接你自己的报告/日志系统。`session.screenshot(path)` 按需截图。

设置 `artifacts_dir` 会生成含观察、模型、浏览器动作和策略事件的 `steps.json`，并在确定性导航、标签与状态步骤（`goto`、`reload`、`back`、`forward`、`new_tab`、`switch_tab`、`close_tab`、`fill_secret`、`restore_state`、`reset`、`restart`）成功后自动记录不替换模型引用的 `trace_screen` 语义快照。同时设置 `trace_models=True` 会保存 DevTools 格式的 `ai-trace.json`，脱敏文本并省略二进制截图。

支持 Playwright `Page.screencast` 的环境可在创建会话时配置 `Web.session(..., video="on"|"retain-on-failure", video_size=(w, h), video_quality=0..100, video_dir=...)`，或随时调用 `start_video(directory=..., retain_on_failure=False, size=(w, h), quality=0..100)` 录制活动页面。远程浏览器可通过 `session.attach_provider_video(stop_recording, retain_on_failure=False)`（或 `ProviderVideo`）接入供应商原生整场录屏。`stop_video()` 返回 `VideoSegment(path, started_at, url=None)` 元组（支持本地 WebM 分段路径或远端视频链接）。设置 `retain_on_failure=True`（或 `video="retain-on-failure"`）后，会话正常完成时会删除本地分段文件。视频没有字段遮罩，注册 Secret 前应先停止视频。

CI 可 checkout 已提交录制或恢复共享文件，再使用 `CacheConfig(strict=True)`；预热任务显式 read-write。缓存目录应与 steps、视频等证据分开。模型判断始终实时执行，因此缓存不是“零模型费用”。

## 结构化错误与生命周期

捕获 `E2EError` 并检查 `.code`。断言异常 `AssertionFailed` 同时属于 `AssertionError`，超时异常 `StepTimeout` 同时属于 `TimeoutError`。常见代码包括 `MODEL_UNAVAILABLE`、`MODEL_PROVIDER_FAILED`、`MODEL_OUTPUT_INVALID`、`MODEL_REFUSED`、`CONTEXT_OVERFLOW`、`ASSERTION_FAILED`、`ASSERTION_INCONCLUSIVE`、`STEP_TIMEOUT`、`STEP_BUDGET_EXHAUSTED`、`STEP_NO_CONCLUSION`、`POLICY_DENIED`、`EVALUATE_FAILED`、`ACTION_MAY_HAVE_COMMITTED`、`BROWSER_CONNECTION_FAILED`、`UNSUPPORTED_CAPABILITY`、`REPLAY_STALE`、`CANCELLED`、`SESSION_CLOSED` 和 `CONCURRENT_OPERATION`。

同步回调与取消是协作式的。SDK 会在操作前后检查截止时间，并向支持 timeout 的 Playwright 操作和内置 HTTP 请求传入剩余时间。`session.close()` 幂等，资源清理即使证据写入失败也会执行。

### 托管 Chromium 与测试 ID

`Web()` 可配置 `launch_timeout`（本地启动超时，秒）、`connect_timeout`（CDP 建连超时，秒）以及显式 `chromium_sandbox` 开关。`Web(provider=lease)` 接受无参数的同步上下文管理器工厂，进入管理器时可返回 CDP 地址、`(endpoint, headers)` 元组或 `BrowserLease(endpoint, headers=..., reconnect_endpoint=..., persistent=False, id=None)`，退出时释放租约。默认 `provider_scope="host"`，同一宿主的会话共享租约并各用独立的浏览器上下文。使用 `provider_scope="session"` 时，每次 `web.session()` 单独取得租约，支持按租约绑定独立默认持久上下文及其专属 `reconnect_endpoint` 与握手头，关闭会话或创建失败时立即释放。已有固定地址或动态解析器可使用 `Web(cdp_url=...)`（支持字符串或接收超时秒数的可调用 resolver）。`cdp_headers` 只传给 CDP 握手，可用于需要认证的网关。

`Web(cdp_url=endpoint, reconnect_endpoint=endpoint)` 或 `BrowserLease(..., persistent=True)` 可使用专用 Chromium 默认上下文。也可给 `reconnect_endpoint` 传接收剩余秒数并返回 CDP 地址、`(endpoint, headers)` 或 `BrowserLease` 的同步函数。此模式使用浏览器提供方配置，每个专用上下文只接收一个会话。断线时 SDK 会在观察、截图及 Agent 动作边界尝试重连，核对原上下文、初始页和活动标签页的 CDP ID，校验所有附着帧的闭合 Shadow DOM 跟踪钩子，并在恢复后重新安装 `e2e_private` 选择器引擎、初始化脚本、受保护应用头、用户路由、权限和媒体仿真。已跟踪标签页保留编号，节点引用、截图和原生 Playwright `Page` 对象需重新取得。独立弹窗会话需先关闭。

观察和截图可以在验证连接后重试一次。Agent 在派发前发现断线时会重新观察并作出决策。动作派发后发生断线时（以及 `evaluate()` 派发后断线时），SDK 会报告 `ACTION_MAY_HAVE_COMMITTED` 避免重复执行副作用，Agent 随即读取当前结果。`act_once` 和严格回放会在结果不明时返回错误。原生 Playwright 调用由宿主控制，仍可在步骤间显式调用 `session.reconnect(timeout=10)`。

本地 Chromium 在 macOS 和 Windows 默认启用浏览器沙箱，Linux 沿用 Playwright 的默认关闭设置。宿主可通过 `Web(chromium_sandbox=True)` 或 `launch_options={"chromium_sandbox": True}` 显式设置。

站点用 `data-qa` 标记控件时，创建 `Web(test_id_attribute="data-qa")`。Agent 在观察、定位和回放中使用宿主配置的属性，保留属性值中的空白及标点。`Web` 启动时也会设置 Playwright 原生 `page.get_by_test_id()` 使用的进程级属性。自定义属性进入会话缓存身份。
