# 与 Node.js e2e 的核心能力对照

本文对照上游 e2e 的 Node.js 实现，记录本 SDK 在同步 Web 自动化中的对应能力与差异。 [上游 e2e 项目](https://github.com/e2e-inc/e2e)

## 2026-12-08 第八轮全量源码级 Web 差异比对与深度补齐（`3e7d19de`）

对同级 `../e2e`（提交 `3e7d19de`）的非云端 Web 与 Core 源码按 5 大领域（生命周期/网络、语义/观察/Shadow DOM、定位/动作/断言/视觉基线、Agent/模型/工具/密钥、缓存/回放/探索）开展全量源码级逐行比对，排除云端浏览器租约与平台层（见 [AGENTS.md](AGENTS.md)），并按 Pythonic 与模块化约束（单模块 ≤ 480 行、单函数 ≤ 65 行）补齐全部识别出的细节差异：

| 领域 | 关键差距项与补齐实现 |
| --- | --- |
| 错误、按键、URL、配置与预检 | `errors.py` 新增 `ErrorCategory`、`category`/`retryable` 分类元数据与 `AssertionFailed.screenshot`；`keys.py` 拒绝 `"++"`；`protected_app.py` 识别 `*.localhost` 回环子域；`url_policy.py` 无 `base_url` 解析相对路径抛出 `APP_URL_REQUIRED`；`sdk_config.py`/`sdk_connection.py` 启动本地浏览器传入 `handle_sigint=False, handle_sigterm=False` 并允许持久 CDP 配置 `viewport`；`session_state.py` 应用不匹配改抛 `SESSION_MISMATCH`；`doctor.py` 严格校验 headless shell 与 `PLAYWRIGHT_BROWSERS_PATH`。 |
| 浏览器生命周期、标签页、网络与视频 | `session_browser.py`/`browser_actions.py` 导航默认 `wait_until="load"`；`browser_state.py` `emulate_media()` 覆盖全部已开页且 `wait_for_url` 不屏蔽应用触发导航日志；`routes.py` `WebRoute.fetch()` 继承会话超时并映射 `StepTimeout`；`tabs.py`/`browser_events.py` 修复自关闭标签页视口/录屏迁移与借用页面 dialog 归属，并避免 CDP 断连 `close` 误清标签表；`video.py` 无 viewport 时实测窗口尺寸并保留已写分段；`cdp.py` 区分选择器注册超时。 |
| 语义树、可访问名称、观察与闭影 | `accname.js` 支持 `<svg role="presentation"><title>` 命名、PUA 图标回退 `title` 与受限 `nativeLabel`；`semantic.js` 修复逆序 DFS 为文档前序、拆分 `renderedVisible`/`visible`、修正 `display: contents` 与 `content-visibility: hidden` 自身可见性、`attributes.href` 完整脱敏、`<details open>` 展开态、选项上限 60 与原子 staged 引用提交；`browser_vision.py`/`shadow.py` 补齐像素回退留存、10s 截图上限与非 Chromium 借用页闭影遮罩 fail-closed。 |
| 定位、动作、断言与视觉对比 | `expectations.py` 修复 `_playwright_matcher` 秒/毫秒换算并补 `max_diff_pixel_ratio` 别名；`locator_expectations.py`/`locator_reads.py`/`page_expectations.py`/`value_expectations.py`/`poll_samples.py` 修正 Shadow 宿主焦点、option/treeitem 勾选、`<option>`/`contenteditable` 读值、标题与类名空白归一、首读超时透传及 `expect_poll` 默认超时；`browser_events.py` 滚轮命中检测穿透闭影 `<slot>` 平坦树；新增 `pixelmatch.py` 实现全格式 PNG 解码与 YIQ + 抗锯齿感知对比。 |
| Agent、整步执行器、工具、密钥与模型 | `_redact.py` 新增双层 JSON 转义解码与 `StreamRedactor`；`session_runtime.py` 支持密钥轮换保留旧值脱敏、放宽 `Unique` 重叠；`tools.py`/`agent_dispatch.py` 校验 `RESERVED_TOOL_NAMES` 并禁止 mutating 工具调用 `observe()`/`read_style()`；`model_errors.py`/`models.py`/`model_stateful.py`/`model_prompts.py` 补齐客户端头、JSON 围栏剥离、5 次传输重试、强制 `tool_choice` 静默降级、Anthropic 压缩后 `reasoning_content` 清理及递归根 `$ref: "#"` 提升；拆出 `executor_budgets.py`，为 `StepExecutor` 补齐 `hard_stop` 防绕过、断言只读滚动与 `allowed_secrets=set()`。 |
| 缓存、重放与自主探索 | `cache.py`/`cache_delta.py`/`cache_anchors.py`/`cache_validation.py` 收紧月份正则、保留安全节点锚点、限定裸数字豁免至 `ALERT_ROLES`、取消 `fold_scroll` 20 次上限并在严格模式上报精确失败细节；新增 `explore_plan.py`，升级 `explore_state.py`/`explore_change.py`/`explore.py` 支持 `OpenedStep`、`skipped`/`exhausted`、`consecutive_failures()`、`-U3` 真实 diff 与 `<change>` 防注入围栏、密钥脱敏、`cache=False`、`CANCELLED` 重抛及规划失败兜底恢复。 |

**本轮验证结果：**
- 静态检查（103 个 `src/e2e_web/*.py`）：**0 文件超 480 行，0 函数超 65 行，0 未定义符号**；`node --check src/e2e_web/semantic.js && node --check src/e2e_web/accname.js` 与 `git diff --check` 全部通过。
- 单元测试（`.venv/bin/pytest -q -m "not browser"`，含新增 `tests/test_web_parity_round8_unit.py`）：**325 passed, 2 skipped, 0 failed**。
- 全量真实 Chromium/CDP 回归（`E2E_WEB_BROWSER_TESTS=1 .venv/bin/pytest -q`，含新增 `tests/test_web_parity_round8_browser.py`）：**582 passed, 1 skipped, 0 failed**。

## 2026-12-08 本地 Web 与通用 CDP 全量对照（`3e7d19de`）

以同级 `../e2e` 的提交 `3e7d19de` 和 Python 当前工作树为基线。盘点上游 49 个 Web 源文件、159 个 Core 源文件、17 个断言及探索源文件，以及 Web 的 46 个集成和 38 个单元测试文件。范围采用 [AGENTS.md](AGENTS.md) 的本地 Playwright 与通用 CDP 约定。

| 能力 | 上游入口与 Python 对应实现 | 差距与处理 |
| --- | --- | --- |
| 生命周期、状态与预检 | `browser-connection.ts`、`attempt-session.ts`、`cdp-recovery.ts`、`surface.ts`、`install.ts` 和 Core 的 `launch.ts`、`state.ts` 对应 `sdk*`、`cdp.py`、`session_state.py`、`storage_state.py`、`doctor.py` | 已有本地会话、借用页、自定义 CDP、权限和状态快照。补齐 CDP 重连时 Shadow DOM 校验的截止时间。 |
| 标签页、弹窗与视频 | `attempt-session.ts`、`browser.ts`、`video.ts` 对应 `tabs.py`、`browser_state.py`、`session_browser.py`、`video.py` | 标签句柄在 CDP 重连后仍指向同一目标，重置后失效。关闭中间父标签时保留可用的打开者链。活动标签关闭时允许幂等读取在接替标签重试。视频分段序号独立于成功写入的分段数。 |
| 导航、网络与配置 | `browser.ts`、`route-pattern.ts`、`route-options.ts`、`protected-app.ts`、`downloads.ts`、`dialogs.ts`、`permissions.ts`、`media.ts`、`init-scripts.ts` 对应 `url_policy.py`、`browser_network.py`、`routes.py`、`session_media.py`、`protected_app.py` | 已有路由、响应体读取、下载、对话框与上下文配置。导航、URL 断言和认证来源统一使用浏览器形式的地址。缓存导航保留空查询和空片段分隔符。 |
| 定位、输入与断言 | `locators.ts`、`actions.ts`、`selector-engines.ts`、Core 的 `locator/`、`internal/time.ts` 和 `e2e/src/expect/` 对应 `web_screen.py`、`web_locator.py`、`browser_controls.py`、`*expectations.py`、`poll_samples.py` | 已有 iframe、开放和闭合 Shadow DOM、组合定位器、各类输入和视觉断言。修复否定断言的计时器晚唤醒引起的二次超时误报。 |
| 语义、观察与诊断 | `observe.ts`、`observation*.ts`、`read-node.ts`、`in-page/read-semantics.ts`、`frame-document.ts`、`closed-shadow.ts`、`modal-dialogs.ts`、`app-log.ts`、`trace-feed.ts` 对应 `browser_observation.py`、`semantic.js`、`accname.js`、`shadow.py`、`app_log.py` | 折叠的原生下拉框提供带父节点和选中状态的选项，沿用文本视图中的选项列表。保留名称计算中的空白贡献，修复空白引用和块级子代错误触发标题回退。 |
| Agent、模型、工具、缓存与探索 | Core 的 `agent/`、`cache/`、`config/` 与 `e2e/src/explore/` 对应 `agent*`、`model*`、`step_executor.py`、`tools.py`、`cache*`、`explore*` | 已有模型决策和整步执行、预算、工具上下文、终态锚点、运行时值交接、显式缓存键、严格重放和探索。整步执行器的裸坐标和宿主工具仍走实时派发。 |

在同一个 Chromium 对比 26 个共享页面中的 334 个上游树节点及 234 个 axe 目标。补齐了 4 个缺失的选项节点和 2 处名称回退。样本余差集中在结构角色、`summary` 的展开状态、`inert` 文本和无 alt 的图像提交按钮。Chromium 原生可访问性树确认了 `inert` 内容的排除以及图像提交按钮的默认名称。另用 Node 的 `URL` 校验 50 个本地地址用例，序列化结果一致。

Python 侧采用秒制超时、显式会话、独立状态封套及缓存格式。视觉比较沿用通道容差，生成基线要求两个连续样本像素一致。共享样本验证覆盖 Chromium。上游完整 Vitest 需要 Node workspace 依赖，Firefox、WebKit 和真实模型端点需要对应运行环境。

- Chromium/CDP 全量回归通过 571 项，包含加密状态。全量启动后补充了两个空用户信息拒绝用例。最终工作树的非浏览器基线通过 317 项、跳过 2 项，URL、站点隔离和页面断言的 Chromium 定向复测通过 3 项。
- 静态检查覆盖 100 个 Python 模块，最大模块 474 行，最长函数 65 行，未发现未定义符号。两段浏览器脚本的语法检查与 `git diff --check` 通过。

## 2026-12-07 同级仓库 Web 全量复核与补齐（`3e7d19de`）

以当前工作树已有实现为基线，盘点同级仓库的 49 个 Web 源文件、159 个 Core 源文件和 17 个断言与探索源文件。对照公开接口、46 个 Web 集成测试文件和 38 个 Web 单元测试文件，沿调用链核查本地 Playwright 与通用 CDP 的行为。云端浏览器、商业租约和供应商视频扩展按 `AGENTS.md` 跳过。Node 测试宿主、CLI、移动端和 MCP 调试服务也超出同步 Web SDK 的职责。

| 范围 | 对照结果 |
| --- | --- |
| 浏览器与会话 | 本地生命周期、CDP 连接与恢复、浏览器预检、权限、媒体、初始化脚本和应用绑定存储快照已有对应实现。新增 `WebSession.set_default_timeout()` 和 `platform`，标签标题读取进入会话超时与错误边界。 |
| 导航、网络和事件 | 已有活动标签、弹窗、路由决策锁存、下载、对话框、Cookie 和按来源配置的请求头。URL 等待和断言补齐编码路径、国际域名、相对路径里的重复斜杠与空查询或片段分隔符。流式响应读取超时后可继续读取同一个响应体。 |
| 定位、手势与输入 | CSS、角色与文本、iframe、开放及闭合 Shadow DOM、组合定位器和动作已有对应实现。补齐表单句柄、坐标命中、焦点和键盘派发的剩余预算。点击后的状态读超时时返回派发结果不确定的错误码。定位等待和匹配断言从首读起按 20、50 毫秒和后续 100 毫秒周期调度。 |
| 观察与证据 | 有界语义观察、帧与节点追踪、日志、视频和遮罩已有对应实现。主文档语义读取增加 15 秒上限，截图导航重试允许延迟到达的文档变更事件。SDK 定位器的截图断言先滚动到目标，再裁剪视口内的区域。基线生成要求连续样本像素稳定，比较支持 RGB 与 RGBA 等价图像。 |
| Agent、缓存、验证与探索 | 模型决策、整步执行器、工具上下文、缓存锚点、运行时缺口、证据验证和探索已有对应实现。新增 `act(cache_key=...)` 和 `act(cache=False)`，使用独立的签名及出现序号。无显式键的录制继续读取原 key。 |

在同一 Chromium 运行两端语义读取器，对照 26 个共享页面里的 334 个上游树节点，以及 234 个 axe 角色或名称目标。修复了无效 `tabindex` 令展示性角色变成标题的问题。剩余样本差异包含 Python 保留的结构标签、原生 `select` 的选项投影、`inert` 文本、原生图像提交按钮默认名称，以及标题和空白引用的名称回退。

Python 同步契约保留正数秒制超时、每会话 Agent 配置、Python 缓存与报告格式，以及基于通道容差和差异像素上限的比较规则。URL 比较覆盖常见浏览器序列化规则，站点识别沿用后缀近似。此轮运行覆盖 Chromium/CDP 和共享语义样本。完整上游 Vitest、Firefox、WebKit 和真实模型端点仍待独立验证。

- 常规非浏览器基线通过 305 项，跳过加密状态和 unittest 浏览器用例。加载本机已有的 `cryptography 44.0.3` 后通过 306 项。
- 最终工作树的 Chromium/CDP 全量套件通过 556 项，包含加密状态测试。
- 100 个 Python 模块均符合行数限制。最大模块 471 行，最大函数 65 行。未定义符号检查和 `git diff --check` 均通过。

## 2026-12-07 同级仓库 Web 契约复核（`3e7d19de`）

以同级 `../e2e` 的 49 个 Web 源文件、159 个 Core 源文件、8 个断言和 9 个探索源码为盘点范围，按公开入口追踪同步 Web 调用链。上游 Web 测试定义包含 46 个集成测试文件及 38 个单测文件。Python 侧以本地未提交的已有对齐实现为起点。范围为本地 Playwright 和通用 CDP。云端浏览器、商业租约、Node 测试宿主、移动端和 MCP 调试服务按仓库规则跳过。

| 能力 | 上游与 Python 对应关系 | 本轮结论 |
| --- | --- | --- |
| 浏览器生命周期与状态 | `web/src/{browser-connection,surface,attempt-session,cdp-recovery}.ts`、`core/src/core/state.ts` 对应 `sdk*`、`cdp.py`、`tabs.py`、`storage_state.py` | 本地会话、借用页、通用 CDP 与持久重连路径已具备。状态读取纳入步骤超时。新增绑定 `app_identity` 的 `SessionState`，支持过期检查、AES-256-GCM 导入导出、预置新上下文与当前上下文恢复。保留 Playwright 原始状态和现有版本化封套。加密使用 Python 独立封套。 |
| 导航、网络、事件与页面配置 | `web/src/{browser,routes,route-options,dialogs,downloads,init-scripts,permissions,media,protected-app}.ts` 对应 `session_browser.py`、`browser_network.py`、`routes.py`、`session_media.py`、`protected_app.py` | 已有标签与弹窗、活动页响应等待、路由和对话框错误锁存、下载、媒体、权限及受保护应用的上下文配置。回归验证配置脚本顺序与 iframe、弹窗继承。无效 UTF-8 初始化脚本使用 SDK 错误报告。 |
| 定位、输入与断言 | `web/src/{locators,actions,read-node,support}.ts`、`core/src/locator/`、`e2e/src/expect/` 对应 `web_screen.py`、`web_locator.py`、`browser_controls.py`、`*expectations.py` | 修复启用、禁用和勾选状态读取等待延迟节点时传错轮询参数。直接键鼠、多段手势及闭合 Shadow DOM 句柄读取继承剩余时间。输入派发超时归类为 `ACTION_MAY_HAVE_COMMITTED`，避免依据超时重复派发。 |
| 观察、截图与证据 | `web/src/{observation,observation-capture,frame-document,closed-shadow,observe,screenshot-caret,app-log,trace-feed,video}.ts` 对应 `browser_observation.py`、`browser_vision.py`、`semantics.py`、`shadow.py`、`app_log.py`、`trace_feed.py`、`video.py` | iframe 枚举和文档读取、CDP Shadow DOM 扫描、原生视口读取使用同一捕获预算。截图收到导航类错误时允许导航事件短暂迟到，经文档变化确认后重新计算遮罩。整步执行器断言通过或失败时均可保存遮罩截图。 |
| Agent、工具、模型、缓存与探索 | `core/src/{agent,cache,config}`、`e2e/src/explore/` 对应 `agent*`、`executor*`、`model*`、`cache*`、`explore*` | 整步执行器在节点动作后的首个观察复用 Agent 的页面变化和稳定判定，等待时间从动作提交起算。现有模型预算、工具校验、终态锚点、OTP 缺口、严格重放及探索预算复用原实现。 |

同步 Python SDK 继续采用有界语义树、秒制 API、显式会话、Python 缓存和证据格式。原生 Playwright 调用由宿主控制。内置模型提供 Chat Completions 兼容协议，其他后端可接自定义 executor。整步执行器的裸坐标动作和任意宿主工具仍实时派发。

在同一 Chromium 中运行两端的语义读取器。表单、开放 Shadow DOM 与原生模态框三组输入的 7 个标记节点，其角色、名称、勾选、禁用和敏感字段标记一致。上游 Vitest 的完整 axe/CDP、像素和缓存对照需要本地 workspace 依赖。Firefox、WebKit 和真实模型服务需要独立验证。

- 非浏览器测试通过 301 项，跳过 1 项。加密状态测试使用本机的 `cryptography 44.0.3`。
- 本机 Chromium/CDP 全量套件通过 549 项。
- 静态检查覆盖 99 个 Python 模块，未发现未定义符号。最大模块 471 行，最大函数 65 行。`git diff --check` 通过。

## 2026-12-07 第七轮全量 Web 差异补齐与全面模块化深拆（同级仓库 `3e7d19de`）

在第六轮基础上再次对同级 `../e2e`（`3e7d19de`）执行全量源码级逐项比对，补齐剩余同步 Web 契约、稳健性与诊断缺口，并将全仓所有剩余超 480 行文件及超 65 行函数拆分为单一职责小模块：

| 类别 | 上游参照 | e2e-web 的补齐与实现 |
| --- | --- | --- |
| 视觉基线与断言健壮性 | `packages/e2e/src/expect/{screenshot,values,poll}.ts` | `visual_baselines.py` 新增 `validate_png_bytes()` 提前校验损坏/非 PNG 基线；`screenshot_expectations.py` 支持 `create_missing=True` 写基线待复核与同会话未复核基线拦截（`_unreviewed_baselines`）；`expectations.py` 明确拒绝在 `frame_locator` 作用域 `WebScreen` 上调用 `to_have_screenshot()`；`value_expectations.py` 修正 `.not_` 在前置类型不匹配时误通过的问题，并让 `PollExpectation` 重试瞬时探针异常、仅对致命 `E2EError` 立即上抛。 |
| 抗篡改 `evaluate` 与借用页正则 test ID | `packages/web/src/{browser,locators,support}.ts` | `browser_state.py` 改用 `evaluate_handle` + `json_value()`（绕过页面篡改 `JSON`/`Object`/`Array` 对 Playwright 内置序列化的影响）并接入 `_page_script_failure()` 诊断；`browser_locators.py` 新增 `test_id_regex_selector()`，让借用页面配合自定义 `test_id_attribute` 也完整支持正则 `get_by_test_id()`；`web_locator.py` 的 `is_enabled()`/`is_disabled()`/`is_checked()` 统一走 `LocatorMatch` 语义读取并拒绝非可勾选元素。 |
| 预检诊断、权限映射与 Init Scripts | `packages/web/src/{install,surface,permissions,init-scripts}.ts` | 新增 `doctor.py`（`DoctorCheck`、`run_web_doctor()`）并在 `Web.doctor()` 公开；`validate_permissions()` 兼容 `{name: "grant"}` 映射并拒绝 `deny`/`reset`；`read_init_script()` 兼容 `{"path": ...}` 映射形式。云端托管浏览器租约扩展能力与 `sweep` 已按仓库规范（见 `AGENTS.md`）明确排除。 |
| 安全步骤标签、参数投影与指令上限 | `packages/web/src/browser.ts`、`core/src/agent/act-validation.ts` | `BrowserKeyboard` 为步骤写入安全标签（按键名 / `"{len} chars"`）并拒绝在 `type()` 中传入 `Secret`；`Ledger.project()` 新增环引用检测、脱敏后键冲突检测以及脱敏路径对齐的 `Unique` 槽位；`agent_support.py` 新增 `validate_instruction()`（NFC 规范化 + 8,192 字节 UTF-8 上限）并接入 `act`/`assert_`/`wait_for`/`extract`。 |
| 全仓模块化架构约束 | Python 单一职责与可读性原则 | 将全部超 480 行文件拆出 `sdk_cdp.py`、`page_expectations.py`、`session_media.py`、`model_stateful.py`、`session_steps.py`、`browser_events.py`、`agent_observe.py`、`browser_scroll.py`、`agent_replay_dispatch.py`、`agent_replay_load.py`、`agent_history.py`，并拆分所有超 65 行函数。全仓 97 个 Python 模块最大文件 **480 行**，最大函数 **≤ 65 行**，对外导出保持 100% 向后兼容。 |

**本轮验证结果：**
- AST 全仓静态符号扫描（97 个 Python 模块）：0 未定义符号；0 文件超过 480 行；0 函数超过 65 行。
- 非浏览器单元测试（含新增 `tests/test_web_parity_round7_unit.py`）：**300 passed, 1 skipped, 0 failed**。
- 完整 Chromium/CDP 测试套件（`E2E_WEB_BROWSER_TESTS=1`，含新增 `tests/test_web_parity_round7_browser.py`）：**541 passed, 0 failed**。

## 2026-12-07 同级 Web 源码复核

比对基线为同级 `../e2e` 的 `3e7d19de` 与当前 Python 工作树。源码盘点包括 49 个 Web 文件、159 个 Core 文件、8 个断言文件和 9 个探索文件。按公开入口与调用链复核浏览器和页面生命周期、定位与语义、观测和录制、网络、状态、断言、Agent、模型、缓存、工具和探索。以下记录以现行源码为准，后文保留各轮历史结论。

| 范围 | 上游源码 | 复核结论 |
| --- | --- | --- |
| 定位和 iframe | `web/src/{locators,surface,shown-selector,frame-document}.ts`、`core/src/locator/` | `locator_scope.py` 将同一 iframe 的 `has`、`has_not` 和并集投影到所属文档，跨文档组合返回明确错误。角色和可见查询读取整个 iframe 宿主链，动作在预算内等待延迟挂载及显隐转换。 |
| 断言与浏览器交互 | `e2e/src/expect/`、`core/src/{locator,internal/keys.ts}`、`web/src/actions.ts` | 定位器读取、`wait_for()`、滚动定位与断言共享语义可见性。等待写入采样诊断，断言拒绝无关状态参数。非可勾选及无输入值节点不能满足对应的否定断言。跟踪定位器的 class 断言也遵循受保护控件读取规则。验证了 `blur()` 的焦点变化。 |
| 生命周期、事件和状态 | `web/src/{browser,surface,attempt-session,browser-connection,cdp-recovery,dialogs,downloads,route-options,init-scripts,permissions,protected-app,sweep}.ts` | 已有借用和独立会话、CDP 恢复、租约、对话框、路由、下载、状态捕获及恢复。Python 保留秒、显式会话和原生 Playwright 逃生入口。 |
| 观察、媒体及证据 | `web/src/{observe,observation*,element-list,refs,read-node,closed-shadow,modal-dialogs,app-log,trace-feed,video,provider-video}.ts` | 已有有界语义树、截图遮罩、差异图、应用日志和分段视频。浏览器树归一化、像素和录制产物仍需两端共享 fixture 验证。 |
| Agent、模型、工具与缓存 | `core/src/{agent,cache,config,engine}`、`e2e/src/explore/` | 整步 executor 复用动作校验、预算、CDP 派发和录制回放。缓存按 executor 名称和版本隔离，可选择关闭。OTP 缺口将已执行前缀交给 executor，运行时值由当前执行补齐。新增坐标命中返回、CSS 读取、模型配置和有限的脱敏轮次诊断。 |
| 安装、调试与测试宿主 | `web/src/{engine-entry,index,bin,cli,install,runner-test}.ts`、`core/src/run/steps.ts` | 浏览器安装使用 Playwright CLI，测试生命周期由 Python 宿主管理。根屏幕的 `pause()` 调用可选的 `on_pause`，宿主处理期间暂停 SDK 会话预算。Node runner、MCP 调试协议、Reporter 和各云厂商独立包由宿主集成。 |

同步 Python SDK 使用自己的缓存和报告格式。整步 executor 的裸坐标动作与任意宿主工具操作仍按实时路径派发，相关步骤不生成可回放录制。Firefox、WebKit、云供应商和真实模型服务留待各自环境验证。两端共享语义树、截图和缓存 fixture 仍需独立建设。本轮的上游证据来自同级源码与测试定义，Python 侧使用实际 Chromium/CDP 和模拟外部依赖做回归。

完整 Chromium/CDP 套件通过 524 项。最终工作树的非浏览器测试通过 291 项，定位器和整步执行器浏览器回归通过 18 项。最终回归覆盖延迟 iframe、严格 OTP 交接和断线后的单次派发。

## 2026-12-07 全量 Web 差异复核、自主探索/工具上下文/全量跟踪断言/按键与校验补齐与模块深拆（同级仓库 `3e7d19de`）

对同级 `../e2e`（`3e7d19de`）的 `packages/web/src`、`packages/core/src` 与 `packages/e2e/src/{expect,explore}` 再次逐文件全量比对，识别并补齐了所有剩余可落地的同步 Web 差异项，并按 Pythonic 模块化规范将剩余超大文件与超长函数拆分为职责单一的小模块与短函数：

| 类别 | 上游参照 | e2e-web 的补齐与实现 |
| --- | --- | --- |
| 自主探索测试（`agent.explore()`） | `packages/e2e/src/explore/{index,body,plan,state,change,executor,progress}.ts` | 新增 `explore_state.py`（`ExploreBudgets`、`ExploreChange`、`ExploreFinding`、`ExploreStep`、`ExploreResult`、`ExploreState`，含字段长度与步骤上限裁剪、进度订阅回调）、`explore_change.py`（`read_explore_change()` 读取 git `merge-base..HEAD` 变更文件/提交/摘要）与 `explore.py`（内置只读工具 `report_finding`、`plan_next()` 含非法规划输出自动修复、`CONSECUTIVE_FAILURE_LIMIT = 3` 连续失败收敛、步数/时间预算结束前收尾总结），接入 `Agent.explore()`。 |
| 项目工具定义与 `ToolContext` | `packages/core/src/agent/tool.ts` | 新增 `tools.py`，导出 `ToolContext`（提供 `observe(tree=..., pixels=...)`、`read_style(...)`、`attach_screenshot(...)`）、`define_tool()`、`is_defined_tool()`、`tool_applies_to()` 与 `invoke_tool_handler()`；`Tool` 新增 `platforms` 过滤，`WebSession` 按 `"web"` 过滤工具并在 `agent_dispatch.py` 中自动向接收两参或 `context` 关键字参数的工具注入 `ToolContext`。 |
| `WebLocator` 全量语义/状态跟踪断言 | `packages/e2e/src/expect/async.ts`、`web/src/shown-selector.ts` | 扩展 `locator_expectations.py` 与 `expectations.py`，将 `to_be_visible(visible=...)`、`to_be_hidden()`、`to_be_attached(attached=...)`、`to_be_enabled(enabled=...)`、`to_be_disabled()`、`to_be_checked(checked=...)`（含非可勾选控件拒绝）与 `to_have_count()` 全部纳入跟踪轮询；统一使用语义 `semantic.visible()`（正确处理 `display: contents` + `visibility: hidden`）、`SampleHistory` `poll` 诊断事件、`NEGATION_GRACE` 否定宽限期与无重复前缀的 `LOCATOR_AMBIGUOUS` 自定义消息；同步修正 `WebScreen._query(visible=True)` 直接使用 `e2e-shown=`。 |
| 通用值/轮询断言与按键/视口/Cookie/视频补齐 | `core/src/engine/contract.ts`、`internal/{keys,geometry}.ts`、`web/src/{browser,video}.ts`、`e2e/src/expect/{values,poll}.ts` | 新增 `keys.py`（导出 `KEY_MODIFIERS`、`KEY_NAMES`、`ParsedKey`、`parse_key()`、`require_key()`）并接入 `WebLocator.press()`；`WebLocator` 补齐 `dblclick` 别名；`ValueExpectation` 与 `PollExpectation` 补齐 `to_be_undefined()` 并在 `to_match_schema()` 中新增 JSON Schema `dict`（`Draft202012Validator`）校验；`browser_network.py` 严格校验 Cookie（禁止 `url` 与 `path` 并用，校验 `expires`、`http_only`/`secure` 布尔与 `same_site` 枚举）；`set_viewport()` 与 `resize_viewport` 强制 `200..4096` 整数校验；`WebSession` 补齐 `clear_state()`、`start_recording(name=...)` / `stop_recording()`，`VideoSegment` 补齐 `media_type`；`on_action` 钩子事件对视觉坐标动作附带 `point` / `from` / `to` 详情；`agent_support.py` 声明 `HELD_STILL_SECONDS` 与 `SETTLE_MODE`。 |
| 模型工具选择回退与客户端标识 | `core/src/agent/model/tool-choice.ts`、`internal/{unserved-model,client-identity}.ts` | 新增 `model_errors.py`（导出 `MODEL_USER_AGENT`、`is_forced_tool_choice_rejected()`、`mark_unserved_model()`、`unserved_model_explanation()`），覆盖 Anthropic / DeepSeek V4 thinking / Meta Muse Spark / OpenAI 兼容代理的 4xx 强制 `tool_choice`（含指定函数与 `required`）自动降级至 `"auto"`，并默认发送 `User-Agent: e2e-web/<version>`。 |
| 大文件与长函数 Pythonic 深拆 | Python 模块化规范 | 将 `models.py`（800 行）拆出 `model_prompts.py` 与 `model_errors.py`（降至 605 行）；`browser.py`（833 行）拆出 `browser_elements.py`（降至 708 行）；`session.py`（819 行）拆出 `session_runtime.py`（降至 699 行）；`cache_anchors.py`（720 行）拆出 `cache_delta.py`（降至 395 行）；`browser_actions.py`（714 行）拆出 `browser_visual_actions.py`（降至 521 行）；`agent_act.py`（645 行）拆出 `agent_loop.py`（降至 371 行）；`browser_locators.py`（616 行）拆出 `browser_relocate.py`（降至 404 行）；同步拆分 `sdk_config.py`、`downloads.py`、`session_trace.py`、`agent_dispatch.py`、`agent_act.py`、`browser_actions.py`、`explore.py` 中的超长函数与单行重载声明。 |

**本轮验证结果：**
- AST 全仓静态符号扫描（72 个 Python 模块）：0 未定义符号。
- 非浏览器单元测试（含新增 `tests/test_web_parity_round6_unit.py`）：**287 passed, 1 skipped, 0 failed**。
- 全量测试套件（`E2E_WEB_BROWSER_TESTS=1`，含新增 `tests/test_web_parity_round6_browser.py` 及全部真实 Chromium/CDP 回归）：全量首跑 511 passed + 修复 `cache_anchors.py` 漏导 `_CONTAINER_ROLES` 后复跑全部 4 项原失败用例 4/4 通过，新增浏览器用例 2/2 通过，全量 **515 passed, 0 failed**。

## 2026-12-05 全量 Web 差异复核、断言/遮罩/视口/文件清空补齐与大文件深拆（同级仓库 `3e7d19de`）

对同级 `../e2e`（`3e7d19de`）的 `packages/web/src`、`packages/core/src` 与 `packages/e2e/src/expect` 做全量二次比对，识别并补齐了所有剩余可落地的同步 Web 差异项，并按 Pythonic 模块化规范继续拆分剩余超大文件与长函数：

| 类别 | 上游参照 | e2e-web 的补齐与实现 |
| --- | --- | --- |
| 语义断言、否定宽限期与自定义消息 | `packages/e2e/src/expect/async.ts`、`core/src/internal/time.ts` | 在 `locator_expectations.py`、`expectations.py` 与 `poll_samples.py` 补齐 `to_have_role()` / `not_to_have_role()`（支持 `img` 别名归一化至 `image`）、`to_have_accessible_name()` / `not_to_have_accessible_name()`（支持 `ignore_case`，不阻断受保护密码字段名称读取）、`to_be_focused()` / `not_to_be_focused()`（穿透开放与闭合 Shadow DOM）；新增 `NEGATION_GRACE = 1.0` 连续成立宽限期（兼容短超时并防止慢采样越界）；`session.expect()` / `expect_soft()` / `expect_poll()` 支持 `message` 失败前缀。 |
| 通用值断言、轮询断言与非对称匹配器 | `packages/e2e/src/expect/values.ts`、`poll.ts` | 新增 `matchers.py`（导出 `AsymmetricMatcher`、`any_of`、`anything`、`object_containing`、`array_containing`、`string_containing`、`string_matching`）与 `value_expectations.py`（导出 `ValueExpectation` 与扩展后的 `PollExpectation`）；`WebSession` 新增 `expect_value()` / `expect_soft_value()`，并与 `expect_poll()` 统一补齐 `to_be`、`to_equal`、`to_match_object`、`to_be_truthy`/`to_be_falsy`、`to_be_none`/`to_be_null`、`to_be_defined`、`to_have_length`、`to_have_property`、`to_contain`、`to_match`、`to_be_greater_than`/`>=`/`<`/`<=`、`to_be_close_to`、`to_match_schema`（优先支持 `.model_validate` 与普通 callable）及 `to_satisfy`。 |
| 视觉基线动态区域遮罩 | `packages/e2e/src/expect/screenshot-capture.ts`、`core/src/internal/image.ts` | 扩展 `visual_baselines.py`（新增 `parse_hex_color()` 与纯 Python `fill_png_boxes()`），拆出 `screenshot_expectations.py`；`to_have_screenshot()` / `not_to_have_screenshot()` 新增 `mask` 定位器列表与 `mask_color`（默认 `#ff00ff`、`#rrggbb` 校验），在比对与基线写入前按目标相对坐标涂覆动态区域。 |
| 定位器与会话配置细节补齐 | `core/src/locator/screen.ts`、`web/src/surface.ts`、`web/src/media.ts`、`web/src/init-scripts.ts` | `WebLocator.set_input_files([])` 支持清空文件输入框；`WebScreen.get_by_role()` 校验布尔状态项与 `level`（`1..6`）；`WebLocator.filter()` 校验匹配参数；`WebLocator.wait_for()` 写入 `poll` 诊断事件；`Web.session()` 新增顶层 `viewport` 参数（支持 `(w, h)`、`{width, height}` 及 `None -> no_viewport=True`，并校验 `200..4096` 边界、`context_options` 冲突与持久 CDP 限制）；`emulate_media()` 与 `add_init_script()` 步骤标签展示脱敏摘要。 |
| 大文件与长函数 Pythonic 拆分 | Python 模块化规范 | 将 `session.py`（1,248 行）拆出 `session_browser.py`（降至 819 行）；将 `browser.py`（1,157 行）拆出 `browser_state.py`（降至 833 行）；将 `agent.py`（935 行）拆出 `agent_requests.py`（降至 576 行）；将 `agent_act.py`（858 行）拆出 `agent_recording.py`（降至 645 行）；将 `sdk.py`（745 行）拆出 `sdk_config.py`（降至 540 行）；将 `expectations.py`（664 行）拆出 `matchers.py`、`value_expectations.py`、`screenshot_expectations.py`（降至 510 行）；同步拆细 `browser_observation.py`、`agent_replay.py` 与 `sdk_connection.py` 中的长函数。 |

**本轮验证结果：**
- 非浏览器单元测试（含新增 `tests/test_web_parity_final_unit.py`）：279 passed, 0 failed（跳过 226 项浏览器测试）。
- 全量测试套件（`E2E_WEB_BROWSER_TESTS=1`，含新增 `tests/test_web_parity_final_browser.py`）：首轮 502 passed + 修复 `_ENV_SENTINEL` 遮蔽与否定宽限期慢采样边界后复跑全部 3 项原失败用例及全量 `test_parity_browser.py` / `test_web_parity_final_browser.py` / `test_web_parity_final_unit.py` 21/21 全部通过。

## 2026-12-04 全量 Web 差异复核、剩余缺口补齐与深度模块拆分（同级仓库 `3e7d19de`）

对照同级 `../e2e`（`3e7d19de`）逐模块全量比对 `packages/web/src` 与 `packages/core/src`（定位、手势、动作、视觉比对、轮询采样、结构化终态锚点与整步 `StepExecutor` 协议），确定并补齐了以下剩余 Web 差异项，同时将大文件与长函数按 Pythonic 单一职责进一步拆分：

| 类别 | 上游参照 | e2e-web 的补齐与实现 |
| --- | --- | --- |
| 确定性手势与屏幕/定位操作 | `core/src/locator/screen.ts`、`web/src/actions.ts` | 新增 `web_gestures.py`，补齐 `WebScreen.tap_at()`、`double_tap_at()`、`swipe()`（支持方向滚动与 `from_point`/`to_point`/`duration` 路径拖拽）、`scroll_until_visible()`（支持根视口与作用域 `WebLocator` 滚动容器）及 `debug()`；`WebLocator` 补齐 `long_press()`、`swipe()`、`modifiers`/`position` 校验、隐藏/自定义复选与单选控件的 `<label>` 替身点击（`check()`/`uncheck()` 含状态轮询与原生 radio 拒绝取消勾选）、`set_input_files()` 支持按钮触发原生 `filechooser`、`fill(Secret)` 敏感脱敏与 `press_sequentially(Secret)` 拒绝、`select_option("Label")` 快捷标签选择，以及 `wait_for()` 状态校验与缓存确认。 |
| 视觉差异图与基线诊断 | `core/src/internal/image.ts`、`core/src/run/screenshots.ts` | 扩展 `visual_baselines.py`：新增 `VisualComparison`、`compare_png_with_diff()`（纯 Python 渲染红色高亮差异图 PNG、支持归一化 `threshold` 容差）与 `save_visual_diff_artifacts()`；`to_have_screenshot()` 失败时自动写入 `.actual.png`/`.expected.png`/`.diff.png`（及可选 `diff_path`）并记录 `visual_diff` 步骤事件，更新基线时登记 `_written_baselines`。 |
| 断言轮询采样历史 | `core/src/expect/samples.ts` | 新增 `poll_samples.py` 实现 `SampleHistory`（先脱敏后截断、合并连续相同读数、超 4 段折叠中间省略号），在断言轮询结束后统一向步骤写入 `poll` 诊断事件。 |
| 结构化终态锚点与缓存拆分 | `core/src/cache/anchors.ts`、`trace-read.ts` | 将 `cache.py` 拆分为 `cache.py`、`cache_validation.py`、`cache_anchors.py`；新增 `StructuredDelta`、`StructuredMismatch`、`describe_structured_delta()`、`structured_delta_mismatch()` 与 `structured_delta_evidenced()`，支持按公告/叶子/容器排序、复合控件作用域（`scope`）、`appeared` 锚点容忍 `test_id` 抖动而 `gone` 保持严格匹配、未录制 `alert` 形态检测、回声排除与 CJK 带系词计数过滤，并接入录制与回放校验。 |
| 整步 `StepExecutor` 协议与用量归并 | `core/src/agent/executor.ts` | 新增 `step_executor.py`，导出 `StepExecutor`、`StepExecutorContext`、`StepVerdict`、`ExecutorStep`、`ExecutorAttempt`、`ExecutorTargetInfo`、`ExecutorModelCall`、`ExecutorBudgets`、`ExecutorActions`、`ReplayedPrefix` 与 `is_step_executor()`；提供跨步骤 `attempt.memory`、强制执行 `max_actions`/`max_model_calls` 的 `record_model_call()`（自动归并至 `StepRecord.model_usage` 与 `session.total_usage`）、`run_tool()`、`observe(tree=..., pixels=...)`、`read_style()`、`attach_transcript()`/`attach_screenshot()` 及运行时错误码/可阻塞错误码裁决校验。 |
| 模块拆分与函数精简 | Python 模块化拆分 | `browser.py` 拆出 `browser_forms.py` 与 `browser_network.py`；`session.py` 拆出 `session_trace.py` 并精简 `__init__`；`sdk.py` 拆出 `sdk_connection.py` 并精简 `session()`；`agent.py` 拆出 `agent_dispatch.py` 与 `agent_judge.py`；精简 `agent_act.py` 中的 `_run_live_act_loop`。 |

**本轮仍保留的合理生态边界（未强行耦合至本同步 Python SDK）：**
- Node CLI / 测试运行器 / HTML Reporter / MCP Server（Python 侧由 `pytest`、`unittest` 与宿主回调承担）。
- 独立云厂商浏览器 SDK 适配包（Python 侧通过 `BrowserLease` + provider 回调接入）。
- 跨仓库 Node/Python 共享同一份缓存文件与 Firefox/WebKit 独立运行验证。

**本轮验证结果：**
- 非浏览器单元测试（含新增 `tests/test_web_gaps_unit.py`）：271 passed, 1 skipped。
- 全量测试套件（`E2E_WEB_BROWSER_TESTS=1`，含 `tests/test_web_gaps_browser.py` 及全部真实 Chromium/CDP 回归）：全量 494 passed + 修复作用域锚点后的失败用例单独复跑通过，且 `test_web_gaps_browser.py` / `test_web_screen.py` / `test_parity_browser.py` 全部通过。

## 2026-12-03 同级仓库全量复核

以同级 `../e2e` 的 `3e7d19de` 为参照，逐组核对了 `packages/web/src` 的公开入口、浏览器实现、安装与 runner 集成，并沿 Web 调用路径检查了 `packages/core/src` 的定位、断言、Agent、模型、缓存和证据。Python 端以 `a3210aa` 加本地已有修改为起点。下表记录本次复核后的覆盖与差异，后续历史条目保留各轮当时的结论。

| 范围 | 上游源码 | Python 覆盖与本轮结果 |
| --- | --- | --- |
| 生命周期、连接、状态与配置 | `web/src/{engine,engine-entry,fixtures,surface,attempt-session,browser-connection,cdp-recovery,cdp-selectors,init-scripts,media,permissions,protected-app,provider,sweep}.ts` | 已有自有和借用会话、CDP 租约和重连、状态捕获及克隆、媒体和权限、受保护来源配置。本轮核对并同步本地生成的 uv 锁文件中的包名、版本和 Playwright 下限。持久上下文的状态读写仍按 Python SDK 合同执行。 |
| 导航、标签、响应、对话框与下载 | `web/src/{browser,dialogs,downloads,evaluation,route-options,route-pattern,support}.ts` | 已有 URL 精确匹配、稳定标签句柄、弹窗、响应头和体分预算、单次决策路由、远程下载和回滚。本轮给标题读取绑定 SDK 超时，验证新的 locator 可以作为同步弹窗触发器。导航默认加载阶段仍是 Python 的 `domcontentloaded`。 |
| 确定性定位与操作 | `web/src/{locators,label-selector,read-selector,shown-selector,selector-engines,actions}.ts`、`core/src/locator/` | 原有 `session.locator()` 和 `session.frame_locator()` 提供原生 Playwright。新增 `session.screen` 的可组合定位与读取和动作。每次执行按当前活动页重新投影，读取可在 CDP 重连后恢复，动作最多派发一次。已验证角色、精确标签、文本、显示值、测试 ID、iframe、已跟踪闭合根、作用域、过滤、索引与并集。借用 Page 的显示值查询和自定义测试 ID 正则依赖 SDK 自有选择器。 |
| 语义观察、引用与稳定性 | `web/src/{observation,observation-capture,capture-scope,frame-document,element-list,refs,read-node,closed-shadow,modal-dialogs}.ts`、`web/src/in-page/` | 已有独立 AccName、结构化观察、DOM 引用和遮罩回退。本轮补全运行期标记的 Secret 字段在定位读取、显示值匹配及语义输出中的一致处理。仍存在节点与框架预算、传输和句柄管理的实现差异，完整语义对照依赖共享 fixture。 |
| 验证、截图与证据 | `web/src/{observe,screenshot-caret,trace-feed,app-log,video,provider-video,operation-budget}.ts`、`core/src/{expect,engine}/` | 既有软断言、轮询、环境和日志、分段录制与 provider 录制。新的 locator 接入硬断言和软断言，拒绝读取或匹配敏感字段的值、文本和属性。元素截图复用遮罩，基线支持稳定采样、原子替换、像素个数和比例。确定性操作的证据包含同站 iframe 并保留已有 Agent 引用。视觉失败的差异图和上游 runner 基线管理仍有差异。 |
| Agent、模型与缓存 | `core/src/{agent,cache,config,engine}/` | 已有动作循环、实时判断、原生模型工具调用、低成本观察更新、部署相对路由、重定位与缓存自愈。剩余差异包括整步 executor 协议、上游结构化终态锚点和跨自定义 executor 的用量归并。Python 与上游继续使用各自的缓存格式。 |
| 安装与外部集成 | `web/src/{index,bin,cli,install,runner-test}.ts`、runner、reporter 及云 provider 包 | Python 的入口是 pytest、unittest、原生 Playwright 和 provider 租约回调。Node CLI、runner、MCP、报告格式及各云厂商适配器属于独立集成。源码比对覆盖这些入口，运行验证以本地 Python SDK 为对象。 |

本轮沿用 snake_case、秒和调用方管理测试生命周期的约定。项目已有动作覆盖之外，确定性触摸手势和与上游共享的语义、模型、缓存对跑仍有待补齐。Firefox、WebKit、真实云租约和真实模型也需要独立运行验证。

本地 Playwright 1.65.2 的全量 Python 回归通过 485 项，包含真实 Chromium、CDP、README 示例和 unittest。独立 Chromium 的回环 HTTP 超时也可用原生 Playwright 复现。CDP 跟踪保护用例改用断线后刷新 `about:blank`，继续验证重连会拒绝缺少 Shadow DOM 跟踪的新文档。上游 checkout 缺少 Node workspace 依赖，本轮以源码和既有用例核对上游合同。

## 2026-12-03 续轮：剩余 Web 确定性接口、断言、诊断与全仓模块拆分（同级仓库 `3e7d19de`）

在完成上述 P1/P2 项后，对照同级 `../e2e/packages/web/src` 与 `packages/core/src` 做全量二次逐模块比对，补齐剩余确定性浏览器接口、浏览器级断言与诊断，并将剩余单体超大文件与超长函数按职责拆分为清晰、短小的 Python 模块。

| 类别 | 上游参照 | e2e-web 的补齐与重构 |
| --- | --- | --- |
| 确定性读取与定位入口 | `web/src/browser.ts`、`surface.ts`、`locators.ts` | `WebSession` 新增经由统一守卫、CDP 恢复与步骤记录的 `url()`、`title()`，以及参数校验的 `locator(selector)`、`frame_locator(selector)`（拒绝空或纯空白选择器）。 |
| 确定性键盘与鼠标 | `web/src/browser.ts`（`keyboard`、`mouse`） | 新增 `browser_controls.py`（导出 `BrowserKeyboard`、`BrowserMouse`），`WebSession.keyboard`（`press`/`down`/`up`/`type`）与 `WebSession.mouse`（`move`/`wheel`/`down`/`up`）统一做有限数值与按键校验，并接入会话错误锁存与步骤记录。 |
| 浏览器级断言与轮询 | `core/src/expect/`、`poll-scope.ts`、`web/src/browser.ts` | 完善 `expectations.py`：`VerifiedExpectation` 支持 `session.expect()` / `session.expect(session)` / `session.expect(locator)`、`.not_` 否定视图、规范化 `to_have_url`/`not_to_have_url`（支持 `base_url` 与 `ignore_case`）、`to_have_title`/`not_to_have_title`、空白归一化 `to_have_class`/`not_to_have_class`、`not_to_have_screenshot`，轮询期通过 `page.wait_for_timeout` 驱动 Playwright 事件循环，并延迟初始化底层 Playwright matcher；修复 `expect_poll` 探针内调用 `session.evaluate()` 等会话方法时的锁重入问题。 |
| 弹窗超时诊断 | `web/src/attempt-session.ts`（`waitForPopup`） | `BrowserEngine.wait_for_popup()` 追踪正在加载首个文档的弹窗 URL 与触发器耗时：无新标签打开时报 `no tab opened within <ms>ms; the trigger resolved after <ms>ms`，新标签文档未就绪时报 `the tab the app opened did not load <url> within <ms>ms`。 |
| 受保护应用与样式白名单 | `web/src/protected-app.ts`、`core/src/engine/computed-style.ts` | `ProtectedApp.http_credentials(browser_type=...)` 补齐 WebKit 对默认端口（80/443）与 IPv6 origin 的无作用域回退，并在 `Web._build_context_options` 中透传 `browser_type`；新增 `COMPUTED_STYLE_PROPERTIES` 白名单与 `validate_computed_style_properties(..., strict=...)`，接入 `read_style(..., strict=False)`。 |
| 观察回退与环境事件 | `web/src/observation-capture.ts`、`trace-feed.ts` | `BrowserEngine.observe(..., pixel_fallback=False)` 支持语义采集超时后按剩余预算回退遮罩截图（`tree_unavailable: True`）；配置 `artifacts_dir` 时在首次导航步骤自动记录一次 `environment` 事件（`browser` 版本与 `user_agent`）。 |
| 模块拆分与函数精简 | Python 模块化拆分 | 将 `browser.py`（2,284 行）拆出 `dialogs.py`、`browser_locators.py`、`browser_observation.py`、`browser_vision.py`、`browser_controls.py`；将 `session.py`（2,473 行）拆出 `agent.py`、`agent_support.py`；将 `agent_act.py`（1,204 行）拆出 `agent_replay.py`；将 `models.py`（911 行）拆出 `model_compaction.py` 并将 265 行的 `complete()` 拆分为职责清晰的小方法；同步精简 `sdk.py`（`session()`）、`actions.py`（`validate_target`/`validate_action`）、`cache.py`（`valid_entry`）与 `browser_actions.py` 中的超长函数。 |

**本轮验证结果：**
- 非浏览器单元测试：262 passed, 2 skipped（不含浏览器标记）。
- 全量测试套件（`E2E_WEB_BROWSER_TESTS=1`，含全部单元测试 + `test_browser.py` + `test_p1_browser.py` + `test_parity_browser.py` + `test_readme.py` + `test_unittest_host.py`）：**477 passed, 0 failed**。

## 2026-12-03 全量 Web 差异收口与 Python 模块化拆分（同级仓库 `3e7d19de`）

本轮围绕 2026-12-02 审计确定的全部 7 项 P1 差异及高优先级 P2 能力完成补齐，并按单一职责原则对超大文件与超长函数做 Python 风格模块化拆分。

| 优先级 | 上游参照 | e2e-web 的补齐与重构 |
| --- | --- | --- |
| P1 | `web/src/attempt-session.ts`（`run`） | `WebSession.evaluate()` 改为单次派发（`_deterministic(..., retry=False)`）：操作前先完成 CDP 恢复，派发后若断连不再重试脚本而是报 `ACTION_MAY_HAVE_COMMITTED`，消除重连导致页面脚本执行两次的副作用。 |
| P1 | `web/src/browser.ts`、`core/src/internal/urls.ts` | 新增 `url_policy.py` 实现 `normalize_url_for_comparison` 与 `url_matches`：`wait_for_url()` 对字符串执行 URL 规范化后的精确匹配（不再走 glob 通配，`/p?x=1` 不会误匹配 `/pXx=1`），支持 `ignore_case` 与 `re.Pattern` 正则匹配。 |
| P1 | `web/src/browser.ts`（`verifies: true`） | `WebSession.wait_for_url()` 成功后自动调用 `self._confirm()`，确认此前待提交的 `act` 录制条目。 |
| P1 | `web/src/observation.ts`、`core/src/config/app.ts` | `BrowserEngine` 新增 `app_site_url` 属性：当会话显式配置 HTTP(S) `base_url` 时，iframe 站点过滤始终以配置的应用站点为基准，跳出至外部站点后不再读入外部站点的同站 iframe；未配置 `base_url` 时回退当前活动页 URL。 |
| P1 | `core/src/agent/model/stall.ts` | 新增 `model_transport.py` 实现 `read_response_bounded` 与 `post_json_with_retries`：通过 `HTTPResponse.read1()` 分块读取并在每块前收紧底层 socket 超时，严格按总截止时间与 stall 上限中止缓慢滴水响应。 |
| P1 | `pyproject.toml`、`web/src/surface.ts` | 将 `pyproject.toml` 中 Playwright 最低版本提升至 `>=1.51,<2`；新增 `storage_state.py`，在 `capture_context_state` 显式校验 `indexed_db` 参数能力，并支持版本化封套（`e2e-web-storage-state@1`）与反路径注入校验。 |
| P1 | `web/src/surface.ts`、`provider.ts`、`cdp-recovery.ts`、`cdp-selectors.ts` | 新增 `BrowserLease` 数据类并增强 `cdp.py`：`provider_scope="session"` 支持按租约粒度绑定独立默认持久上下文与专属 `reconnect_endpoint`/握手头，不再受宿主级 `_used_cdp_contexts` 跨租约阻塞；`Web.session(..., storage_state=...)` 支持从捕获快照克隆独立会话；CDP 恢复前新增 `verify_shadow_tracking` 校验所有附着帧的闭合 Shadow 跟踪钩子。 |
| P2 | `web/src/surface.ts`、`browser-connection.ts`、`protected-app.ts` | `Web.__init__` 支持可调用 `cdp_url` resolver 及 `launch_timeout`/`connect_timeout`；`Web.session()` 显式参数（`user_agent`/`locale`/`timezone_id`/`color_scheme`/`reduced_motion`/`storage_state`）与 `context_options` 冲突时显式拒绝，`headers` 配置时强制 `service_workers="block"`。 |
| P2 | `web/src/browser.ts`、`core/src/expect/`、`web/src/video.ts`、`provider-video.ts`、`trace-feed.ts`、`core/src/agent/model/provider-hints.ts`、`core/src/cache/identity.ts` | 新增 `expectations.py`（软断言 `expect_soft`/`assert_no_soft_errors`、通用轮询 `expect_poll`、纯 Python PNG 像素比对视觉基线 `to_have_screenshot`）、`BrowserTab` 稳定标签句柄与首文档加载 URL 跟踪、`video.py` 尺寸/画质参数及 `ProviderVideo` 适配器、`trace_feed.py` 不替换模型引用的确定性后置语义快照、`provider_hints.py`（Anthropic `ephemeral` 断点与 OpenAI/Azure `prompt_cache_key`），以及非 Chromium 浏览器的缓存身份隔离。 |
| 重构 | Python 模块化拆分 | 将 `browser.py` 的 URL 策略、下载收集与动作派发分别拆至 `url_policy.py`、`downloads.py`、`browser_actions.py`；将 `session.py` 中 793 行的 `Agent._act` 与断言逻辑拆至 `agent_act.py`、`expectations.py`；将 `models.py` HTTP 传输与供应商缓存提示拆至 `model_transport.py`、`provider_hints.py`；拆分 `sdk.py` 的 `Web.session()` 校验与建连辅助方法。 |

**本轮验证结果：**
- 非浏览器单元测试（含新增 `tests/test_parity_unit.py`）：260 passed。
- 真实 Chromium/CDP 集成回归（含新增 `tests/test_parity_browser.py` 与全量 `test_browser.py`/`test_p1_browser.py`/`test_unittest_host.py`）：471 passed，0 failed。

## 2026-12-02 完整 Web 差异审计

上游基线为同级 `e2e` 的 `3e7d19de16ea916ddfd761be3909cc873dd08a73`。Python 基线为 `a3210aa` 加当前工作区改动。审计覆盖上游 `packages/web` 的公开接口及引擎行为、`packages/core` 中与 Web 配套的 Agent、缓存、断言和证据，以及测试与发布兼容性。以下 `web/`、`core/` 均指上游 `packages/` 下的目录。其后的日期条目保留各轮改动记录，当前结论以本节为准。

**证据口径。** 「实测」指本地模拟服务与真实 Chromium/CDP 的复现。「源码」指两端实现可直接对照。「待对跑」指仍需同一组 fixture 验证两端输出或行为。优先级按影响排序，P1 涉及错误通过、重复副作用、边界或发布兼容性，P2 涉及场景覆盖与可诊断性，P3 为集成工作。

### 已复现或可直接判定的优先差异

| 优先级 | 差异与影响 | 依据 |
| --- | --- | --- |
| P1 | **CDP 重连可重复执行 JavaScript。** Python 的 `evaluate()` 走通用读取重试。脚本完成一次写操作后若连接断开，恢复同一个页面时会再次执行。Chromium/CDP 探针中，调用一次后页面计数为 2。上游在操作前恢复连接，随后只派发一次。 | 实测。Python `session.py` 的 `evaluate`、`_read_browser`，上游 `web/src/attempt-session.ts` 的 `run`。 |
| P1 | **URL 等待可匹配到错误路径。** Python 的字符串先尝试相等，随后按 glob 处理。`wait_for_url("/p?x=1")` 在实际地址为 `/pXx=1` 时返回成功。上游字符串在 URL 规范化后精确匹配，正则可显式表达模式。 | 实测。Python `browser.py` 的 `wait_for_url` 和 `routes.py`，上游 `web/src/browser.ts`、`core/src/internal/urls.ts`。 |
| P1 | **URL 等待成功缺少缓存确认。** 在 Python 中，已录制的动作跳转到目标页，随后成功调用 `wait_for_url()`，录制依然待确认。同一用例改用 `session.expect(session.page).to_have_url(...)` 后才确认。上游 `waitForURL` 以验证步骤登记。 | 实测。Python `session.py` 的 `wait_for_url`、`expect`，上游 `web/src/browser.ts` 的 `verifies: true`。 |
| P1 | **iframe 允许范围使用不同基准。** 上游按配置的应用站点筛选子框架。Python 按活动主文档的站点筛选。从配置站点跳到另一站点后，Python 会读入新站点的同站 iframe。两端都近似推导站点，Python 额外分隔部分共享托管域。 | 实测。Python `browser.py` 的 `frame_on_site`、`observe`，上游 `web/src/observation.ts`、`core/src/config/app.ts`。 |
| P1 | **慢速模型响应可超过总预算。** 用本地 HTTP 响应每 55 毫秒发一个字节，Python 为请求传入 0.2 秒预算时仍可等待超过 0.5 秒并读完整个响应。当前 socket 超时约束单次阻塞，持续返回数据会延长总读取时间。上游给请求设置独立的截止时间与取消信号。 | 实测。Python `models.py` 的 `_post`，上游 `core/src/agent/model/stall.ts`。 |
| P1 | **声明的 Playwright 最低版本覆盖不了存储 API。** Python 包允许 `1.49`，`capture_state()` 无条件传入 `indexed_db=True`，该参数从 1.51 起提供。持久 CDP 的选择器通道和录屏还需要单独验证版本能力。 | 源码与版本文档。`pyproject.toml`、`browser.py` 的 `capture_state`、`cdp.py`、`video.py`。[Playwright Python 的 storage_state 接口](https://playwright.dev/python/docs/api/class-browsercontext#browser-context-storage-state)。 |
| P1 | **独立租约与可恢复租约仍有差异。** Python 的 `provider_scope="session"` 已支持获取、隔离和释放各自租约。默认在远端新建隔离上下文，开启持久上下文还需要宿主级 `reconnect_endpoint`。上游的 attempt 租约自动使用远端默认上下文，读取该租约的重连端点和握手头，并允许独立租约克隆自同一快照。Python 持久模式在宿主内仍按上下文 ID 判重。 | 源码。Python `sdk.py` 的 `_acquire_provider`、`session`、`_restore_cdp`，上游 `web/src/surface.ts` 的 `persistentBinding` 及 `provider.ts`。 |

### 能力矩阵

#### 浏览器生命周期、导航与事件

| 能力 | 当前覆盖与剩余差异 | 对照依据 |
| --- | --- | --- |
| 启动与浏览器配置 | Python 已支持 Chromium/Firefox/WebKit 入口、Chromium 沙箱、借用同步 Page、原生 `context_options`、媒体、权限、自定义测试 ID、UA、locale、timezone 和初始化脚本。上游还有独立启动预算与首次 CDP resolver。Python 部分显式会话参数使用 `setdefault` 合并，原生字典的同名值可以覆盖它们。 | 源码。Python `sdk.py`，上游 `web/src/engine.ts`、`surface.ts`、`browser-connection.ts`。 |
| URL 策略与导航 | 两端均支持导航、刷新、前进和后退。Python `goto` 默认等待 DOMContentLoaded，可选择 `load`、`networkidle`、`commit`。上游默认 `load`，显式原生 Page 读取在 Python 通过 `session.page.url` 和 `.title()` 使用。相对 URL 的继承和标准化各自使用 Python URL 解析与 WHATWG URL，错误码和规范化边界有差异。 | 源码。Python `browser.py` 的 `navigation_url`、`navigate`、`resolve_navigation`，上游 `web/src/browser.ts`、`core/src/internal/urls.ts`。 |
| CDP 恢复与失效 | Python 已核对活动页及默认上下文身份、保留可识别标签编号、重装会话路由和初始化配置、作废旧引用。Agent 动作在派发不确定时重新观察。上游还在恢复发布前校验 Shadow DOM 跟踪，并为并发等待者共享恢复过程。Python 同步接口限制操作线程，浏览器重新绑定时的检查顺序及超时保障各自实现。 | 源码及现有 Chromium/CDP 回归。Python `cdp.py`、`sdk.py`、`session.py`，上游 `web/src/cdp-recovery.ts`、`attempt-session.ts`。 |
| 状态与权限 | Python 已有 cookies、筛选清理、Playwright 状态捕获和恢复、重开标签以及独立上下文重置。其中 `capture_state` 返回原生字典，已经可以读取持久上下文状态。上游带版本化状态封套，持久上下文的捕获和恢复均拒绝，并支持通过 runner 在测试间交换状态。权限验证、WebKit Basic Auth 和多来源挑战还需实跑对照。 | 源码。Python `session.py`、`sdk.py`、`protected_app.py`，上游 `web/src/engine.ts`、`surface.ts`、`protected-app.ts`。 |
| 网络、认证和响应 | Python 已有路由决策、fetch/fallback、JSON/字节/文件 fulfill、保护头、错误锁存、响应头/体分预算。上游跟踪运行中的异步回调并在尝试结束时收敛。Python 的同步触发版等待使用单独入口，且允许原生上下文字典覆盖 `service_workers="block"`，上游为配置头直接指定 `block`。两端的自定义头都受 Playwright 初始请求及重定向处理语义约束。 | 源码及现有浏览器回归。Python `routes.py`、`browser.py`、`sdk.py`，上游 `web/src/browser.ts`、`protected-app.ts`、`surface.ts`。 |
| 标签、弹窗和下载 | Python 已支持活动页切换、`noopener`、后台弹窗、独立 popup 会话、同名下载去重、批量失败回滚和远端文件读取。上游暴露稳定标签对象及关闭状态，还能识别仍在加载首个文档的标签并报告其 URL。Python 使用编号和有界摘要，等待期间轮询可用页面。标签自关与多弹窗到达顺序、浏览器或容器边缘行为仍需共同 fixture。 | 源码及现有 Chromium 回归。Python `tabs.py`、`browser.py`、`session.py`，上游 `web/src/attempt-session.ts`、`browser.ts`、`downloads.ts`。 |
| 确定性动作与定位 | Python 可通过原生 Locator、FrameLocator、键盘鼠标完成多数用例，并由 `BrowserEngine` 提供 Agent 的闭根、语义定位、控件检查和图片坐标。上游另有贯通 `screen` 与 fixture 的可组合定位协议，并统一记录确定性定位动作与读取、断言、截止时间和恢复。Python 原生调用由宿主直接管理，`expect()`/ `verify()` 才把断言接入 SDK。 | 源码。Python `browser.py` 的 `target`、`perform` 及 `session.py`，上游 `web/src/locators.ts`、`surface.ts` 与 `core/src/locator/`。 |
| 截止时间与错误 | Python 定时器以秒为单位，按 Agent、动作、断言和可选会话上限执行。上游根据导航、操作、启动、断言和清理选择各自预算，并处理 abort、late work、负断言等合同。Python 部分会话 API 走 Agent 默认预算，原生 Playwright 与同步用户回调有各自的阻塞边界。 | 源码。Python `types.py`、`_utils.py`、`session.py`，上游 `web/src/operation-budget.ts`、`browser.ts`、`core/src/engine/timing.ts`。 |

#### 页面语义、元素、视觉与验证

| 能力 | 当前覆盖与剩余差异 | 对照依据 |
| --- | --- | --- |
| 语义树、名称与可见性 | Python 已有独立的 AccName、可访问描述、菜单/表单归属、模态隔离、popover、角色状态及 iframe。两端对角色、组合控件、布局和 Shadow DOM 采用各自规则。Python 默认 200 个节点、20 个 iframe、深度 8，上游采集预算为 3,000 个节点、iframe 深度 4。当前缺同一批 CDP/axe fixture 的差分结果，单独通过各自用例只能证明所覆盖页面。 | 源码／待对跑。Python `semantic.js`、`accname.js`、`types.py`，上游 `web/src/in-page/read-semantics.ts`、`observation.ts`、`tests/crosscheck/`、`tests/conformance/`。 |
| 观察传输与元素引用 | Python 采用结构化 Playwright 返回值、文档内 ID 和观察 ID，并检查文档切换。上游快速路径把元数据作一条 JSON 字符串传输，结构化传输作为备用；用元素数组与引用代际管理句柄及放弃的捕获。两端传输大小、重复读的耗时和并发恢复边界仍缺直接数据。 | 源码／待对跑。Python `semantics.py`、`browser.py`，上游 `web/src/observation.ts`、`capture-scope.ts`、`element-list.ts`、`refs.ts`。 |
| 截图、遮罩和视觉回退 | 两端都覆盖动画/光标处理、文档更换重试、密码等敏感区域的遮罩、768 像素模型图片及坐标换算。上游在截图回退时预留语义预算并要求独立遮罩探针全部完成；Python 有自己的回退与遮罩实现，已跟踪闭根、借用页面和 CDP 恢复组合仍需同场景校验。 | 源码／待对跑。Python `browser.py`、`shadow.py`、`image.py`，上游 `web/src/observation-capture.ts`、`observe.ts`、`core/src/agent/pixels.ts`。 |
| 样式与工具读取 | Python 的 `read_style()` 接受目标描述和合法 CSS 属性名，可由可信项目工具使用。上游的 `StepExecutorContext.read()` 只允许最新观察的引用和一组展示属性，通过 Agent 预算与证据链返回。 | 源码。Python `browser.py`、`session.py`，上游 `core/src/agent/observation-feed.ts`、`core/src/engine/computed-style.ts`。 |
| 断言与视觉基线 | Python `expect()` 包装 Playwright locator/page matcher，`verify()` 可接入宿主断言。基础可见、值、URL、标题等可用；上游另外有截图基线、软断言、通用 poll、浏览器 matcher 的详细诊断和独立归因。当前 Playwright Python 的 Page/Locator 断言类均无 `to_have_screenshot`。 | 源码及运行时接口核对。Python `session.py`，上游 `docs/reference/expect.mdx`、`core/src/expect/`。 |

#### Agent、模型与缓存

| 能力 | 当前覆盖与剩余差异 | 对照依据 |
| --- | --- | --- |
| 动作协议与 hooks | Python 支持语义、鼠标、滚动、键盘、文件、弹窗、多标签、工具、行动前后 hooks、受控批量动作及 `act_once`。动作名与参数使用本地方案。上游把动词能力交给引擎与 executor 协商。迁移多层定位、组合查询及具体动作失败归因时仍需逐场景核对。 | 源码。Python `actions.py`、`session.py`，上游 `core/src/agent/actions.ts`、`executor.ts`、`web/src/actions.ts`。 |
| 判定、等待和提取 | Python 支持实时断言、探索、页面变化后再调用模型、JSON Schema/Pydantic 和修复轮。默认预算、`wait_for` 默认间隔、默认是否保存断言截图、`extract` 默认字符串、纯视觉与探索的组合及错误类型仍有差异。两端对模型返回的能力限制与错误提示有独立实现。 | 源码。`src/e2e_web/session.py` 的 `assert_`、`wait_for`、`extract`，上游 `docs/reference/agent.mdx`、`core/src/agent/primitives.ts`。 |
| 自定义 executor 与工具 | Python 的 `Executor.complete()` 接受每轮请求并返回动作或判定，宿主保留执行权，可接入本地或自定义模型。上游还有整步 `StepExecutor.runStep()`、语义查询/动作代理、取消、能力、用量上报与证据附件。Python 自定义 executor 的逐轮协议没有这些整步扩展点。 | 源码。Python `types.py`、`session.py`，上游 `core/src/agent/executor.ts`、`invocation.ts`。 |
| 模型输入与 token | Python 已有 Chat Completions/DeepSeek、原生函数、增量屏幕、历史与图片压缩、上下文溢出修复、token/估价记录。上游额外按 Anthropic 等供应商设置前缀缓存断点，并为 OpenAI/Azure Responses 设置对应缓存选项。两端有自己的提示词、裁剪和用量口径，真实缓存命中和成本仍需同模型、同样例对跑。 | 源码／待对跑。Python `models.py`、`screen_update.py`，上游 `core/src/agent/model/provider-hints.ts`、`transcript-compaction.ts`、`usage.ts`。 |
| 回放目标与终态 | Python 已覆盖唯一锚点、动态 test ID、具名回退、作用域、位置、坐标重定位、验证码交接及部分回放修复。两端均确定性重定位。两端的身份匹配层级和作用域构造仍不同，尤其是同名分支与位置兜底。Python 终态使用带作用域的语义文本行及计数，上游使用包含 test ID、状态、值、范围等的结构化节点锚点，并对出现和消失使用不同匹配层级。 | 源码／待对跑。Python `cache.py`、`browser.py`、`session.py`，上游 `core/src/cache/relocate.ts`、`anchors.ts`、`core/src/agent/replay.ts`。 |
| 缓存身份与兼容 | Python 已有独立缓存 schema、只读和 strict、失效诊断、后验确认、动态参数、部署相对 URL 和自愈。上游缓存身份还有 target、platform、SPI 等字段。Python 的 Playwright 引擎名固定，若同一项目、测试与应用同时跑不同浏览器，隔离要靠调用方的身份配置。两种缓存文件不能互读。 | 源码。Python `cache.py`、`session.py` 的 `_identity`，上游 `core/src/cache/identity.ts`、`trace-read.ts`、`step-cache.ts`。 |

#### 证据、生态与验证范围

| 能力 | 当前覆盖与剩余差异 | 对照依据 |
| --- | --- | --- |
| 应用日志和 Trace | Python 已有 `session.app_log`、`steps.json`、`on_step`、运行环境属性及可选 AI trace。上游还有确定性动作成功后自动采集且不替换模型引用的语义快照、环境事件和带统一附件 ID 的报告。Python 的原生 Playwright tracing 可由宿主直接使用。 | 源码。Python `app_log.py`、`session.py`、`types.py`，上游 `web/src/trace-feed.ts`、`core/src/run/step-screens.ts`。 |
| 录屏与附件 | Python 已支持显式开始/停止、活动标签切换分段及失败保留。上游还支持 provider 原生整场录屏、尺寸/画质、文件或链接产物、自动运行策略和挂接 ArtifactStore。Python 现有公共视频结果只携带文件路径和开始时间。 | 源码。Python `video.py`、`session.py`、`types.py`，上游 `web/src/provider-video.ts`、`video.ts`、`core/src/engine/recording.ts`。 |
| 测试与发行 | 本项目有 pytest/unittest、模拟模型、Chromium 和本地 CDP 回归。上游 Web 有单元/集成/类型、CDP/axe 对照和 43 个确定性 benchmark 场景文件，并配真实模型 benchmark。当前缺共享输入与可比断言，Firefox/WebKit、云 provider、真实模型和依赖下限仍待组合验证。 | 源码及本地测试。Python `tests/`，上游 `web/tests/`、`apps/web-benchmark/`。 |
| SDK 集成边界 | Python 采用同步 Playwright、snake_case、秒、pytest/unittest 和独立缓存。上游还提供 runner、CLI、MCP、跨进程引擎协议、供应商插件和统一报告器。它们属于复用上游生态所需的集成差异。 | 源码。Python `README.md`、`src/e2e_web/__init__.py`，上游 `web/src/engine-entry.ts`、`core/src/engine/protocol/` 和 runner/集成包。 |

### 验证结果与验收顺序

- Python 3.12.8、Playwright 1.65.2 下启用 Chromium/CDP 的完整 pytest 套件通过 456 项。
- 5 个定向探针在 Chromium、CDP 或本地 HTTP 模拟服务上复现了表中的对应问题。它们是审计证据，现有功能回归通过也可以同时存在这些差异。
- 首批验收覆盖 CDP 操作只派发一次、URL 校验只确认正确的录制、模型请求和浏览器操作遵守总截止时间。随后验收应用站点隔离、Playwright 最低版本和独立租约重连。语义、回放和模型输入采用共享 fixture 比较各自的输出、错误和用量。
- 上游源码和测试用例用于比对。当前上游 checkout 缺少已安装的 workspace 依赖，未执行上游 Vitest、CDP/axe 对照和 Web benchmark；本轮也未验证 Firefox、WebKit、真实云租约或模型服务。功能级结论不代表这些矩阵已跑通。

## 2026-12-02 响应、标签和浏览器租约复核（同级仓库 `3e7d19de`）

| 上游参照 | Python SDK 的实现 |
| --- | --- |
| `web/src/browser.ts`、`route-options.ts` | `wait_for_response()` 接受同步 `trigger`，监听先于触发，响应头与响应体使用各自的预算。`route.fulfill(json=None)` 发送 JSON `null`。`goto(wait_until=...)` 支持选择加载阶段，`wait_for_url()` 在 URL 提交后返回。`add_init_script()` 支持为 JavaScript 函数传入一个 JSON 参数。 |
| `web/src/attempt-session.ts`、`downloads.ts` | `wait_for_popup()` 纳入会话内应用打开的后台标签和 `noopener` 标签。批量下载在共享目录中为同名文件分配独立路径，后续传输失败时清理该批次已写入的文件。 |
| `web/src/provider.ts`、`browser-connection.ts` | 托管 Chromium 新增 `provider_scope="session"`，通过同步上下文管理器在会话关闭或创建失败时释放独立 CDP 租约。 |

## 2026-12-02 续轮 Web 能力补齐：路由拦截、安全求值、下载与上下文配置、缓存自愈与模型诊断（同级仓库 `3e7d19de`）

| 维度 | 上游参照 | e2e-web 的补齐与修复 |
| --- | --- | --- |
| 受保护应用、上下文配置与宿主启动 | `web/src/protected-app.ts`、`browser-connection.ts`、`init-scripts.ts` | 修复 `ProtectedApp.install()` 遇到页面自带同名头时跳过注入的问题，改为大小写不敏感覆盖并暴露 `configured_headers_for()`。`Web.__init__()` 支持显式 `chromium_sandbox` 校验并在启动报 `Chromium sandboxing failed!` 时转为带提示的 `BROWSER_CONNECTION_FAILED`。`Web.session()` 新增 `user_agent`、`locale`（BCP 47 校验，拒绝 `und`）、`timezone_id`（基于标准库 `zoneinfo` 校验精确 IANA 名称）及与 `headers` 中 `User-Agent`/`Accept-Language` 的冲突检查；`init_scripts` 支持 `str` 与 `Path`（自动清洗 `//# sourceURL=` 并在 CDP 重连时重装）；持久 CDP 模式统一拒绝仅建连期生效的上下文参数。 |
| 会话级网络路由与错误锁存 | `web/src/routes.ts`、`route-options.ts`、`route-pattern.ts`、`attempt-session.ts` | 新增 `routes.py`（导出 `WebRoute`、`WebRequest`、`WebResponse`）与 `WebSession.route()` / `unroute()` / `unroute_all()` / `wait_for_response()`。支持 glob（`*`/`**`/`?`/`\` 转义）与 `re.Pattern`，严格校验 `fulfill` 状态码、互斥载荷（`json`/`body`/`path`）、有限 JSON 及多行 `set-cookie`；`continue_` 校验导航协议与 scheme 保持、支持 `None` 移除请求头并自动合并 `ProtectedApp` 配置头；强制单次决策，未决或抛异常的路由回调自动 `abort` 防止页面挂起并锁存错误至下一步骤或 `session.close()`；被路由中止的主文档导航归因为 `ACTION_FAILED`；`unroute_all()` 仅移除用户路由并保留受保护应用凭据头；CDP 重连自动重装已注册路由。 |
| 下载、防篡改求值与确定性辅助 | `web/src/downloads.ts`、`evaluation.ts`、`browser.ts`、`read-style.ts` | 新增 `evaluation.py` 与 `WebSession.evaluate()`：在页面代码运行前通过字面量内建对象构造自包含 JSON 编码器，页面删除 `window.JSON`/`Object.keys` 仍安全返回，非有限数字或循环引用报 `INVALID_ARGUMENT`，异常报 `EVALUATE_FAILED`；主世界内建对象损坏导致 `observe()` 失败时通过 `_page_script_failure` 精确归因为 `EVALUATE_FAILED`。新增 `DownloadedFile` 与 `WebSession.wait_for_download()` / `wait_for_downloads()`（安全去重命名、失败自动取消清理，且不占用步骤锁以免触发回调内嵌 `agent.act` 死锁）。补齐 `add_init_script()`、`read_style()`、`cookies()`、`set_cookies()`（校验 HTTP(S) 策略）、`clear_cookies()`、`capture_state()`（含 IndexedDB）、`tabs()`、`new_tab()`、`switch_tab()` 与 `session.environment` 浏览器版本/UA 诊断事实。 |
| 语义识别与视口兜底 | `web/src/in-page/read-semantics.ts`、`support.ts`、`locators.ts` | `semantic.js` 的 `frameBox` 防 `NaN`/负尺寸，`contentsOnly` 保留带显式 ARIA 角色的 `display:contents` 容器（如 `<div style="display:contents" role="button"><img alt="Save"></div>`）。`by="role"` 将 `"image"` 别名映射至 `"img"`；新增 `_current_viewport()` 在 `viewport_size is None` 时回退 `window.innerWidth`/`innerHeight`。 |
| 缓存自愈、诊断与模型用量 | `core/src/agent/step-cache.ts`、`cache/anchors.ts`、`agent/usage.ts`、`web/src/app-log.ts` | `cache.py` 新增 `describe_mismatch()` 精准指出缺失/未消失锚点与未录制告警；`row.cache["detail"]` 覆盖 `wrong-context`、`already-showing`、`end-mismatch` 与动作停止点（先脱敏再限 600 字节）。`end-mismatch` 交接在模型无需修复动作即完成时自动刷新锚点与 `end_wait_ms` 重存实现自愈，若模型执行了修复动作则淘汰陈旧条目避免固化错误流程。`models.py` 补齐 `cache_write_tokens`、缺省/不完整用量时标记 `token_accounting="adapter-upper-bound"`，并将脱敏且限 600 字节的 `reasoning` 摘录写入 `StepRecord.reasoning`。`AppLog._response` 保留非空 HTTP `status_text`。 |

## 2026-12-02 Web 深度比对补齐：受保护应用凭据、持久 CDP 选择器与恢复、语义/AccName 修正、Agent 判定与缓存结算（同级仓库 `3e7d19de`）

| 维度 | 上游参照 | e2e-web 的补齐与修复 |
| --- | --- | --- |
| 受保护应用、媒体仿真、权限与 CDP 生命周期 | `web/src/protected-app.ts`、`media.ts`、`permissions.ts`、`cdp-selectors.ts`、`cdp-recovery.ts`、`attempt-session.ts`、`browser-connection.ts` | 新增 `protected_app.py`，`Web.session()` 支持按来源隔离的 `headers`（遵循 RFC 9110 允许水平制表符 `\t`、通过 URL 谓词路由不拦截第三方请求）、`basic_auth`（支持 `Secret` 并自动脱敏派生 Base64 `Authorization` 令牌）与严格校验的 `credential_origins`（拒绝通配符 `*`、`:0` 端口及尾部 `?`/`#`），自动开启 `service_workers="block"`。`Web.session()` 与 `WebSession.emulate_media()` 支持 `color_scheme`/`reduced_motion` 跨全标签及 CDP 重连持久化，支持按浏览器校验的 `permissions` 授权并在重连后恢复。持久 CDP 在建连与重连时向默认上下文通道注册 `e2e_private` 选择器引擎（注册失败时 fail-closed）；重连按当前活跃标签恢复，支持 `reconnect_endpoint` 返回 `(endpoint, headers)`，拒绝跨连续 `session()` 静默复用同一持久 CDP 上下文。本地浏览器崩溃后下次 `session()` 自动重建。 |
| 语义识别与 AccName | `web/src/in-page/read-semantics.ts`、`modal-dialogs.ts`、`locators.ts`、`screenshot-caret.ts` | `hidesSubtree` 不再无条件过滤带 `hidden` 属性的元素；`<input type="hidden">` 映射为空角色而非 `none`，避免被 CSS 覆盖后输出无效节点；`drawnLabels` 排除 `display:contents` 标签；`showModal` 包装在原生调用前绑定 `beforetoggle` 并去重计数，确保嵌套/乱序模态 `<dialog>` 失焦后仍准确识别顶层模态。移除 `<tr>` 名称短路，完整读取单元格内 `img[alt]`、`aria-label` 与嵌入控件值；非行内 `::before`/`::after` 伪元素自动补齐空格。行内文本折叠跳过 `svg`/`math` 与 `contenteditable` 宿主并按折叠后长度判断 512 上限；`<iframe>` 先尊重显式 ARIA 角色；`frameBox` 防除零。`semantics.install`/`scan` 与 `Web.attach` 动态支持自定义 `test_id_attribute`；`_GLYPH_OR_SPACE` 扩展至增补私用区；`role` 定位校验父 iframe 可见性；截图隐藏光标增加单帧超时与帧分离竞态重试。 |
| 控件操作、对话框错误锁存与诊断日志 | `web/src/actions.ts`、`dialogs.ts`、`support.ts`、`attempt-session.ts`、`app-log.ts` | `WebSession.on_dialog()` 支持 `"accept"`/`"dismiss"` 快捷值与可堆叠（LIFO）回调，按注册对象身份幂等注销；对用户回调包装 `decided`/`answered` 检查，未决或异常时自动 dismiss 防止页面卡死并锁存错误至下一步骤或 `session.close()`。`fill_secret` 在引擎边界即清洗错误文本中的明文 Secret；直接指针/键盘动作触发当前标签自关闭时视为已提交；`_drag_points` 落点双移以确保 HTML5 `dragover` 触发。修复 `check`/`uncheck` 点击后次轮轮询发生元素替换时误转 `NODE_STALE` 重复点击的问题（改为 `ACTION_MAY_HAVE_COMMITTED`）。`focusedInput` 支持 `date`/`time` 等输入类型；`type_at(..., replace=True)` 支持自定义可聚焦键盘控件；`resize_viewport` 持久化至后续新开及切换标签页；`Tabs` 监听自建上下文 `page` 事件、延迟接纳空 URL 下载标签页并沿完整 opener 链回退；`scroll_find` 容忍 3 屏静止并在容器停滞或脱离时回落视口滚动；`app_log` 精确过滤根路径 `/favicon.ico` 404、附带 `pageerror` 首行栈帧并区分活跃页/后台标签/子帧导航且去重弹窗首跳。 |
| Agent 主循环、安全脱敏与模型适配 | `core/src/agent/tool-loop.ts`、`primitives.ts`、`index.ts`、`screen-update.ts`、`derived.ts`、`model/tool-choice.ts` | 修复可恢复动作失败消息先截断再脱敏的安全隐患（改为先脱敏再限 512 字符）。`act` 增加预算临近收尾提示（`wind_down`/`force_conclude`）、`failed` 判定（同步补齐原生工具 `fail_step`）与对齐上游的 `BLOCKABLE_CODES` 错误码；`assert_` 支持 `inconclusive`（带视觉提示）；`extract` 支持 `found=false` 与包含错误详情及必填字段的修复提示；`assert_(explore=True)` 遇上下文溢出直接报 `ASSERTION_INCONCLUSIVE` 并补齐循环守卫与可恢复动作容错；`wait_for` 超时及预算耗尽附带最后一次判定理由。视觉模式支持按截图摘要识别“节点未变但像素已变”，无交互节点页面在 `on_demand` 首轮自动附图；`ScreenPresenter` 切标签强制全屏。`ChatCompletionsExecutor` 支持 `tool_choice="required"` 遇 400 自动降级 `"auto"`、`finish_reason="content_filter"` 映射 `MODEL_REFUSED`、3 元组缓存输入计价、JSON 有状态模式保留 `reasoning_content`，以及 diff 超预算时自动回退全屏裁剪。 |
| 缓存与重放 | `core/src/cache/route.ts`、`anchors.ts`、`template.ts`、`context.ts`、`store.ts`、`agent/replay.ts` | `route()` 解码查询参数 `%xx`/`+` 并保持 `about:blank` 等不透明 URL 原样；`_text_of` 覆盖未加引号的 `: value` 易变值；`_rank` 将 `status` 提升至公告优先级并修复带作用域叶节点排序；`FileCacheStore.entries()` 基于目录文件时间戳缓存解析结果。`template()` 严格展开拒绝残留占位符、录制时保护字面量占位符并跳过 `op`/`by`/`secret` 与 `summary`。`WebSession` 阻止失败后被捕获的后续断言追溯确认旧录制，瞬态供应商/网络错误不驱逐未确认条目，相同流程跳过重复写盘（`holds_same_flow`），部分重放失败后驱逐失效条目，`end_wait_ms` 从最后动作结束计时且非严格多步回放预留交接时间窗避免耗尽步骤预算；派生值检测纳入数值/布尔参数、折叠内部空白并优先 `whole-node`；内置 `sample:*` 上传允许录制重放。 |

Playwright 缓存 policy 升为 27，自定义引擎升为 9，旧录制需在读写模式下重新运行并经过断言确认。

## 2026-12-01 全链路能力补齐：重定位、Shadow 模态、截图稳定性、多模态压缩与自定义控件（同级仓库 `3e7d19de`）

| 维度 | 上游参照 | e2e-web 的修复 |
| --- | --- | --- |
| 缓存与重放 | `core/src/agent/replay.ts`、`core/src/cache/relocate.ts`、`core/src/agent/derived.ts` | 回放重定位退避扩展至 15 秒上限，并覆盖 `drag` 双端配对、`fill_secret`、`scroll_find` 容器、`point_anchors` 相对坐标及带 `position` 的同名集合渲染等待。动态 test ID 形状新增 CUID/字母数字混合 ID 识别。匿名无容器重复控件拒绝按裸全局序号录制，同名容器内重复控件保留 `within`+`position`。派生日期检测补齐月份名日期与 AM/PM 时刻。 |
| Agent 语义识别 | `web/src/in-page/read-semantics.ts` | 修复仅存在于 open/closed Shadow DOM 中的模态 `<dialog>` 因浅层 `querySelector('dialog')` 短路而被漏检的问题。行内可交互元素（`onclick` / `tabindex` / 无 `href` 的 `<a>`）含嵌套子元素文本时保留自身行文本，不再因直接文本为空且子元素被父句折叠而变成空 `generic`。 |
| 执行稳定性 | `web/src/observe.ts`、`web/src/screenshot-caret.ts`、`web/src/actions.ts`、`web/src/support.ts`、`web/src/surface.ts`、`core/src/agent/primitives.ts` | 截图启用 `animations='disabled'` 与 `caret='initial'`，通过构造样式表在所有可读帧及 open/closed Shadow DOM 中无侵入隐藏输入光标（不修改元素内联 `style`）。滚轮操作后等待下一渲染帧，视觉坐标采用四舍五入整像素。`translate()` 从 Playwright 调用日志提取真实遮挡元素明细。派发输入后自行关闭当前标签页的操作视为已生效。仅移动焦点/选区的按键（`Tab`、`Arrow*`、`Home`、`End`、`PageUp`/`PageDown`）在聚焦变化后立即完成观察且不误报提交警告。 |
| Token 优化 | `core/src/agent/transcript-compaction.ts`、`core/src/agent/screen-update.ts` | `vision=True` 与 `vision="on_demand"` 的 `act` 均启用有状态会话与屏幕增量；按上游策略（保留最新 2 张、累积 3 张陈旧图时批量折叠）压缩历史截图，并按图片 patch 估算多模态历史预算。截断页面不再每轮清空会话，保留前缀缓存与动作回执。 |
| 元素与控件映射 | `core/src/agent/primitives.ts`、`web/src/locators.ts`、`web/src/surface.ts` | `by="role"` 名称匹配兼容图标字体私用区字形（PUA）并正确暴露同名歧义。`fill` 遇到可聚焦自定义键盘控件（非原生输入）时自动点击聚焦并改走键盘清空输入；焦点 `type(..., replace=True)` 同样支持此类控件。`scroll_find` 指向外层包装容器时自动解析其实际滚动容器。 |

Playwright 缓存 policy 升为 26，旧录制需在读写模式下重新运行并经过断言确认。

## 2026-12-01 Web 坐标重定位与操作中 CDP 恢复（同级仓库 `3e7d19de`）

| 上游参照 | e2e-web 的实现 |
| --- | --- |
| `core/src/agent/point-tap.ts`、`core/src/agent/replay.ts` | 对可唯一重定位的控件记录元素内相对坐标，回放时使用当前边界框并验证真实命中。拖拽核对两个端点。具备语义、路由或标签页结果的步骤可跨布局回放。画布和其他纯像素步骤继续验证截图。 |
| `web/src/attempt-session.ts`、`web/src/cdp-recovery.ts` | 观察、截图和 Agent 动作在专用 CDP 上下文内自动恢复。重连按 CDP 身份保留活动页和已知标签页编号。读取可重试，派发结果不明时报告可能已生效并重新观察。 |

Playwright 缓存 policy 升为 25，旧录制需重新运行并经过断言确认。

## 2026-12-01 表单归属、现场派发与有序增量（同级仓库 `3e7d19de`）

| 上游参照 | e2e-web 的修复 |
| --- | --- |
| `core/src/agent/actions.ts`、`core/src/cache/anchors.ts` | 节点引用保留具名表单、分组和组件的归属。同名复选框所在表单组参与终态比较。多动作步骤只有输入回显时，在录制阶段即跳过写入。 |
| `web/src/frame-document.ts`、`core/src/agent/screen-update.ts`（#1993） | 主文档同地址重载时，拒绝按模型旧观察解析的 CSS、role 等目标，定位等待期间也会检查。点击或按键后列表无可见变化时，当轮请求提示先核对提交结果。 |
| `core/src/agent/screen-update.ts`、`core/src/agent/observation-budget.ts` | 少量节点插入或换序可以只发增量及别名顺序。100 个控件仅换序的本地样例中，观察 JSON 从 10,236 字节降为 698 字节。 |
| `web/src/in-page/read-semantics.ts` | 原生 Popover 触发器提供展开状态和面板关联。显式 ARIA 角色按 HTML 空白拆分，非断行空格保留在角色词内。 |

Playwright 缓存 policy 升为 24，自定义引擎升为 8。已有录制需在读写模式下重新运行并经过断言确认。

## 2026-12-01 回放语义回退、原生函数调用与 CDP 重连（同级仓库 `3e7d19de`）

| 上游参照 | e2e-web 的实现 |
| --- | --- |
| `core/src/cache/relocate.ts` | 普通 test id 消失时，已录制的具名目标可按独立、唯一的语义身份重定位。录制和回放分别验证唯一性。原 test id 仍存在或候选有歧义时，停止回退。 |
| `core/src/agent/model/` | 两个内置 HTTP executor 都支持 `native_tools=True`。原生函数按步骤类型暴露，单次只接受一个决策，动作仍经过 SDK 校验和预算。纯文本会话保留已匹配的工具回执，并将函数定义及历史一起计入输入预算。 |
| `web/src/cdp-recovery.ts` | 专用 Chromium 默认上下文可配置 `reconnect_endpoint`，由宿主在两个操作之间显式重连。重连验证上下文和原页面的 CDP ID，接受后使旧节点引用和截图失效。 |
| `core/src/agent/pixels.ts` | PNG 缩放复用相同像素行的计算，减少视觉轮询的本地开销。原像素输出和坐标映射保持一致。 |

Playwright 缓存 policy 升为 23。此前录制需在读写模式中重新运行并经过断言确认。

## 2026-12-01 Web 回放、同名控件与输入预算复核（同级仓库 `3e7d19de`）

| 上游参照 | e2e-web 的修复 |
| --- | --- |
| `core/src/agent/replay.ts`、`step-cache.ts` | 普通多动作步骤遇到歧义时，将已执行前缀、未派发动作和最新页面交给模型，并保留原录制。严格回放及 `act_once` 返回 `REPLAY_STALE`。 |
| `web/src/frame-document.ts`、`observation.ts` | 捕获期间已纳入观察的 iframe 导航或脱离时，重抓观察。录制动作操作 iframe 时，在定位重试和派发边界核对文档版本，覆盖同 URL 重载。回放拖拽绑定两个元素，滚动搜索和方向滚动继续核对页面身份。 |
| `core/src/cache/relocate.ts`、`web/src/in-page/read-semantics.ts` | 占位提示独立于可访问名称暴露，并参与引用和回放定位。同名字段重排后仍能选中原字段。精确 placeholder 定位支持已跟踪的闭合 Shadow DOM 和富文本编辑器。 |
| `web/src/actions.ts`、`core/src/locator/screen.ts` | 原生选择框等待异步追加的选项，批量选择在更改前核对全部选项。Agent 长按可指定时长并记录回放，覆盖需要按住超过默认 500 毫秒的控件。 |
| `core/src/agent/observation-budget.ts` | 内置模型请求裁剪优先保留焦点控件、视口内控件及其祖先，保留所选节点原有的 DOM 顺序，同时去除和结构化占位提示重复的属性。 |

Playwright 缓存 policy 升为 22。此前录制需在读写模式中重新运行并经过断言确认。

## 2026-12-01 等待、输入回放及控件关联复核（同级仓库 `3e7d19de`）

| 上游参照 | e2e-web 的修复 |
| --- | --- |
| `core/src/agent/index.ts`（#1819） | `wait_for` 通过本地真浏览器轮询判断是否需要调用模型。页面静止时不重问，稳定页面变化后立即判断，持续变化时按 `interval` 限速。视觉判断也比较截图。 |
| `core/src/agent/action-dispatcher.ts`（#1934） | 跟随焦点的键盘输入与定向输入共用验证码检测及遮罩。缓存只保存验证码之前的可验证前缀，回放交给模型读取本轮值。 |
| `core/src/agent/transcript-compaction.ts` | 连续小变化的增量链超预算时，先尝试用当前整屏替换旧观察，保留动作回执和弹窗、下载事件。当前屏幕与回执仍超预算时重开会话。 |
| `web/src/in-page/read-semantics.ts`、`actions.ts` | 扫描可读带 `ElementInternals` 的非表单自定义元素。元素反射及 `ElementInternals` 提供的 `aria-owns` 参与归属与引用校验，`aria-controls` 指向本屏节点。点击检查控件类型与派发使用同一个元素。 |
| `web/src/observe.ts`、`frame-document.ts` | 截图坐标绑定当前页面和各帧的导航版本。即使 URL 和像素完全相同，主文档或 iframe 重载后也拒绝使用旧截图派发。 |

Playwright 缓存 policy 升为 21。原有录制需在读写模式中重新运行并经过断言确认。

## 2026-12-01 缓存证据、派发边界与模型输入复核（同级仓库 `3e7d19de`）

| 优先级 | 上游参照 | e2e-web 的修复 |
| --- | --- | --- |
| 高 | `core/src/agent/replay.ts`、`web/src/frame-document.ts` | 回放检查主文档导航版本，拒绝在同 URL 重载后的页面继续派发。普通定位器在回放中绑定到具体元素，定位等待期间换页也会停止。观察遇到导航竞争时会在步骤预算内重抓。 |
| 高 | `core/src/cache/anchors.ts`、`web/src/in-page/read-semantics.ts` | 先从实际前后变化识别填写回显，再筛选录制锚点。CSS、label 和 test ID 等目标也参与判断。深层嵌套的控件保留所属行或列表项，避免另一行的变化被用作成功证据。 |
| 中 | `core/src/cache/anchors.ts`（#2005） | 日韩文计数支持系词和助词，并保留含相似字形的普通词组与序数。只有计数作为结果时继续核对录制值。 |
| 中 | `web/src/actions.ts`（#1919）、`core/src/agent/action-dispatcher.ts` | Agent 可直接聚焦和失焦，支持闭合 Shadow DOM 引用。可将文件上传到标签绑定的隐藏文件输入框。点击后未确认选中状态或未收到文件选择器时，下一轮收到可能已生效的反馈。 |
| 中 | `core/src/agent/observation-budget.ts`、`screen-update.ts` | 内置 HTTP 适配器先压缩 Web 节点，再按会话和适配器预算裁剪。只有增量比整屏短才发送增量，纯文本步骤省去坐标动作说明。 |

在 60 个按钮的场景中，原始观察为 28,221 字节，压缩后为 7,199 字节。在同一 18,000 的输入估算预算下，控件保留数从 30 增至 60。计数来自本地模拟模型请求。

Playwright 缓存 policy 升为 20。自定义引擎共用终态识别，policy 升为 7。旧录制需要在读写模式下重新运行并经过断言确认。

## 2026-12-01 Web 回放、执行循环与 iframe 增量复核（同级仓库 `3e7d19de`）

| 优先级 | 上游参照 | e2e-web 的修复 |
| --- | --- | --- |
| 高 | `core/src/agent/replay.ts`、`step-cache.ts` | Playwright 录制保存每个动作的路由摘要。重放在定位重试期间和派发前再次检查当前页面，页面或地址发生变化时停止。 |
| 高 | `core/src/cache/anchors.ts` | 终态变化保留节点自身角色、所属控件及表格行或列表项。嵌套下拉框的选项映射回所属控件，选择回显不能单独证明多动作步骤成功。 |
| 中 | `core/src/agent/loop-guards.ts` | 连续观察、短动作循环和连续动作失败均有边界。重复动作或等待先向模型反馈。动作成功后清零连续失败计数。 |
| 中 | `core/src/agent/screen-update.ts`、`transcript-compaction.ts` | 纯文本步骤中的 iframe 和主文档共用增量观察。增量随附当前帧表，动作历史继续使用已经离场控件的短别名。 |
| 中 | `web/src/in-page/read-semantics.ts`、`actions.ts` | 读取 `ElementInternals` 默认状态和反射的活动项。Agent 用同一套 checked 语义观察和操作自定义复选框、开关和具备 checked 状态的树项或选项。 |

Playwright 缓存 policy 升为 19。自定义引擎采用同一套终态识别，policy 升为 6。旧录制需在读写模式下重新运行并经过断言确认。供应商 token 和费用仍以实际 API 返回为准。

请求体抽查使用模拟模型和 100 个 iframe 内的复选框，共 6 轮，每轮改变一个复选框。独立请求每轮的新用户消息约 11.8 KB。增量首轮约 11.8 KB，后续每轮 250 B。包含重发历史和系统提示的累计 HTTP 请求体分别约 130 KB 和 139 KB。实际节省取决于供应商的提示前缀缓存命中及计费方式。

## 2026-11-28 可访问名称与声明式闭合根（同级仓库 `3e7d19de`）

- `accname.js` 统一计算节点名称、描述和标签查询。覆盖 IDREF 顺序及自引用、隐藏引用、ARIA 元素反射、`ElementInternals` 默认语义、嵌入控件值、原生标签和说明，以及 CSS 生成文本。使用同级仓库 vendored axe-core 名称样例直接读取 146 个目标，143 个与样例一致。图注为空时的标题回退、两个旧式 `table summary` 命名样例与上游保留同样的差异。[AccName 1.2 草案](https://www.w3.org/TR/accname-1.2/)
- `shadow.py` 通过 Chromium DevTools 注册真实的声明式闭合根和借用页面的已有闭合根。观察、引用操作、回放、同站 iframe、焦点与截图遮罩共用这些根。应用从 `element.shadowRoot` 仍读到 `null`。此能力在 Chromium 比上游 `closed-shadow.ts` 的 `attachShadow()` 跟踪覆盖更广。[Chromium DOM 协议](https://chromedevtools.github.io/devtools-protocol/tot/DOM/)

浏览器缓存 policy 升为 18。名称和树结构影响录制身份，旧录制需重新运行并经过断言确认。

## 2026-11-28 DOM 语义及控件映射复核（同级仓库 `3e7d19de`）

| 上游实现 | e2e-web 的修复 |
| --- | --- |
| `web/in-page/read-semantics.ts` | 从渲染后的 slot 读取行内文本，省略已经读进整句的装饰文本节点，保留可定位的控件。跳过画布等不透明表面的回退 DOM 和框架路由播报器。逻辑行可用可见的 `aria-owns` 单元格命名；未单独列出的被拥有容器也会带上其已列出的子控件。 |
| `web/observation.ts`、`web/refs.ts`、`web/locators.ts` | iframe 由本次语义树里的边界节点发现，闭合 Shadow DOM 内的 iframe 也可观察、操作和回放。原生 role 定位未命中时，精确名称可回落到有界语义扫描，歧义时拒绝操作。即使按钮在页面上唯一，录制也优先绑定它所属的可唯一识别的行或列表项。Agent 按宿主配置的属性和值定位 test id，保留 ID 中的空白及标点。 |
| `web/actions.ts`、`web/support.ts` | `click` 和 `check` 共用关联 label 的命中判断，由 Playwright 等待遮挡消失。`select` 按照观察所用的空白规则匹配标签及组名。引用拖拽用最近滚动对齐目标，使两个端点尽量保留在同一视口，并补发 HTML5 drop 所需的移动事件。定向滚动和滚动搜索沿 slot 的渲染关系查找容器。定向 Secret 填充对同一个元素完成授权和派发。 |

浏览器缓存 policy 升为 17。旧录制需重新运行并经过断言确认，自定义引擎仍使用 policy 5。

## 2026-11-28 Web 能力补齐（同级仓库 `3e7d19de`）

| 上游实现 | e2e-web 的补齐 |
| --- | --- |
| `web/app-log.ts` | 会话记录所属页面的控制台、未捕获异常、失败请求和 HTTP 错误。步骤和 `steps.json` 带有当步诊断。记录在截断前脱敏，网络定位信息省略凭据、查询串和片段。 |
| `web/in-page/read-semantics.ts` | 结构化观察投影可见的同文档 `aria-owns`，使跨分支控件参与行、列表项和组的语义定位。循环引用不会形成树环，行归属变化会使旧引用失效。 |
| `core/src/agent/replay.ts`、`step-cache.ts` | 目标在最后一次退避后出现时仍会被重新定位。画布等纯视觉终态与语义终态一起在录制的结束等待预算内轮询。 |
| `core/src/agent/transcript-compaction.ts` | 有状态文本会话在预算紧张时压缩已被新版整屏取代的旧观察，保留任务上下文、动作回执、弹窗和下载事件，以及最新整屏和后续增量。活跃观察链仍超预算时才重开会话。 |

观察节点顺序可能因 `aria-owns` 改变，浏览器缓存 policy 升为 16，旧录制需重新录制并经过断言确认。自定义引擎仍使用 policy 5。

## 2026-11-28 Web 稳定性复核（同级仓库 `3e7d19de`）

| 上游实现 | e2e-web 的问题与修复 |
| --- | --- |
| `web/frame-document.ts`、`web/observation.ts` | 尚未提交导航的沙箱 iframe 会耗尽观察预算。观察现在跳过不可读的初始文档，保留同源页面写入可读初始文档的内容，并给子帧扫描单独限时。主文档导航时拒绝发布旧观察；子帧节点引用绑定到捕获时的浏览器帧。 |
| `web/observe.ts`、截图导航集成测试 | 截图遮罩会等待不可读的初始文档。截图现在跳过这些文档；捕获期间发生导航或帧变化时，重新计算遮罩后再捕获。可读初始文档中的密码字段仍由遮罩覆盖。 |
| `web/refs.ts`、Agent 动作重定位 | 主页面或 iframe 在同一地址重载后，旧引用会自动点中新文档的同名按钮。实时自动重定位现在要求匹配观察时的文档身份，同一文档内的控件重渲染仍可恢复。 |
| `web/support.ts`、`web/actions.ts` | 浏览器在派发输入后丢失执行上下文时，错误可能被当作普通失效，触发重复操作。派发日志现在优先用于分类，模型收到 `ACTION_MAY_HAVE_COMMITTED` 和核对页面的提示。 |

## 2026-11-28 第五轮 Web SDK 复核（同级仓库 `3e7d19de`）

对照范围是同步 Web SDK 的缓存、模型请求、页面观察和控件派发。下文的 Web Agent 语义动作对照表列出指针、键盘、原生表单、滚动、导航、标签页、截图、上传和项目工具的入口。本轮重点核查这些入口组合后的行为。

| 优先级 | 上游依据 | 本轮修复及回归场景 |
| --- | --- | --- |
| 高 | core/cache/anchors、agent/step-cache | 告警倒计时在两侧先按形状抵消，同类告警数量增加仍会被发现。终态证据限定到录制的变化，避免屏幕上无关控件的变化替输入回显作证。修正叶节点排序，让有限的锚点名额优先保留结果。 |
| 高 | agent/pixels、agent/replay | 原先可以录制只有画布变化的步骤，但重放还要求 DOM 变化。现在起始截图匹配、最终像素发生变化并与录制一致时可确认回放。录制和重放也使用相同的标签页与来源变化证据。 |
| 高 | agent/screen-update、agent/transcript-compaction、agent/observation-budget | 增量基于模型实际收到的紧凑节点计算，焦点消失等变化通过 unset 传达；保留弹窗和下载事件。旧轮次计入适配器输入预算，长会话重新发送完整上下文和当前屏幕，后续只追加新增历史。 |
| 中 | web/observation、core/internal/urls | 外站 iframe 不消耗同站帧名额。主文档没有 HTTP(S) 站点时，只接受继承来源的空文档；国家域名短二级后缀使用与上游一致的近似判定。 |
| 中 | web/in-page/read-semantics、web/refs | 控件名称读取跨分支 aria-owns 选项和多选值，去除重复引用；跳过 content-visibility 隐藏的直接文本。观察提供 aria-describedby 或 aria-description 正文，重定位优先用描述区分同名控件，避免列表重排后按旧序号点击。 |

**请求大小抽查。** 用内置 DeepSeek 适配器构造 100 个 checkbox、8 轮决策，每轮改变一个选中状态，在本地截取发送给 Chat Completions 的消息。独立请求的新 user 消息从 4,898 增至 5,590 字节；有状态首轮同为 4,898 字节，后七轮各 256 字节。若每轮把重发的所有消息正文都算入，两种模式累计分别为 101,141 和 109,156 字节。增量减少每轮新增内容，实际 token 费用仍取决于供应商对历史前缀的计费和命中率。此抽查未调用线上模型。

**缓存迁移。** 浏览器缓存 policy 为 15，自定义引擎为 5。旧文件保留，读写模式按新身份重新录制。严格回放需要先完成一次经验证的录制。

**剩余差异。** 已执行部分动作后的接管继续保留旧录制，未合并模型完成的后缀。长步骤按预算重新开会话，上游支持选择性删除旧屏幕和图片。完整可访问名称算法、跨分支 ARIA 所有关系在整棵树上的投影、跨域托管浏览器的重连与远端文件仍有差异。内置模型沿用 JSON 决策协议；供应商原生 tool calling、统一 trace 等集成差异见下文“仍存在的 Web 能力差距”。

## 2026-11-28 第四轮四链路复核（上游 `3e7d19de`）

本轮再次按「缓存 → Agent 语义识别 → token 优化 → 元素/控件映射」四条链路逐项对照同级 `../e2e`，只修中高优先级缺口。浏览器缓存 policy 由 13 升为 **14**（截图降采样改变了坐标录制的图像身份），旧 key 失效需重录。

### 缓存与重放

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `agent/derived.ts`、`action-dispatcher.ts` 的 `recordDerivedGap` | 模型从屏幕读到的验证码、编号、日期也照原值录制，回放时把上一轮的数据再输入一次，可能被应用接受而误判通过 | `Agent._derived_reason` 按「调用方字面量 / 整节点文本 / 数据形 token / 截图 / 日期时间 / one-time-code」判断值是否属于本轮。前面已有可录制动作时写入 `{"op":"gap","reason":...}`，回放执行到 gap 即交接给模型重新取值；没有前缀可缓存时整步不录制。`steps.cache.derived` 记录原因。 |
| 中 | `cache/anchors.ts` 的 `deltaEvidenced` 输入目标排除 | 只填值的回放把输入框自身回显当作「应用已变化」的证据，可能自确认 | `delta_evidenced` 接收录制动作的输入目标；同一控件同时出现在 appeared/gone（值或状态变化）时其锚点不算证据，只有路由变化或其他锚点才算。`act_once` 只有一个输入动作，仍以该输入为目标结果。 |
| 高 | `cache/template.ts` 的 uri/form/slug/flat 拼写 | `Unique` 只替换原样字符串；`?q=E2E+abc`、`/companies/e2e-abc` 或换行折叠后的屏幕文本每次都会 miss，slug 详情页也无法回放 | `template()` 为同一值生成原样、`uri`、`form`、`slug`、`flat` 五种拼写（最长优先、只替换字面段），marker 带编码，回放时按编码重建本轮值；`templates_collide` 用同一拼写表检测字面量或两个 Unique 之间的冲突。 |
| 中 | `cache/route.ts` 的 `appLocation` / `appNavigation` | 起点、终点和每个动作前都按绝对 origin 比较，换部署（端口、预览域名）后所有录制失效 | 会话在第一次语义观察时记住 `app_origin`，录制写入 `app_origin`。回放按 `same_origin` 比较：录制于应用自有 origin 的位置在另一个部署的同一 origin 上仍匹配，第三方 origin 仍要求完全相同。应用内 `navigate` 录制为路径，回放按当前 `base_url`（缺省时用当前页面）解析。 |
| 中 | `cache/anchors.ts` 的 `alertShape` | 带时间的 toast 按原文成为锚点，回放永远 `end-mismatch` | `matches_end` 将告警行按 `_alert_shape`（时刻、日期、时长等占位）比较，普通行仍精确匹配；多重性和意外告警检测保留。 |
| 中 | `agent/replay.ts`、`step-cache.ts` 的零执行前缀 | 回放一个动作都没执行也直接 handoff，从不重录，陈旧条目永远交给模型 | 未执行任何录制动作的 `target-not-found` / `action-failed` 视为 miss：模型从本步起点重新完成，收尾写出完整的新 trace 替换陈旧条目，`cache.replay_prefix=0`。 |
| 中 | `agent/replay.ts` 的缺失目标退避 | `strict` 与 `act_once` 不做重定位重试，慢渲染即判 `REPLAY_STALE` | 两种模式同样按 0.1/0.3/0.6/1.0/3.0 秒退避，重试耗尽后才按各自契约 fail-closed。 |
| 低 | `step-cache.ts` 的 `baselineScreen` | 先离开终点路由、之后又返回时，基线仍取第一次到达的屏幕 | `end_baseline` 取最后一次到达终点路由后的第一屏；没有返回时仍取首次到达，测试覆盖。 |
| 高 | `spec 09` 的 `ACTION_MAY_HAVE_COMMITTED` | 超时统一变可重试的 `ACTION_FAILED`；回放交接不说明哪个动作可能已生效 | 新增 `ACTION_MAY_HAVE_COMMITTED`：Playwright 调用日志出现「performing click action」「action done」等派发后行才判定。回放以 `action-uncertain` 交接并在 `cache.uncertain_action` 点名动作，模型被明确要求先核对当前屏幕再重复；实时执行同样把错误交回模型。 |

### Agent 语义识别

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `read-semantics.ts` 的 `isHidden` 对 `display:contents` | 容器会出现在观察里，但 `visible()` 要求自身 box，任何 ref 目标都直接 `NODE_STALE` | `visible()` 与扫描共用同一判定：`display:contents` 有可见子元素或文本即视为可见；无自身 box 的容器不再一触即错。 |
| 中 | 同一实现的零尺寸 box、`isDrawnByLabel` | 零宽高元素被当作可操作目标；隐藏复选框则可能被漏掉 | 扫描与 ref 校验要求元素自身 box 有面积；被自身可见 label 绘制的 checkbox/radio 例外保留，点击仍走 label 替身。 |
| 中 | `read-semantics.ts` 的 `presentation` 与 landmark 命名 | 每个 `img alt=""`、无名 `section`/`form` 都占一个节点，消耗节点预算并让模型看到无意义容器 | 装饰性图片返回空角色不再列出；无名 `section`/`form` 不作为 region/form 地标，带 test id 的容器仍以 generic 列出。 |
| 中 | `observation.ts` 的同站帧过滤 | 广告、埋点、第三方嵌入的 iframe 文本进入观察和缓存锚点，消耗节点预算 | `frame_on_site` 按可注册域过滤子文档；`about:blank`/`srcdoc` 视为应用内容，`data:` 与站外文档保留为边界节点，不标记截断。 |
| 中 | `read-semantics.ts` 的 `th` 轴推断、shadow 内 `dialog:modal` | 无 scope 的 `th` 一律列头；shadow root 内的模态可能漏掉 | `th` 按 scope、相邻数据格和单行表推断 rowheader/columnheader；存在 dialog 时递归 open/closed shadow root 收集模态。 |

### token 优化

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `agent/pixels.ts` 的图片计量 | `_fit_request` 把截图 base64 计入 `fixed`，又按图片 patch 计一次；开视觉且设 `max_input_tokens` 时观察被压到 1024 字节 | 截图 base64 不再计入文本预算，只按 PNG 尺寸估算图片 token；同页节点仍能进入请求。降采样后的 PNG 尺寸也是计费依据。 |
| 高 | `agent/screen-update.ts` 与 provider 前缀缓存 | 顶层字段按字母序序列化，`history` 紧随 `context` 之后，每轮前缀立刻分叉；且每轮重发完整屏幕 | 请求按「稳定字段在前、当前屏幕在最后」的顺序序列化，便于供应商自动前缀缓存。纯文本 `act` 的内置适配器默认保持一段会话：首轮完整屏幕，后续只发送 `changes`（added/changed/removed/unchanged），节点别名稳定；`AgentConfig(stateful=False)` 可关闭；视觉、iframe、探索断言和修复请求自动回退独立请求，并重置为下一次整屏。 |
| 高 | `transcript-compaction.ts` | 预算不足时只裁观察，最多 24 KiB 的历史原样发送，仍可能 overflow | `_fit_request` 与内置适配器都先丢 `prior_steps`，再按 8/2/0 条裁 history、截短单条结果，最后才裁观察并标记 `truncated`。 |
| 中 | `default-agent.ts` 的 `ASSERT_RULES` | 探索断言仍发送 6.7 KB 的 act 提示，而它只允许滚动和只读工具 | `explore=True` 使用独立只读提示（动作只含 scroll、scroll_to、scroll_find、只读工具与 verdict），不再携带提交类动作规则。 |
| 中 | `redaction.ts` 的“先脱敏再截断” | 项目工具结果先 `bound_output` 再脱敏，截断边界可能留下 secret 前缀 | 工具结果先 `Ledger.redact` 再限行/限字节；工具抛出的异常同样先脱敏再作为可恢复失败交给模型。 |
| 中 | `model/sdk.ts` 的 `Retry-After` | 429/503 只按指数退避，忽略供应商要求的等待时间 | HTTP 错误带 `Retry-After` 时以它为下限，仍受本步剩余 deadline 约束。 |

### 元素与控件映射

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `actions.ts`、`support.ts` 的派发后失败分类 | 提交类点击在派发后超时仍报 `ACTION_FAILED`，模型可再点一次造成重复提交 | `BrowserEngine.translate` 读取 Playwright `_log`，区分派发前可操作性失败与派发后不确定；回放与实时执行都带明确提示，回放还会点名动作。 |
| 中 | `tool-loop.ts` 的失败回读 | `POLICY_DENIED`（上传越界、错误的 secret 目标、无截图坐标）直接终止整步；项目工具异常原样冒出 `act` | `POLICY_DENIED` 进入可恢复集合（受 5 次/同动作 2 次上限约束）；项目工具异常转成 `ACTION_FAILED` 写入 `history`，由模型改道。 |
| 中 | `surface.ts` 的 `typeText` 焦点校验 | `type_at` 点击空白处后仍 `insert_text`，“输入成功”但字没进任何控件 | 点击后走 `_type_focused`：焦点必须落在可编辑字段，否则 `ACTION_FAILED`；输入改用逐字键入，触发应用事件。 |
| 中 | `action-dispatcher.ts` 的 `NODE_STALE` 重定位 | 动作派发时节点被重渲染，整个动作回到模型重新决策，多花一轮 | 实时动作遇到 `NODE_STALE` 时，用最后观察到的 role/name/test_id 构造 semantic 描述符并重定位一次；安全/OTP 字段不重试。重定位失败才交回模型。 |
| 中 | `primitives.ts`、`support.ts` 的 `scroll` 方向与页数 | 只能给像素 x/y，模型必须猜一屏多高 | `scroll` 新增 `direction`（up/down/left/right）和可选 `times`（1..20），按视口或容器 client 尺寸滚动；`x/y` 保持兼容。 |
| 中 | `upload-paths.ts` 的文件根与隐藏路径 | 上传默认拒绝一切，调用方必须先配置 `upload_roots`；默认配置下 Agent 无法上传 | 未显式配置时默认允许当前工作目录；隐藏文件/目录和根外路径仍被拒绝。`upload_roots=(...)` 可收紧，空 tuple 禁止项目文件（内置样本仍可用）。内置 `sample:photo.png` 等样本按需写到临时目录，无需项目文件。 |
| 高 | `pixels.ts` 的截图尺寸 | 视觉截图按原始视口发送，大屏每轮都为图片付更多 token | 新增纯 Python PNG 解码/箱式降采样：截图遮罩后按长边 768 缩放，`visual` 带 `scale`；坐标动作按图像像素接收、映射回 CSS 视口再执行。无法解码的 PNG 原样返回。 |
| 中 | `geometry.ts` 的坐标 clamp | 截图边缘差 1 像素即 `POLICY_DENIED` 终止整步 | 坐标先 clamp 到 `[0,width-1]×[0,height-1]` 再执行；`drag_at` 两端同样处理。 |
| 中 | `support.ts` 的拖拽可操作性 | 源控件被遮挡时拖拽落空却报成功；两端不能同屏也照样拖动 | 拖拽前先 hover 源控件以复用 Playwright 可操作性检查；滚动后重读两端 box，任一端中心不在视口内报 `ACTION_FAILED`。 |

### 仍未覆盖的差异

- 回放已执行部分动作后发生的 handoff 仍不重录后缀（只有零执行 miss 会重录完整流程），避免用另一条应用分支覆盖仍可回放的旧录制。
- 有状态会话尚未做 transcript compaction：长步骤的 messages 不裁剪，状态更新仍随请求重发完整 history；provider 上下文溢出时回退独立请求，用户可用 `AgentConfig(stateful=False)` 关闭。
- `POLICY_DENIED` 现在可回读，但上传越界本身仍需调用方补充参数；secret 目标错误可由模型改选控件。
- 传输 stall 上限仍由 120 秒常量控制（`Retry-After` 已参与退避）。
- 跨分支 `aria-owns` 的嵌入值、`nameFromContent` 的重复引用去重、`content-visibility` 对直接文本的影响仍是简化实现。
- `delta()` 的告警形状只用于终态比较，录制锚点仍保留原文；同名同角色容器的跨分支碰撞仍按 fail-closed 拒绝。
- `grid`/`treegrid` 的行列结构、`aria-describedby` 正文、完整 ARIA 角色/名称算法仍是简化子集。

## 2026-11-27 第三轮 Web 复核（上游 `3e7d19de`）

按 `packages/web/src` 的公开入口、底层浏览器模块及其对接的 Agent 请求路径复核。优先处理能改变模型决策、控件身份、敏感值可见性或资源归属的差异。

| 上游模块组 | Python 入口或本轮修复 | 剩余差异 |
| --- | --- | --- |
| observation、in-page、read-node、frame-document、closed-shadow、locators、refs、selector-engines | **高**。本轮修复隐藏的引用目标、引用循环和原生 label 的图片与隐藏装饰。密码用途的 autocomplete 字段在语义与截图中遮罩。**中**。自定义测试 ID 同时用于结构化观察、定位和缓存身份。 | 跨分支 aria-owns、完整 ARIA 语义与声明式 closed root 仍有差异。 |
| observation-capture、capture-scope、screenshot-caret、Agent screen-update | **高**。无状态 HTTP 请求每轮携带独立可读的紧凑屏幕，保留未变化的控件、帧表及当轮事件。节点短编号在步骤内稳定。 | 有状态模型的历史前缀复用、长边降采样仍待支持。 |
| actions、support、modal-dialogs、dialogs、attempt-session、downloads | **高**。关闭借用会话、构造借用会话失败、将弹窗转交给独立会话时释放对应监听器。 | 对话框回调栈、异步失败归因、远端下载读取和文本下载脱敏仍有差异。 |
| Agent 回放、动作预算与结果轮询 | **高**。修复模型接管后误删暂时缺少目标的录制。**中**。输入目标解析和实际输入共享动作预算。页面无 DOM 变化时，当轮下载或对话框也能结束观察等待。 | 暂时缺失目标会交回模型。终态确认仍依赖有界的语义锚点。 |
| provider、browser-connection、cdp-recovery、provider-video、video | **中**。新增宿主级 CDP 租约，连接失败及宿主关闭时释放。支持 CDP 握手请求头，连接异常省略可能带令牌的地址和网关原文。本地 Chromium 的沙箱默认值与上游平台策略对齐。原生 Context 可录制视频。 | 按 attempt 获取租约、以原页面身份重连、云录屏仍待支持。 |
| browser、surface、evaluation、media、permissions、init-scripts、route-options、route-pattern、protected-app | 原生 Page/Context 提供导航、断言、网络、cookie、权限、媒体、初始化脚本和 JavaScript 求值。 | 受保护预览的跨来源凭据策略、路由回调错误归因尚无统一 SDK 实现。 |
| app-log、trace-feed、operation-budget、sweep、engine、fixtures、install、cli | SDK 记录步骤、模型用量及动作预算，可使用原生 Playwright trace。 | 页面异常与网络失败的统一应用日志、供应商诊断流仍待支持。runner 调度、安装命令和多设备引擎由宿主负责。 |

## 2026-11-27 第二轮复核（上游 `3e7d19de`）

本轮按「缓存 → 语义识别 → token 优化 → 控件映射」四条链路逐项复核同级项目，修掉中高优先级缺口。浏览器缓存 policy 由 11 升为 **12**，旧 key 失效需重录。

### 缓存与重放

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `cache/anchors.ts` 的 `deltaEvidenced` 与 `already-showing` | 终态相对**步骤起点**校验：上一轮残留的目标行会被当作本轮的创建结果 | 回放记录每一步后的到达屏，取「终点路由上的第一屏」为基线（`cache.end_baseline`），并要求 `delta_evidenced` 证明有变化。路由不变的步骤仍以起点为基线。 |
| 高 | `cache/route.ts` 的 minted 段与 `sameRoute` | 路由按原文比较，`/orders/8f3c…` 之类新建/详情页永不相等，create 类步骤每次 `end-mismatch` | `route()` 把 uuid、hex、纯数字、长 token、`PROJ-016`、日期与含空白段读成 `:id`，查询参数按键值排序且同样归一；起点、终点与录制条件统一走 `same_route`。hash 路由（`#/…`）并入路径。 |
| 高 | `recorder.ts` 的 `verbatim` / `truncated` | 被脱敏改写的录制值照样写盘并回放，回放会执行与录制不同的输入 | 录制前检查每个可回放字符串（值、URL、选项标签、路径）：被脱敏改写或超过 4096 字符时整条录制标记 `truncated`，只保留供查证。`valid_entry` 拒绝任何 `truncated` 条目。 |
| 高 | `replay.ts` 的终态等待 | 终点只等「第一帧不同」，上限 350 毫秒；慢接口每次判 `end-mismatch` 并驱逐条目 | 录制时等待屏幕稳定（连续两次观察一致），把实测耗时 + 10 秒写成 `end_wait_ms`；回放按它等待终点，`valid_entry` 校验其范围。 |
| 高 | `cache/template.ts` 的模板冲突检测 | unique 值出现在其他字面量里时，key 与录制会在两次调用间串台 | `templates_collide` 检出「unique 之间互为子串」与「未被标记的字面量包含 unique 值」，命中则本步不录制（`cacheable=False`）。 |
| 中 | `cache/decide.ts` 的 `opensWithNavigate` | 以 `navigate` 开头的录制被起点页面绑死 | 首个非 tool/resize 动作是 `navigate` 时跳过起点路由校验，起点 origin 仍然校验。 |
| 中 | `cache/anchors.ts` 的 `VOLATILE_TEXT` / `COUNT_TEXT` / `alertShape` | 只识别独立时钟行 | 扩展为 ISO 时刻、日期、月日/日月、时长、minted token；告警正文里的易变部分按占位符比较；计数仅在一侧已有稳定锚点或跨路由时丢弃，`0 records imported` 这类结果仍然精确匹配。 |
| 中 | `cache/anchors.ts` 的排序与保底 | 按启发式（是否含 `status` 子串、长度）取前 8 | 按「公告 → 叶子 → 容器」排序，名额不足时先用公告；整侧无稳定锚点时按 `stable → 含计数 → 全部` 三层保底。 |
| 中 | `cache/relocate.ts` 的 `describePosition` | 同名同角色的多个控件（每张卡片一个「Set up」）无法录制 | 唯一祖先失败时记录 `position:{index,of}`（上限 1000）；回放要求 twins 数量与录制一致才按序号取，数量不同即视为未匹配。 |
| 中 | `replay.ts` 的定位退避与失败分类 | 一次找不到即交还模型；任何动作异常都驱逐录制 | `LOCATOR_NOT_FOUND` 按 0.1/0.3/0.6/1.0 秒重试（受步骤截止时间约束）；`LOCATOR_AMBIGUOUS` 保持 fail-closed（驱逐并 `REPLAY_STALE`），其余失败交还模型并记录 `cache["reason"]`（`target-not-found` / `action-failed`），不驱逐未证明失效的条目。 |

### token 优化

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `agent/screen-update.ts`、`transcript-compaction.ts` | 模型需要在多轮操作中识别同一控件 | 节点别名在步骤内稳定。独立 HTTP 请求的当前行为见第三轮复核。 |
| 高 | `agent/ledger.ts` | `prior_steps` 先按字符截断再脱敏，跨截断边界的 secret 会留下明文前缀 | 先脱敏再按 UTF-8 字节截断（标签 256、交接 700），超出预算时插入 `[N earlier step(s) omitted]`。 |
| 高 | `agent/tool-output.ts` | 项目工具结果无上限，经 `history` 每轮重发 | 工具结果限 400 行 / 16 KiB，超出时加截断说明；结构化结果裁成 `{"truncated": true, "text": …}`。 |
| 中 | `agent/ledger.ts` 的省略声明 | `history` 无上限 | 历史限 24 条 / 24 KiB，单条结果限 2 KiB，被丢弃的动作数量写成一条 `notice`。 |
| 高 | `run/invocation.ts` 的 `ask` 重试 | 一次 JSON 解析失败或 refusal 直接终结整步 | `_ask` 对 `MODEL_OUTPUT_INVALID` / `MODEL_REFUSED` 重试至多两次，并在 `repair` 中引用被拒响应（≤2000 字符）；超过 1 MiB 的输出同样重试。 |
| 中 | `agent/model/overflow.ts` | provider 的「prompt too long」被当作普通故障 | 新增 `CONTEXT_OVERFLOW` 分类；`_ask` 收到后裁掉 `prior_steps`、截半历史与节点表，再重试一次。 |
| 中 | `agent/observation.ts` 的几何 | 每个节点发送带小数的坐标 | 整数坐标发送为整数，只有真分数保留两位小数。 |

### 语义识别

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `in-page/read-semantics.ts` 的 `ACCNAME_CONTENT_ROLES` | `generic`/`tabpanel`/`grid`/`tree`/`toolbar` 等容器的 `name` 是整棵子树的文本（可达 512 字符），任何文案改动都会让 ref 失效并撑大观察 | 只有 ARIA 允许从内容取名的角色（含 `listitem`、`status`、`alert`）使用 name-from-content，其余只取 `aria-labelledby`、`aria-label`、关联 label、`alt`、naming child 与 `title`。 |
| 高 | 同一实现的 `textOf` / 行文本 | `<p>同意 <a>条款</a>。</p>` 除「条款」外整句丢失 | 新增节点 `text` 字段：直接文本加内联后代的运行文本，成块后代贡献空格；`<p>`、`<blockquote>`、`<pre>`、`<code>`、`<em>`、`<strong>`、`<del>`、`<ins>`、`<sub>`、`<sup>`、`<mark>`、`<time>`、`<dl>`/`<dt>`/`<dd>` 补上角色映射；混排文本容器成为 `text` 节点。树行渲染为 `- paragraph "" text="…"`。 |
| 高 | `observation.ts` 的帧失败处理 | 读不到的 iframe 不置 `truncated`，缓存可能把不可见当「已消失」 | 帧读取失败统一置 `truncated=True`。 |
| 中 | `read-node.ts` 的 `inputPurpose`、`observation.ts` 的 `states.secure` | 密码 / OTP / 用户名只能靠 name 猜 | 节点新增 `purpose`（`password` / `one-time-code` / `username`）、`secure`；`fill_secret` 的 password 用途改按 `autocomplete` 契约校验（`current-password` / `new-password` / `type=password`）。 |
| 中 | `observation.ts` 的 attributes | `aria-required` / `aria-invalid` / `aria-describedby` 完全不可见 | 节点按白名单暴露 `type`、`autocomplete`、`required`、`placeholder` 与全部 `aria-*`；树行对 `required` / `invalid` 加短标记。 |

### 元素与控件映射

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `agent/primitives.ts` 的失败回读 | 只有 `NODE_STALE` 会回到模型，其余动作失败直接终结整步 | `NODE_STALE` / `LOCATOR_NOT_FOUND` / `LOCATOR_AMBIGUOUS` / `ACTION_FAILED` 作为可恢复失败写入 `history`（`dispatched: false` + 错误码）交给模型改道；上限 5 次、同一动作 2 次，可恢复失败使本步不可录制，并重新完整观察。 |
| 高 | `web/actions.ts` 的失败分类 | 所有 Playwright 超时都变 `STEP_TIMEOUT`，模型失去改道机会；一次动作占用整步预算 | `BrowserEngine.translate` 区分 detached → `NODE_STALE`、可操作性失败 → `ACTION_FAILED`（带阻塞原因）、只有步骤截止时间真的耗尽才 `STEP_TIMEOUT`。`AgentConfig.action_timeout`（默认 20 秒）给单个浏览器操作独立预算，步骤仍有时间时把超时改判为 `ACTION_FAILED`。 |
| 高 | `web/dialogs.ts` | 原生 `alert` / `confirm` / `prompt` / `beforeunload` 无人处理，Playwright 默认静默 dismiss：确认框被取消、`prompt` 返回 null、告警文案模型永远看不到 | 新增动作 `{"op":"dialog","action":"accept"\|"dismiss","text":"…"}` 设定后续对话框策略（默认 dismiss）；会话自己的页面注册 `dialog` 监听，按策略作答并把 `{type,message,action}` 放进 `observation.dialogs`（每次观察后消费）。 |
| 高 | `web/actions.ts` 的 `pickStandIn` | 被自身 label 装饰覆盖的 checkbox / radio 用 `click` 会报「intercepts pointer events」 | 单次 `click` 复用 label 替身：命中 label 的非交互内容时按控件中心点点击 label，修饰键透传。 |
| 高 | `web/support.ts` 的滚动 | 只对自身 `overflow` 可滚动的元素 `scrollBy`；选中外层 wrapper 时静默不动 | 从元素中心的实际命中节点向上找可滚动祖先并滚动，找不到时报 `ACTION_FAILED`，不再静默成功。 |
| 高 | `web/actions.ts` 的 `NOT_ACTIONABLE` | 勾选后状态不变会轮询到截止时间并报 `STEP_TIMEOUT` | 3 秒内未达到目标状态报 `ACTION_FAILED`（提示改用同组另一个 radio），交给模型改道。 |
| 中 | `web/attempt-session.ts` 的孤儿页收养 | `window.open(..., 'noopener')` 或先开页再关闭自身窗口的新标签永远不被发现 | 会话自己拥有的 Context 里，未登记且未排除的新页面一律视为应用打开的标签；借用 Context 仍只接纳本会话页面打开的标签。 |

### 继续补齐（同日第二轮）

| 优先级 | 上游对照 | 原缺口 | 当前行为 |
| --- | --- | --- | --- |
| 高 | `agent/model/stall.ts`、`model/sdk.ts` 的传输重试 | `urlopen` 单发，连接卡住就吃掉整步预算，5xx/429 直接失败 | 单次请求另有 120 秒 stall 上限；5xx、408/409/425/429 与连接超时按 0.5/1/2 秒退避重试至多 3 次，始终受调用方 deadline 约束，首发改用完整预算。 |
| 高 | `agent/model/overflow.ts` | provider 的「上下文过长」被当作普通故障，整步报废 | 移植 24 条 overflow 正则与 4 条反向排除（限流不算），HTTP 413 直接判定；命中时抛 `CONTEXT_OVERFLOW`，由 `_ask` 收缩 `prior_steps`、历史与节点表后重试一次。 |
| 高 | `agent/observation-budget.ts` 的 harness 层预算 | 预算只在内置适配器里生效，自定义 executor 拿到未裁剪的观察 | 新增 `AgentConfig.max_input_tokens`：请求交给任何 executor 之前先按上限裁剪观察（保留 url/title/tabs 与最靠前的节点，插入截断标记），元数据本身超限才报 `STEP_BUDGET_EXHAUSTED`。 |
| 中 | `agent/usage.ts` | 只有 prompt/completion/cache-hit 累加 | 增加 `peak_prompt_tokens`、可选 `price_per_mtok` 估算 `estimated_cost_usd`，以及跨步骤汇总的 `session.total_usage`。 |
| 中 | `cache/context.ts` 的 `replayEligible`（attempt 语义） | 测试重试时会重放上次尝试刚失败的录制 | `CacheConfig(attempt=N>0)` 时该次尝试不读录制（`cache["reason"] == "retry"`），仍可重新录制。 |
| 中 | `cache/rekeyed.ts` 的每 worker 一次列举 | strict 每次 miss 都全目录读取解析 | `FileCacheStore.entries()` 结果按 store 实例缓存，写入或删除时失效。 |
| 高 | `read-semantics.ts` 的 accname 2B/2C | `aria-labelledby` 取 `textContent`：并入隐藏装饰文本、丢失目标内的 `<img alt>`；控件值不进入名称 | 引用目标按其可访问名称取值（`aria-label` → `alt` → 子树 accname 遍历），隐藏子树被排除；name-from-content 会取文本框值、选择框选中项、范围控件 `aria-valuenow/valuetext`；引用链最多两跳，避免互相引用死循环。 |
| 中 | `read-semantics.ts` 的图标字形处理 | 纯图标字体字符会成为控件名称 | 私有区字形（`\p{Co}`）从名称中剥离；剥完为空则回退 `title`。 |
| 中 | `read-semantics.ts` 的 `display:contents` | 无自身盒的容器连同其 `data-testid` 一起消失 | 有可见内容且带 test id / aria 名称的 `display:contents` 容器仍然列出。 |
| 中 | `web/downloads.ts` | 应用触发的下载完全不可见 | 会话页面注册 `download` 监听，`observation.downloads` 给出 `{suggested_filename, url}`（每次观察后消费）；文件落盘仍由宿主通过原生 Playwright 处理。 |
| 中 | `read-semantics.ts` 的 `attributes` | 输入约束不可见 | `attributes` 白名单补充 `min`/`max`/`step`。 |

### 仍未覆盖的差异

- 跨分支 `aria-owns` 仍未重挂树。隐藏引用、嵌入控件和图标字形的最新实现见本页复核记录。
- `attributes` 为白名单子集，已含 `min`/`max`/`step`，尚无可访问描述（`aria-describedby` 内容）计算；`display:contents` 容器、零尺寸盒、`grid`/`treegrid` 行列结构仍按简化规则处理。
- 语义匹配的第三层（test id 变了但 role+name 仍唯一时回退）与现有 fail-closed 契约冲突（`tests/test_p1_browser.py` 明确要求拒绝对不同 test id 的目标），未启用；`position` 只处理同角色同名 twins，跨 DOM 分支的同名容器仍可能碰撞。
- 模型原生 tool calling、JSON Schema 结构化输出、截图降采样（长边 768）、下载落盘与断言、AI trace、reasoning 摘要、按应用 origin 相对化路由（换部署仍会 miss）未移植。
- `scroll_find` 未命中仍抛 `LOCATOR_NOT_FOUND`，但该错误现在会作为可恢复失败回到模型。

## 2026-11-27 本地 Web 复核（上游 `3e7d19de`）

### 缓存、控件与请求预算复核

| 优先级 | 上游对照 | Python 行为与回归条件 |
| --- | --- | --- |
| 高 | `cache/anchors.ts`、`agent/step-cache.ts` | 表格行参与子控件的状态锚点匹配。两行都有 Enable 时，另一行变为已选无法确认回放。ref 录制保存输入类型和标题层级，同名文本框换成密码框时重定位失败。浏览器缓存 policy 已升至 11。 |
| 高 | `web/src/in-page/read-semantics.ts` 的 offered option | 隐藏选项及隐藏组内的选项不参与候选和选择。单选、多选与坐标选择共用解析器，原始索引保留。一个选择框顺序检查至多 512 项，另取最多 32 个选中项，证据不全时标记截断。 |
| 中 | 同一读取器的 box、landmark、level、disabled | 可见且有自身绘制的空区域可用 ref 指向，匿名 box 不录制。支持页级 header/footer、SVG 的 title、标题层级，以及跨 Shadow DOM 的 ARIA 禁用继承和局部覆盖。 |
| 中 | `core/src/cache/anchors.ts` 的 volatile text | 当有其他终态变化时，独立的时钟文本不占用八个锚点名额。时钟是唯一变化时仍精确匹配。带数字的业务结果及告警保留。日期、倒计时、多语言计数和动态告警仍有差距。 |
| 中 | `core/src/agent/observation-budget.ts`、`model/adapter.ts` | 两种内置 HTTP executor 均可设置 `max_input_tokens`。请求携带历史、说明和可选截图时一并估算，先裁剪原生节点并标记截断，固定内容已超限则在 HTTP 前报错。32 项连续索引样本的模型观察由 859 降至 517 UTF-8 字节，仅计观察 JSON。 |
| 中 | 截图绑定的坐标操作 | Chrome 会在重绘时交替绘制原生输入框焦点轮廓的边角。截图期间给表单控件使用低优先级实线焦点轮廓，坐标执行和回放继续检查完整截图摘要。 |

本轮以同级项目的 Web benchmark 控件清单、浏览器语义读取器、缓存锚点、模型适配器和既有动作对照为依据。长会话的增量观察及历史压缩、跨分支 ARIA 所属关系、完整动态缓存匹配和原生模型工具协议仍有差异。远程浏览器和 runner 的边界见下表。

| 优先级 | 复核场景 | 修复与边界 |
| --- | --- | --- |
| 高 | 已命名的 alert 在保存后由“就绪”变为“失败”，名称仍相同，缓存可能确认成功 | alert/status 同时提供名称与有界的可见正文，正文和名称相同时只发送一次。alert 正文变化参与意外告警检测；status 正文可作为录制终态。参照上游 `read-semantics.ts` 区分 name 和 text。浏览器缓存 policy 升为 10，旧录制需重新验证。 |
| 中 | 原生 select 不同 optgroup 内有同名选项，按索引编写的选择依赖页面顺序 | 观察包含组名。模型可按 group 和 label 选择，单选、多选及回放共享解析器；选错组无法满足该选项的选中终态。 |
| 中 | 同一嵌套 iframe 内的每个节点重复发送完整选择器链 | 内置模型请求用 frame_index 引用当前 frames 表。帧表被裁剪时保留原路径。公开观察及缓存定位继续使用完整路径。 |
| 高 | 观察截断或 iframe 无法读取时，控件移出观察范围也可能满足“已消失”终态 | 对照上游 `packages/core/src/agent/step-cache.ts` 的 traceEligible 检查。命中缓存但起点证据不完整时，普通模式转实时，严格模式在派发前报错。动作依据或终态不完整时跳过录制，回放也要求完整终态。 |
| 高 | 同名链接分属不同目的地，链接重渲染后仍保留旧名称 | 对原生 HTTP(S) 链接提供目标来源和路径，支持相对地址。由 ref 录制的链接带目的地参与重定位，当前引用重新检查目的地。沿用上游 Web 对链接的投影边界，省略凭据、查询串和片段；仅这些部分有差异时仍需其他线索。旧缓存沿用已录制字段。 |
| 中 | 图标作为 aria-labelledby 引用、可聚焦按钮带 presentation、编辑器靠占位符命名 | 支持引用元素的 aria-label 和 alt、常用原生控件的呈现角色冲突处理、aria-placeholder，以及编辑器宿主或空内容块的 data-placeholder。参考 `packages/web/src/in-page/read-semantics.ts`。 |
| 中 | 每个模型节点重复发送坐标键，原生 select 的每个选项重复发送两个默认状态 | 内置适配器将坐标按 x、y、width、height 编成数组，选项只发送为真的状态。32 项选择框测试样本的观察 JSON 由 1955 字节降至 883 字节，含字段含义的提示在请求中另计。公开观察和自定义 executor 保留原格式。 |
| 高 | 两个 ARIA 列表、单选组或标签栏里各有同名选项，页面更新了错误的一组 | 回放终态将子控件与语义树中最近的对应容器关联，并保留 iframe 路径。覆盖 listbox、combobox、radiogroup、tablist、tree、menu 和 menubar 的相应子角色。仍依赖可见树的层级和容器语义，无法区分同名同角色的两个相同容器，也未解析跨 DOM 分支的 aria-owns。对照上游 `packages/core/src/agent/step-cache.ts` 的节点终态校验。 |
| 中 | 自定义滑块等范围控件通过键盘改变状态，Agent 缺少读回依据 | 滑块、数值微调框、滚动条、进度条及仪表在观察中暴露 aria-valuenow 与 aria-valuetext，两者同时存在时分别保留。无 value 的原生 progress 可与进度为零区分。参考上游 `packages/web/src/in-page/read-semantics.ts` 的范围控件值语义。 |
| 中 | 只读判断反复发送点击、上传、坐标等动作说明 | 内置 Chat Completions 适配器按任务发送提示。普通 assert、wait_for 和 extract 使用专用判断说明，探索断言保留工具协议。对照上游 `packages/core/src/agent/prompts.ts` 的判断请求。 |

本轮继续对照同一上游提交，补充以下 Web 差异。

| 优先级 | 场景 | 修复及影响 |
| --- | --- | --- |
| 高 | 折叠面板内的按钮、iframe 或 CSS 暂停渲染的区域仍被当作可操作内容 | 对照上游 `read-semantics.ts`。关闭的 details 仅遍历首个直接 summary；content-visibility:hidden 保留容器，跳过子树。插槽控件按渲染层级归属。重新使用 ref 或在 iframe 内重定位语义目标时同步检查可见性。 |
| 高 | 长 select 的采样选项发生替换，被挤出样本的选项可能被当作已删除 | 起点、动作观察或终态包含 options_truncated 时放弃录制；严格回放在起点证据不完整时停止。这也会使同页其他操作转为实时执行。浏览器缓存 policy 升为 9。 |
| 中 | landmarks 或原生结构缺少角色，模型须从相邻文本推断关系 | 命名 section 映射为 region，figure 读取直接 figcaption，menu 和 hr 分别映射为 list 和 separator。 |
| 中 | 超过节点或字节预算的页面重复发送语义树与结构化节点 | 内置适配器在有节点时省略由节点渲染的树文本，保留截断标记与已有 iframe 错误。公开观察格式不变。 |

## 2026-11-26 本地 Web 复核（上游 `3e7d19de`）

| 优先级 | Web 场景与原缺口 | 当前行为 |
| --- | --- | --- |
| 高 | 两个下拉框包含相同选项，错误控件上的选中变化也能满足回放终态 | 原生 select 的选项锚点包含其控件语义行及 iframe 路径。能区分不同名称的下拉框，同名同角色仍可能碰撞。禁用、只读、半选变化也进入终态候选锚点。 |
| 高 | 带样式的复选框和单选框被自己关联的标签内容盖住，`check` 直接点击 input 会超时 | 对原生 check/uncheck，在命中其关联 label 的非交互内容时通过 label 点击一次，再读取原控件状态。仍使用 Playwright 可操作性检查。对照 `packages/web/src/actions.ts`。 |
| 中 | 富文本编辑器已有内容无法作为控件值读取，部分网格单元格和原生选项状态与浏览器不符 | 编辑宿主提供有界文本值。grid/treegrid 中的 td 映射为 gridcell，rowgroup 表头映射为 rowheader。原生 option 优先取实际 selected 状态。对照 `packages/web/src/in-page/read-semantics.ts`。 |

## 2026-11-21 上游复核（`7d7d0e16` → `3e7d19de`）

`e2e-web` 以 Python Playwright 实现同步 Web SDK，直接依赖见 `pyproject.toml`。上游更新涉及 SDK 行为对齐，安装依赖仍由 Python 项目声明。

| 上游变更 | Python 对应行为 |
| --- | --- |
| `160cbfe7` 一次性验证码在运行时生成 | 对定向验证码输入跳过整步录制，重放已有条目时在向验证码字段写入前停止。Python 缓存按整步保存，运行时补位仍待支持。 |
| `e939a656` 减少重复表单提交 | 内置模型提示要求检查提交证据。仍在提交时等待，结果未知时阻塞，确认失败并修正原因后才可重试。自定义 executor 自行实现决策。 |
| `0a5ee163` 和 `dbe3dc54` 拆分 Node 核心包并公开会话接口 | 上游 agent 与缓存实现已迁至 `packages/core`。Python 继续由 `Web` 管理浏览器并通过 `WebSession` 提供单测试会话。 |
| `e88153b2` 元素 `blur`；`d4fb5ccd` 按角色断言 | 确定性操作可使用 `session.page` 的原生 Playwright 定位器和 `session.expect` 转发的断言。 |
| `25bde7a7` 模态背景语义裁剪；`705c0492` 可访问名称排除特定后代 | 语义观察裁剪模态背景和背景 iframe。按内容命名的角色排除隐藏内容和部分独立语义后代。 |
| `3e7d19de` 等动态计数与时间锚点；`0920ef5f` Agent 跨标签页 | 同步了标签页发现、切换和关闭。Python 的语义行 delta、动态参数及跨标签重放仍有差异。 |
| `a06b931b` Chromium 沙箱默认策略；`046bd08f` 认证及自定义请求头按来源限制 | 本地 Chromium 已采用同一平台沙箱默认值。`context_options` 可配置原生凭据，受保护预览的一组来源和请求头策略仍待支持。 |

Runner 的 `test.fixme`、报告协议、MCP 调试和移动端由既有范围约定处理。

## Web Agent 语义动作对照（上游 `3e7d19de`）

基准是上游 `packages/core/src/agent/primitives.ts` 实际给模型的工具，加上 `packages/web/src/engine.ts` 声明的浏览器能力。确定性 Locator 方法、移动端键盘工具和原生 Playwright 接口不计入 Agent 动作覆盖率。

| 能力 | Node.js Web Agent | Python Web Agent |
| --- | --- | --- |
| 指针和表单 | `tap`、`double_tap`、`right_click`、`long_press`、`hover`、`drag`、`select`、`check` | 对应 `click`、`double_click`、`right_click`、`long_press`、`hover`、`drag`、`select`、`check` / `uncheck`。两边支持修饰键点击。Python 另外支持原生多选批量选择。 |
| 键盘和 Secret | 定向 `type` 替换输入值，省略目标时向焦点输入。`press` 支持重复，观察包含文本选区。`type_secret` 在执行边界注入值。 | 定向替换用 `fill`，定向 `type` 逐字输入。无目标 `type` / `press` 对应焦点键盘，`fill_secret` 对应 Secret 注入。`press.times` 最多 20 次，后续按键跟随焦点。观察暴露非敏感文本选区。 |
| 滚动与定位 | 按方向和页数滚动，按节点或语义文本寻找布局内或虚拟列表中的目标。语义文本搜索上限 800 屏，可随加载追加继续查找。 | `scroll` 接受像素位移或方向与页数，`scroll_to` 用节点或定位器，`scroll_find` 用可重定位描述符，支持容器及四向搜索，最多 800 次。到达边缘时短暂等待列表追加。 |
| 导航和视口 | `navigate`、`back`、`resize_viewport` | 对应操作已可用，另有 `forward` / `reload`。调整视口在下次观察中反馈新尺寸，含该操作的步骤实时执行。 |
| 多标签页 | 页面新开标签时给模型反馈，`switch_tab`、`close_tab` 支持在同一步继续动作并记录重放。 | 模型从观察读取标签编号，可在同一次 `act` 切换和关闭。宿主仍可用 `open_popup` 打开独立会话。跨标签步骤可按标签编号、完整 URL 和打开关系校验并回放。 |
| 截图和坐标 | 可按需 `screenshot`，支持 `tap_at`、`hover_at`、`drag_at`、`type_at`、`press_at`、`select_at`，可重放符合条件的坐标动作。 | `vision=True` 始终附图，`vision="on_demand"` 支持模型请求截图。支持 `click_at`、`hover_at`、`drag_at`、`type_at`、`press_at`、`select_at`。坐标绑定最新截图。回放支持具有唯一元素锚点的点击、悬停和拖拽，纯像素步骤核对截图摘要。 |
| 上传和扩展工具 | 上传支持项目文件与内置 `sample:`，拒绝项目外和隐藏路径。内置工具、项目工具和动作结果共用工具循环。 | 文件输入和文件选择器已覆盖，默认使用项目根，可用 `upload_roots` 限定。`Tool` 接入自定义操作，参数受 Schema 校验。支持内置 `sample:`，项目文件受根目录和隐藏路径检查。 |
| 执行后的观察和容错 | 工具结果返回等待后的语义变化，支持 `observe` 与失败反馈，并检测动作循环。 | 动作后短暂等候语义变化。模型可用只读 `observe` 检查异步提交结果，也可指定有界 `wait`。可恢复的动作错误进入历史，供模型重新决策。 |
| 语义断言 | 默认只读当前快照。`explore: true` 允许用只读工具跨视口取证。 | `assert_(explore=True)` 可用滚动和只读项目工具跨视口取证，使用独立预算。`wait_for`、`extract` 保留实时判断。 |

Python 语义观察仍是有界子集。完整可访问名称算法、动态缓存锚点、跨标签及坐标重放、失败接管仍有差异。标签页以会话页面的弹窗继承关系发现，借用场景保护调用方已有页面。

## 与 Python 原型的 Web 行为

同级 `../e2e/prototypes/python-mini-e2e` 的重放以包含完整 URL 的快照为起点。当前 SDK 校验主页面起止来源和路由、每个录制动作执行前的来源，以及 Playwright 导航的目的地来源。终态按语义行的数量变化校验，包含控件的 checked、selected、expanded 和 pressed 状态，同时检查已观察 iframe 的新增告警。

原型读取 Playwright ARIA 快照。当前 SDK 的有界语义树保留节点引用，并覆盖原生搜索框、提交按钮、下拉框及列表框的角色和名称，以及选择框的选项标签与选中状态。

## 2026-11-06 复核结论

当前目录已有 Python 实现。核心思想已经落地：浏览器宿主与单测试隔离会话分离、模型只做决策、宿主管理执行与预算、后续验证才确认缓存、判断始终实时执行、Secret 在执行边界解析。pytest/unittest 继续负责测试组织。

本次补齐：

| 源码依据（相对 `../e2e`） | 原缺口 | Python 落地 |
| --- | --- | --- |
| `packages/e2e/src/internal/urls.ts` | navigate 允许本地 file URL | 只允许有效 http/https 和精确 about:blank；执行前校验 |
| `packages/e2e/src/agent/secrets.ts` | 已声明 secret 可填入任意目标 | 检查 editable/enabled，password 用途只能填密码框；重放重新授权 |
| `packages/e2e/src/agent/ledger.ts` | act 之间没有步骤交接 | 有界、脱敏 prior_steps，包含重放标记及摘要；judgment 不读取 |
| `packages/e2e/src/agent/tool-loop.ts`、`loop-guards.ts` | 非法动作/工具参数立即终止 | 未执行拒绝反馈给模型，连续三次停止，共享模型预算 |
| `packages/web/src/observation.ts`、`locators.ts` | 只观察/操作直接 iframe | 广度优先观察，20 个总量、8 层深度限制；选择器链定位 |
| `packages/web/src/init-scripts.ts` | 宿主创建页面前没有脚本注入入口 | session.init_scripts 对应 Context.add_init_script，覆盖弹窗与 iframe |

没有改动 Node 仓库。缓存升级要求见下文。

## P1 实现与边界

三项 P1 已有 Python 实现及真实 Chrome 回归：

| 能力 | 实现 | 验证与边界 |
| --- | --- | --- |
| 结构化节点、引用、新鲜度、重定位与预算 | `semantic.js`、`semantics.py`、`browser.py`；`ObservationConfig` | 节点保留已列出的父节点、图标的 test id、展开/按下/焦点/半选/只读状态及滚动轴；ref 必须匹配最新 observation.id。缓存可用唯一语义祖先定位同名控件，重排后重新扫描，歧义或截断时停止。默认全局 200 节点、10000 元素、64 KiB、20 iframe、8 层 |
| 视觉动作和滚动定位 | 坐标工具、`scroll_to`、`scroll_find` | 坐标绑定当前截图，执行前检查 URL、视口范围及像素一致性。持续动画可能导致拒绝。回放可验证元素锚点和实际命中，纯像素回放校验截图摘要。虚拟列表支持四向搜索，最多 800 次，可指定要滚动和搜索的容器，目标位于容器所在文档。滚动搜索可录制并在原容器内回放。 |
| 精细元素操作 | `actions.py`、`browser.py` | 元素右键、长按、修饰键点击，以及通过可见控件打开文件选择器上传。上传路径仍受 upload_roots 限制 |
| 表单和键盘 | `actions.py`、`browser.py`、`semantic.js` | 参考 Node 的单项选择描述符、焦点键盘操作、开关状态轮询。Python 的 `select` 另外支持原生多选批量设置和清空；Node 的 `Locator.selectOption` 只接受一项。自定义组件可组合键盘操作，并观察 `active_descendant`。无目标键盘动作依赖当前焦点，不生成录制 |
| closed shadow DOM | Context 初始化脚本跟踪动态根，Chromium DevTools 读取声明式根和已存在的闭合根 | 通过真实的 ElementHandle 操作嵌套 open/closed 根及同站 iframe。SDK 自建 Context 支持闭合根的敏感字段遮罩。 |

结构化读取受观察的节点和字节预算约束。缓存语义匹配使用 role/name/test_id/frame 及 iframe 身份检查，语义改名、重复目标、iframe 顺序变化或扫描截断时可能需要重新录制。

当前 Playwright 缓存身份 policy 为 27，自定义引擎为 9。旧 key 需重新录制。strict 会检测可枚举存储中同一步骤的旧 key。

## 此前汇总的 Web 能力差距

这些是剩余能力或集成差异，不属于 runner 开发要求：

| 优先级 | 能力 | Node 源码依据 | Python 当前边界与后续方向 |
| --- | --- | --- | --- |
| P2 | 云浏览器供应商集成 | `packages/web/src/provider.ts`、`provider-video.ts` | 已支持宿主或会话级 CDP 租约（含 `BrowserLease`）、按租约持久默认上下文重连、`remote_read` 远端下载，以及 `ProviderVideo` / `session.attach_provider_video()` 接入供应商整场录屏。真实云供应商矩阵仍待对跑验证。 |
| P2 | 更完整的重放与失败接管 | `packages/core/src/agent/replay.ts`、`step-cache.ts` | 已支持唯一语义锚点、动态 test id 形状、普通 test id 语义回退、按元素位置的坐标回放、失败驱逐、`end-mismatch` 自愈与瞬态保护。确定未派发的动作在部分重放后可交由模型修复，经过断言验证后合并重录。 |
| P2 | 跨 executor 用量与可追踪性 | `packages/core/src/agent/model/`、`usage.ts` | 内置 HTTP 适配器支持 JSON 和原生函数决策、Anthropic/OpenAI 提示缓存提示、缓存输入分档计价及 `tool_choice` 自动降级。会话可保存 `ai-trace.json`，跨自定义 executor 统一计量仍有差异。 |
| P2 | 有 Secret 时的图像及下载处理 | `packages/core/src/agent/pixels.ts`、`packages/web/src/downloads.ts` | 原生密码和一次性验证码字段支持截图遮罩。已登记 Secret 时禁用视觉输入。下载使用 Playwright 处理。 |
| P2 | 诊断及事件路由 | `app-log.ts`、`trace-feed.ts`、`dialogs.ts`、`surface.ts` | 应用日志、会话路由与对话框回调的错误归因，以及确定性导航/标签/状态操作后不替换模型引用的 `trace_screen` 语义快照均已实现。 |
| P2 | 复杂页面的语义树 | `in-page/read-semantics.ts`、`cdp-selectors.ts` | 支持同文档可见节点之间的跨分支 `aria-owns`、持久 CDP 通道选择器注册及重连前闭合 Shadow 跟踪校验。Firefox 和 WebKit 的通用声明式闭合根发现仍需要可读取真实根的浏览器接口。 |
| P3 | 原生 async Python API | Python 接入需求 | 同步 SDK 支持 pytest/unittest；异步宿主需要独立 async 适配，不能直接传 async Page |

cookies、路由、storage_state、下载/弹窗/对话框、键盘鼠标、浏览器上下文参数、trace/video 已可使用原生 Playwright，因此不记作“完全缺失”；它们尚未统一进入 Agent 协议、预算和证据链。测试收集、调度、重试、reporter 继续由第三方框架提供。

## 模块对应

下表中以 `src/agent` 和 `src/cache` 开头的路径相对于上游 `packages/core`。

| Node 源码 | Python 实现 | 当前能力 |
| --- | --- | --- |
| `packages/e2e/src/run/open-session.ts` | `sdk.py` / `session.py` / `cdp.py` | 浏览器宿主与会话分离；owned Context / borrowed Page / `BrowserLease` 持久 CDP 恢复；幂等释放 |
| `src/agent/act.ts` / `executor.ts` | `session.Agent` / `agent_act.py` / `types.Executor` | harness 管理观察、动作、预算和结果；executor 可替换 |
| `src/agent/default-agent.ts` / `model/` | `models.py` / `model_transport.py` / `provider_hints.py` | 通用 Web action/decision JSON 与原生函数循环；分块截止时间传输、提示缓存提示与函数适配 |
| `src/agent` judgment methods | `Agent.assert_ / wait_for / extract` | 实时判断、探索取证、轮询、JSON Schema / Pydantic 校验、一次格式修复 |
| `src/expect/` | `expectations.py` | `expect` / `expect_soft` / `expect_poll` / 纯 Python PNG 像素比对 `to_have_screenshot` |
| `src/agent/secrets.ts` / ledger | `_utils.Ledger` / `_redact.py` | 参数 secret 句柄、执行边界填充、观察/历史/证据脱敏 |
| `src/cache/identity.ts` | `session.py` / `cache.py` | 指令/参数签名、同签名序号、应用/浏览器/test_id/agent/context 身份、Unique 模板 |
| `src/agent/step-cache.ts` | `agent_act.py` / `cache.py` | 重放、起始 route、终态 delta、严格失效、终态偏离交还模型与自愈 |
| `src/cache/context.ts` | `WebSession.close` | 后续验证确认；保存/保留/删除；只读模式；中断不修改 |
| `src/cache/store.ts` | `FileCacheStore` | 文件原子写、上限、校验、自定义 store、strict 重键扫描 |
| `packages/web/src/browser.ts` 等 | `browser.py` / `browser_actions.py` / `url_policy.py` / `routes.py` / `evaluation.py` / `downloads.py` / `protected_app.py` / `storage_state.py` / `tabs.py` | Agent 动作 + 确定性导航、URL 规范化匹配、会话路由、安全求值、下载、受保护应用凭据、版本化存储态与 `BrowserTab` 句柄 |
| `packages/web/src/video.ts` / `trace-feed.ts` / `app-log.ts` | `video.py` / `trace_feed.py` / `app_log.py` | 本地分段落屏与 `ProviderVideo`、确定性后置语义快照、应用日志与诊断 |
| runner progress/report | `StepRecord` / `on_step` / `steps.json` / `ai-trace.json` | 可由宿主接入报告，不创建测试报告协议或执行器 |

## executor 请求与响应

所有请求包含：

```python
{
    "kind": "act",  # 或 assert / extract
    "instruction": "调用方指令",
    "params": {},
    "context": "agent context",
    "observation": {"url": "...", "title": "...", "tree": "bounded semantic text", "nodes": [], "id": "observation-id", "frames": []},
    # act 时额外包含 history、prior_steps 与 tools；extract 时额外包含 schema。
}
```

Executor 实现 `complete(request, *, timeout: float) -> dict`。应使用收到的剩余 timeout 限制自己的网络请求。

```python
# 动作：从当前观察选择目标，不使用站点预设 selector。
{"action": {"op": "fill", "target": {"by": "role", "value": "textbox", "name": "Observed label"}, "value": "task input"}}
# act 完成：不能代替后续验证。
{"done": True, "summary": "observed outcome"}
# act 应用失败：报告应用行为不符合步骤要求。
{"failed": "why the app failed"}
# act 阻塞：可附带 BLOCKABLE_CODES 中的 error_code，默认映射为 AUTOMATION_UNSUPPORTED。
{"blocked": "reason", "error_code": "AUTH_REQUIRED"}
# assert / wait_for 的判断响应：只判断，不执行动作；证据不足时可附带 inconclusive=True。
{"passed": True, "reason": "current evidence"}
# extract 默认提取字符串，页面缺少数据时可返回 found=False。
{"value": "text"}
# extract 也可按调用方指定的 schema 返回结构化数据。
{"value": {"field": "data"}}
```

`fill_secret` 使用 `secret: "declared-name"`；`tool` 使用 `name` 和 JSON `arguments`。详见 `actions.py` 的封闭验证规则。非法动作、未知工具、未声明 secret 和越界上传不会执行。

模型/判断接口有意不引入 AI SDK 特定类型。内置 HTTP 适配器在 `StepRecord.model_usage` 中记录观察字节数、供应商返回的 token 计数（含 `cache_write_tokens` 与 `token_accounting`），并可用 `price_per_mtok`（支持二元组或含缓存输入单价的三元组）估算费用；开启 `trace_models=True` 可输出脱敏的 `ai-trace.json`。宿主可以在自定义 executor 中观测模型指标，但不得把 secret 原值写入日志。

## 有意保留的差异

- Python API 使用秒和 snake_case；Node 使用毫秒和 camelCase。
- Python 使用有界结构化语义子集、文档内节点 ID、最新观察引用和唯一语义锚点重定位；仍不等价于 Node 的 CDP/axe 对照及模糊重定位层。
- 观察包括主页面和至多 20 个 iframe，最深 8 层；特殊控件仍可能需要宿主通过原生 Page 操作。
- Python 缓存同时记录结构化语义终态锚点和有界文本差异，覆盖已观察的 iframe。可回放的前缀可以在运行时缺口前结束。上传回放按本步参数与当前 `upload_roots` 重新校验路径。
- 普通多动作模式下，直接语义目标在派发前消失或来源一致时的语义终态失配可交还模型并提供已执行前缀；`end-mismatch` 若模型无需执行修复动作即确认完成则刷新锚点自愈，若需修复则淘汰陈旧条目。重放途中或终点发生来源失配时直接停止。
- `Unique` 是显式字符串参数的子串模板，没有 Node 的完整数据来源推断与复杂模板冲突分析。使用足够独特的业务输入值。
- 原生 Playwright 调用不自动纳入 SDK 步骤/预算；通过 `expect` 或 `verify` 显式声明确定性验证边界。
- 支持截图绑定的坐标点击、悬停、拖动、输入、按键及选择。按容器搜索基于可重定位描述符，支持四个方向，最多滚动 800 次，受动作截止时间约束。
- `WebSession` 现已内置带错误锁存与策略校验的 `route`/`unroute`/`unroute_all`/`wait_for_response`、`evaluate`、`wait_for_download(s)`、`add_init_script`、`cookies`/`set_cookies`/`clear_cookies`、`capture_state`/`restore_state`/`reset`/`restart`、`read_style`、`tabs`/`tab`/`tab_handles`/`new_tab`/`switch_tab`/`close_tab`、`wait_for_url`/`wait_for_popup`/`set_viewport`/`fill_secret`、`expect`/`expect_soft`/`expect_poll`/`to_have_screenshot`、`start_video`/`attach_provider_video`/`stop_video`、`on_dialog`、`emulate_media` 与 `open_popup`；更底层的原生 Playwright tracing 等仍可通过 `session.page` 原生访问。
- 同步自定义函数不能被安全强制抢占。deadline/cancellation 在操作前后检查；内置 HTTP 和 Playwright 接收剩余 timeout。
- session artifacts 是本 SDK 的步骤文件，不是 Node `report-1`；缓存是 `e2e-web-python-trace-1`，不是 Node `trace-1`。
- `CacheStore` 自定义服务必须自负身份隔离与信任边界；本 SDK 校验 wire shape，不给缓存文件做签名。
- Secret 模型不能阻止可信用户代码读取值；启用原生 trace/video/storage_state 前宿主需自行处理敏感数据。

## 不属于 SDK 范围

测试发现、测试注册、hook runner、worker 调度、测试重试、CI workflow、应用进程管理、测试结果 reporter、MCP server、OAuth 登录 CLI、npm scaffold、iOS/Android 与云设备 lease 均不移植。上层框架负责测试生命周期、并发隔离与失败后的环境重置。

## 后续可扩展点

原生 async Playwright 接口、跨进程引擎协议与报告器集成，以及与上游共享 fixture 的语义、回放和模型用量对跑。整步执行器可通过 `record_model_call()` 将用量归并到会话。
