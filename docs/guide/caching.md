# 缓存与隐私

让 AI 自动化在 CI 中高速、稳定、安全运行的三项内置机制：**语义锚点缓存**、**`Secret` / `Unique` 治理** 与 **统一证据链**。

## 语义锚点缓存

`session.agent.act()` 执行成功后，动作会转成基于 `role` / 名称 / `test_id` / 容器的**语义锚点录制**，而非脆弱的节点 ID：

1. **执行暂存**：首次运行由 AI 完成操作并暂存内存。
2. **断言确认落盘**：后续任意验证通过（`expect` / `expect_soft` / `expect_poll` / `verify` / `wait_for_url` / `agent.assert_` / `agent.wait_for`），退出会话时写入 `.e2e/cache`。
3. **再次运行零决策回放**：命中缓存时直接按锚点回放并校验起止路由与终态，不调用模型。
4. **页面微调自愈**：本地 `read-write` 下回放失配时，自动把已执行前缀交接给 AI 续跑并刷新录制。

::: warning 为什么缓存没保存？
单独调用 `act()` 或 `extract()` 不会落盘。必须在后面接至少一个断言或等待确认。
:::

| 场景 | 配置 | 行为 |
| --- | --- | --- |
| 本地开发 | `CacheConfig(directory=".e2e/cache")` | 默认 `read-write`，命中回放，失配自愈更新 |
| CI 常规回归 | 同上（环境 `CI=true`） | 自动切为 `read-only`，不改写文件，失配时允许模型兜底 |
| CI 严格防漂移 | `CacheConfig(directory=".e2e/cache", strict=True)` | 强制只读，录制过期直接报 `REPLAY_STALE` |
| 失败用例重试 | `CacheConfig(directory=".e2e/cache", attempt=1)` | `attempt > 0` 跳过旧录制，直接由 AI 重跑 |
| 单步跳过缓存 | `session.agent.act(..., cache=False)` | 仅当前步实时走模型 |

::: tip 目录管理
`.e2e/cache` 不含 `Secret` 明文，可提交或由 CI 缓存；`.e2e/evidence` 含日志、截图与录屏，请保持忽略。`assert_` / `wait_for` 始终实时执行。
:::

## Secret 与 Unique {#secret-与-unique}

### `Secret` 隔离敏感值

不要把密码拼进指令字符串，统一用 `Secret` 传入：

::: code-group

```python [AI 语义模式]
import os
from e2e_web import Secret

session.agent.act(
    "使用测试账号密码登录系统",
    {"password": Secret("password", os.environ["TEST_PASSWORD"], purpose="password")},
)
```

```python [传统确定性模式]
import os
from e2e_web import Secret

session.screen.get_by_label("密码").fill(
    Secret("password", os.environ["TEST_PASSWORD"], purpose="password")
)
```

:::

- **模型不可见**：请求仅含名称与用途，明文只在浏览器填表边界解析（`purpose="password"` 仅允许填入密码框）。
- **全链路脱敏**：已登记的 `Secret`（长度需 `>= 6`）自动从观察、历史、报错、`steps.json` 与 `ai-trace.json` 抹除；缓存只存名称。
- **截图遮罩**：截图自动遮罩密码框、一次性验证码框及填过 `Secret` 的控件；登记 `Secret` 后自动禁用 Agent 视觉截图。

### `Unique` 复用动态数据缓存

每次运行不同的随机名称（时间戳 / UUID 等）用 `Unique` 包装，即可跨运行命中同一份录制：

```python
import uuid
from e2e_web import Unique

session.agent.act(
    "创建标题为 {title} 的工单并保存",
    {"title": Unique(f"order-{uuid.uuid4().hex[:8]}")},
)
```

## 证据与录屏 {#证据与录屏}

AI 步骤与确定性步骤统一输出到同一份证据目录：

```python
with Web() as web, web.session(
    name="checkout",
    app_identity="shop",
    executor=model,
    artifacts_dir=".e2e/evidence/checkout",
    trace_models=True,            # 输出脱敏后的 ai-trace.json
    video="retain-on-failure",    # 仅失败时保留录屏
) as session:
    ...
```

| 产物 / 属性 | 开启方式 | 说明 |
| --- | --- | --- |
| `steps.json` | `artifacts_dir="..."` | 步骤明细、耗时、缓存命中、页面控制台/网络错误（`app_log`） |
| `ai-trace.json` | `artifacts_dir` + `trace_models=True` | DevTools 兼容的脱敏模型交互轨迹 |
| 失败录屏 `.webm` | `video="retain-on-failure"` | 通过自动清理，失败自动保留 |
| `session.total_usage` | 自动汇总 | Token 用量与估算费用（配合 `price_per_mtok`） |

::: warning 录屏与 Secret
视频无法逐帧遮罩；若同时需要录屏与填 `Secret`，请先调用 `session.stop_video()` 再登记或填充。
:::

底层策略与终态校验细节见 [SDK 参考 — 缓存、CI 和证据](/usage#缓存ci-和证据)。
