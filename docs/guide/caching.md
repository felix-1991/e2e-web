# 缓存、证据与隐私

把自然语言自动化真正放进团队日常回归和 CI 流水线时，最关心的通常是三件事：**速度与模型成本**、**失败可排查**、**账号密码不泄露**。本页介绍 `e2e-web` 围绕这三点设计的开箱即用机制。

## 录制缓存如何工作

使用 `session.agent.act()` 时，`e2e-web` 会把模型执行成功的操作自动转成**语义锚点录制**（基于 role / name / test_id / 表格行容器等稳定特征，而非脆弱的临时节点编号）。

完整的生命周期如下：

1. **执行与暂存**：本地 `read-write` 模式下，首次运行 `act()` 由模型完成操作，动作序列暂存在内存中。
2. **断言确认后落盘**：只有后续的验证步骤通过（`session.expect()`、`session.expect_soft()`、`session.expect_poll()`、`session.verify()`、`session.wait_for_url()` 或 `session.agent.assert_()` / `wait_for()`），暂存录制才会在 `session.close()` 时写入磁盘。
3. **再次运行直接回放**：下次执行相同指令和参数时，直接按录制步骤执行，并校验起止路由与终态锚点，**无需调用模型决策**。
4. **页面微调时自动自愈**：普通模式下如果页面改动导致回放不匹配，SDK 会把已执行的前缀交给模型续跑；如果确认通过，自动更新录制文件。

::: warning 为什么我的缓存没有保存？
单独调用 `act()` 或 `extract()` **不会**确认录制。务必在 `act()` 后面接至少一个断言（如 `session.expect(...)`、`session.wait_for_url(...)` 或 `session.agent.assert_(...)`），以防把错误的操作录进缓存。
:::

### 常见缓存模式配置

| 场景 | 推荐配置 | 行为说明 |
| --- | --- | --- |
| 本地开发 / 录制预热 | `CacheConfig(directory=".e2e/cache")` | 默认 `read-write`：命中则回放，未命中或失配时由模型执行并更新录制 |
| CI 常规回归 | `CacheConfig(directory=".e2e/cache")`（环境 `CI=true`） | `CI=true` 且未显式指定 `mode` 时自动切为 `read-only`，不改写文件，失配时允许模型兜底 |
| CI 严格模式（防回归漂移） | `CacheConfig(directory=".e2e/cache", strict=True)` | 强制只读；录制过期或失配时直接报 `REPLAY_STALE` 失败 |
| 失败用例自动重试 | `CacheConfig(directory=".e2e/cache", attempt=1)` | `attempt > 0` 时跳过刚才导致失败的旧录制，直接由模型重新执行 |
| 单步跳过缓存 | `session.agent.act(..., cache=False)` | 仅当前一步实时走模型，不影响会话内其他步骤 |

::: tip 缓存目录与证据目录应分开管理
- 建议把 `.e2e/cache` 纳入版本管理或 CI 缓存恢复（文件中不含 Secret 明文）。
- 不要把 `.e2e/evidence`（含步骤日志、截图、录屏）提交到 Git；仓库的 `.gitignore` 默认已忽略 `.e2e/`。
- 注意：**模型断言（`assert_` / `wait_for`）始终实时执行**，缓存节省的是 `act()` 的操作决策开销，而不是跳过验证。
:::

## Secret、动态参数与隐私 {#secret-动态参数与隐私}

### 使用 `Secret` 隔离密码与令牌

绝对不要把密码直接拼进自然语言指令字符串。请用 `Secret` 通过 `params` 传入：

```python
import os
from e2e_web import Secret

session.agent.act(
    "使用测试账号密码登录系统",
    {
        "password": Secret("password", os.environ["TEST_PASSWORD"], purpose="password"),
    },
)
```

`Secret` 的安全保证：
- **模型看不到明文**：发给模型的请求里只包含名称和用途（如 `password`），明文只在浏览器填表边界由 SDK 直接填入。
- **目标类型校验**：`purpose="password"` 只允许填入真正的密码输入框；通用敏感值使用默认 `purpose="credential"`。
- **全链路自动脱敏**：已登记的 Secret（长度需 `>= 6` 字符）会自动从页面观察、动作历史、错误信息、`steps.json` 和 `ai-trace.json` 中抹除；缓存文件只保存 Secret 名称，回放时仍要求调用方重新传入。
- **截图自动遮罩**：自有浏览器会话截图会自动遮罩密码框、一次性验证码框（`autocomplete="one-time-code"`）和填过 Secret 的控件；注册 Secret 时会自动禁用 Agent 视觉截图。

### 使用 `Unique` 复用动态数据录制

当用例每次运行都需要生成不同的唯一名称（例如带时间戳的用户名、工单标题）时，用 `Unique` 包装参数值：

```python
import uuid
from e2e_web import Unique

run_tag = f"order-{uuid.uuid4().hex[:8]}"
session.agent.act(
    "创建标题为 {title} 的工单并保存",
    {"title": Unique(run_tag)},
)
```

录制时，SDK 会把本次随机值替换为模板槽位；下次传入新的 `Unique(...)` 仍能命中同一份录制并自动填入新值。

## 证据、录屏与调试 {#证据-录屏与调试}

在 `web.session()` 中开启证据和录屏，失败排查会轻松很多：

```python
with Web() as web, web.session(
    name="checkout",
    app_identity="shop",
    executor=model,
    artifacts_dir=".e2e/evidence/checkout",
    trace_models=True,            # 额外输出脱敏后的 ai-trace.json
    video="retain-on-failure",    # 仅在用例失败时保留录屏文件
) as session:
    ...
```

### 会话产物说明

| 产物 / 属性 | 开启方式 | 用途 |
| --- | --- | --- |
| `steps.json` | `artifacts_dir="..."` | 记录每一步的指令、动作数、耗时、缓存命中详情、页面控制台/网络错误（`app_log`）和推理摘要 |
| `ai-trace.json` | 同时设 `artifacts_dir` 与 `trace_models=True` | DevTools 兼容格式的模型交互轨迹（已脱敏，省略二进制截图） |
| 失败录屏 `.webm` | `video="retain-on-failure"`（或 `"on"`） | 录制页面执行过程；用例正常结束时自动删除文件，失败时保留 |
| `session.total_usage` | 自动汇总 | 查看整场会话的输入/输出 Token、缓存写入量及估算费用（配合 `price_per_mtok`） |
| `session.screenshot(path)` | 随时手动调用 | 在关键检查点保存带敏感字段遮罩的截图 |

::: warning 录屏与 Secret 注意事项
视频流无法逐帧做字段遮罩。如果你的用例既要录屏又要填 `Secret`，请先停止录屏（`session.stop_video()`），再登记或填充 `Secret`。
:::

需要查看缓存算法、终态校验和底层策略细节，请阅读 [SDK 使用参考 — 缓存、CI 和证据](/usage#缓存ci-和证据)。
