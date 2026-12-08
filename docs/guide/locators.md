# 混合与定位

`e2e-web` 允许在同一个 `session` 中混用 **AI 语义模式** 与 **传统确定性代码**，也支持零模型依赖地沿用 Playwright 写法。

## AI + 工程混合模式

| 环节 | 推荐写法 | 原因 |
| --- | --- | --- |
| 固定登录、敏感密码 | `session.screen` + `Secret` | 0 Token、快且密码不出本地 |
| 动态多步交互、易变 UI | `session.agent.act()` | 抗 DOM 改版，首次跑通后自动缓存 |
| 精确数值、URL、像素回归 | `session.expect()` / `wait_for_url()` | 精确且**自动确认前置 AI 缓存落盘** |
| 语义验收、页面信息提取 | `agent.assert_()` / `extract()` | 省去复杂 DOM 解析与文本正则 |

先看最简混合用法，再按需加入接口拦截、敏感参数和结构化提取：

::: code-group

```python [基础混合（推荐起步）]
from e2e_web import CacheConfig, DeepSeekExecutor, Web

with Web() as web, web.session(
    name="checkout",
    app_identity="shop",
    base_url="https://shop.example",
    executor=DeepSeekExecutor(),
    cache=CacheConfig(directory=".e2e/cache"),
) as session:
    # 1. 固定入口：确定性跳页
    session.goto("/catalog")
    # 2. 复杂多步交互：交给 AI 语义模式
    session.agent.act("筛选有货的机械键盘，将第一件加入购物车并去结算")
    # 3. 精确验收：确定性断言（同时锁定上一步 AI 缓存）
    session.wait_for_url("/checkout")
    session.expect(session.screen.get_by_role("heading")).to_have_text("订单确认")
    # 4. 顺手提取文本（默认返回 str）
    order_no = session.agent.extract("提取页面显示的订单编号")
```

```python [完整工程示例（拦截 + Secret + Pydantic 提取）]
import os
import re
from pydantic import BaseModel
from e2e_web import CacheConfig, DeepSeekExecutor, Secret, Web


class OrderSummary(BaseModel):
    item: str
    total: float


with Web() as web, web.session(
    name="checkout-full",
    app_identity="shop",
    base_url="https://shop.example",
    executor=DeepSeekExecutor(),
    cache=CacheConfig(directory=".e2e/cache"),
    artifacts_dir=".e2e/evidence/checkout-full",
) as session:
    # 1. 拦截无关广告接口
    session.route("**/api/ads/**", lambda route: route.fulfill(json={"items": []}))

    # 2. 确定性登录 + Secret 填表（0 Token、全链路脱敏）
    session.goto("/login")
    session.screen.get_by_label("邮箱").fill("demo@example.test")
    session.screen.get_by_label("密码").fill(
        Secret("password", os.environ["TEST_PASSWORD"], purpose="password")
    )
    session.screen.get_by_role("button", "登录").click(timeout=5)
    session.wait_for_url("/catalog")

    # 3. AI 完成动态筛选与加购
    session.agent.act("筛选「有货」的机械键盘，将第一件加入购物车并去结算")

    # 4. 确定性验收并锁定 AI 缓存
    session.wait_for_url(re.compile(r"/checkout"))
    session.expect(session.screen.get_by_role("heading")).to_have_text("订单确认")

    # 5. Pydantic 结构化提取并接 Python 断言
    summary = session.agent.extract("提取商品名称与应付总金额", schema=OrderSummary)
    assert summary.total > 0
```

:::

## 沿用传统定位器

不传 `executor` 时，即可作为纯确定性 SDK 使用：

| 入口 | 说明 |
| --- | --- |
| `session.screen`（**推荐**） | 保留 Playwright 风格 API，额外提供秒级超时、`steps.json` 自动记录、闭合 Shadow DOM 支持、敏感字段保护与 CDP 重连安全。 |
| `session.page` | 原生同步 Playwright `Page`，既有代码零改动即可继续使用。 |

常用查询方法：

| 方法 | 示例 |
| --- | --- |
| `get_by_role(role, name)` | `screen.get_by_role("button", "提交")` |
| `get_by_label(text)` | `screen.get_by_label("电子邮箱")` |
| `get_by_placeholder(text)` | `screen.get_by_placeholder("搜索关键词")` |
| `get_by_text(text)` | `screen.get_by_text("订单已创建", exact=False)` |
| `get_by_test_id(value)` | `screen.get_by_test_id("checkout-btn")` |
| `get_by_display_value(value)` | `screen.get_by_display_value("华南")` |
| `locator(css)` / `frame_locator(css)` | `screen.frame_locator("iframe#billing").get_by_label("卡号")` |

范围限定支持 `filter(has=..., has_text=...)`、`.first`、`.last`、`.nth(i)`、`.or_()`：

```python
screen = session.screen
invoice = screen.get_by_role("row").filter(has_text="Invoice 42")
invoice.get_by_role("button", "Pay").click(timeout=4)
session.expect(invoice.get_by_role("status")).to_have_text("Paid")
```

## 确定性断言（兼作 AI 缓存确认门）

以下断言自带自动重试，通过时同时确认前置的 `agent.act()` 录制：

```python
# 1. 标准断言（失败抛 AssertionFailed，支持 .not_ 否定）
session.expect(screen.get_by_role("status")).to_have_text("已保存")
session.expect(screen.get_by_text("加载中")).not_.to_be_visible()
session.expect(session.page).to_have_url("https://your-app.example/dashboard")

# 2. 软断言（累计失败，退出会话或调用 assert_no_soft_errors() 时统一抛出）
session.expect_soft(screen.get_by_role("heading")).to_have_text("个人资料")
session.expect_soft(screen.get_by_label("昵称")).to_have_value("Ada")
session.assert_no_soft_errors()

# 3. 通用轮询断言
session.expect_poll(lambda: len(session.cookies()), timeout=5).to_equal(2)

# 4. 视觉截图基线（自动遮罩密码框与敏感字段；刷新基线传 update=True）
session.expect(session.screen).to_have_screenshot("baselines/profile.png", max_diff_ratio=0.01)

# 5. 包装自定义断言（同样确认前置 AI 录制）
session.verify(lambda: assert_order_created_in_db(order_id), label="订单已落库")
```

调用 `session.set_default_timeout(8.0)` 可统一调整当前会话的确定性操作默认超时（秒）。

## 页面控制

以下能力对后续 AI 步骤与传统步骤均生效：

```python
# 导航与弹窗（open_popup 支持自然语言指令或传统 lambda 触发）
session.goto("/orders")
popup = session.open_popup("点击第一条商品链接，在新标签页打开详情", name="product")
# popup = session.open_popup(lambda: screen.get_by_role("link", "查看详情").click(), name="product")
popup.close()

# 网络拦截与响应等待
unroute = session.route("**/api/profile", lambda route: route.fulfill(json={"name": "Ada"}))
resp = session.wait_for_response("**/api/orders", trigger=lambda: screen.get_by_role("button", "刷新").click())
unroute()

# 登录态复用（cookies + localStorage + IndexedDB）
state = session.save_state(expires_in=3600)
with web.session(name="orders", app_identity="my-app", storage_state=state, executor=model) as s2:
    s2.goto("https://your-app.example/orders")
```

完整底层 API 见 [SDK 参考 — 确定性操作与验证](/usage#确定性操作与验证)。
