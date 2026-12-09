# 断言与等待

在 `e2e-web` 中，**断言与等待**不仅负责验证页面状态，也是 **AI 缓存落盘的确认门**：前置的 `session.agent.act()` 只有在后续断言或等待通过后，才会将语义锚点录制写入缓存。

## 怎么选：语义断言 vs 确定性断言 vs 等待

| 场景 | 推荐 API | 特点 |
| --- | --- | --- |
| 精确文本、属性、URL、数量、像素回归 | `session.expect()` / `session.wait_for_url()` | 零 Token、毫秒级自动重试、最稳 |
| 多项检查收集全部失败而非遇错即停 | `session.expect_soft()` | 统一在 `assert_no_soft_errors()` 或退出会话时抛出 |
| 轮询接口、Cookie 或任意 Python 条件 | `session.expect_poll()` | 同步轮询，适合非 DOM 状态 |
| 数据库/接口等自定义业务验收 | `session.verify()` | 包装任意回调并触发前置 AI 缓存确认 |
| 异步页面加载、列表渲染完成 | `session.agent.wait_for()` | 静止页零 Token，仅在语义树/画面变化时调用模型 |
| 语义级、跨区域或主观视觉验收 | `session.agent.assert_()` | 无需手写选择器；`explore=True` 自动滚动长页取证 |

---

## 语义断言：`session.agent.assert_()`

适合表达业务级预期，例如「列表至少显示一条与搜索词相关的结果」「页面没有报错提示且金额已更新」。

```python
# 基础语义断言（支持 params 模板参数）
session.agent.assert_(
    "搜索结果列表至少显示一条与 {query} 相关的条目",
    {"query": "分布式系统"},
    timeout=15,
)

# 留存断言截图证据（保存到 artifacts_dir，失败时附加到 AssertionFailed.screenshot）
session.agent.assert_("订单确认页显示成功状态与订单号", screenshot=True)
```

### 长页面自动滚动取证（`explore=True`）

默认 `assert_()` 只判断当前观察与视口内容；当预期跨越页头、长列表或页脚时，开启 `explore=True` 允许模型只读滚动取证（或调用只读项目工具）：

```python
session.agent.assert_(
    "顶部显示「配送区域：华南」，底部页脚显示「配送总览结束」",
    explore=True,
    max_actions=6,
    max_model_calls=4,
)
```

### 视觉断言与独立判断模型

- **按需/强制视觉**：图标状态、样式高亮、图表渲染等纯语义树看不到的状态，可单次传 `vision=True` 或 `vision="only"`。
- **双模型分离**：在 `web.session(..., executor=fast_model, judge=strong_model)` 中配置独立 `judge`，所有 `assert_()`、`wait_for()` 与 `extract()` 会自动走更精准的判断模型。
- **结果分级**：断言不成立抛 `AssertionFailed("ASSERTION_FAILED", ...)`；页面证据缺失或截断无法下结论时抛 `AssertionFailed("ASSERTION_INCONCLUSIVE", ...)`。

---

## 语义等待：`session.agent.wait_for()`

用于等待异步状态稳定（如搜索结果加载、导出任务完成、弹窗消失）：

```python
session.agent.wait_for("结果列表加载完成且骨架屏已消失", timeout=20, interval=1.5)
```

**节省 Token 的工作方式**：
1. 先实时判断一次，已满足直接返回；
2. 未满足时，页面静止期间**只在本地观察，不调用模型**；
3. 页面首次变化时立即判断，持续变化时按 `interval`（秒）节流；开启视觉时同时比较截图哈希。

---

## 确定性断言：`session.expect()`

确定性断言零 Token、自带自动重试，并且**通过时同样确认前置 `agent.act()` 的缓存录制**，适合作为混合模式的关键验收点。

::: code-group

```python [元素与页面断言]
screen = session.screen

# 自动等待直到文本匹配（失败抛 AssertionFailed）
session.expect(screen.get_by_role("status")).to_have_text("已保存")

# 使用 .not_ 否定断言
session.expect(screen.get_by_text("加载中")).not_.to_be_visible()

# 页面级 URL / 标题断言
session.expect(session.page).to_have_url("https://your-app.example/dashboard")
session.expect(session.page).to_have_title("控制台")
```

```python [软断言（expect_soft）]
screen = session.screen

# 软断言不会在第一处失败时立刻中断，而是累计全部失败
session.expect_soft(screen.get_by_role("heading")).to_have_text("个人资料")
session.expect_soft(screen.get_by_label("昵称")).to_have_value("Ada")
session.expect_soft(screen.get_by_role("status")).to_be_visible()

# 显式汇总抛出（或在退出 with session 块时自动检查）
session.assert_no_soft_errors()
```

```python [轮询与自定义验证]
# 轮询任意 Python 表达式直到满足条件
session.expect_poll(lambda: len(session.cookies()), timeout=5).to_equal(2)

# 包装数据库/接口等外部断言，同样自动确认前置 AI 缓存
session.verify(
    lambda: assert_order_created_in_db(order_id),
    label="订单已写入数据库",
)
```

```python [视觉截图基线]
# 自动遮罩密码框与敏感字段；首次或需要更新基线时传 update=True
session.expect(session.screen).to_have_screenshot(
    "baselines/profile.png",
    max_diff_ratio=0.01,
)
```

:::

::: tip 统一调整超时
调用 `session.set_default_timeout(8.0)` 可统一调整当前会话确定性定位与断言的默认超时（单位：秒）；AI 判断超时由 `AgentConfig(judgment_timeout=30)` 控制。
:::

---

## 与缓存录制的配合规则

- **会确认缓存落盘**：`agent.assert_()`、`agent.wait_for()`、`session.expect()`、`session.expect_poll()`、`session.verify()`、`session.wait_for_url()` 等。
- **不会确认缓存落盘**：单独调用 `agent.act()` 或 `agent.extract()` 不会把录制写入磁盘。详见 [缓存与隐私](/guide/caching)。

完整断言方法与匹配器列表见 [SDK 参考 — 确定性操作与验证](/usage#确定性操作与验证)。
