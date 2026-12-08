# 定位器与确定性断言

即使不接入任何大模型，`e2e-web` 也提供了一套完整的确定性 Web 自动化能力。相比直接写零散的 Playwright 调用，通过 `session.screen` 和 `session.expect` 可以获得**秒级统一超时、自动步骤记录、敏感字段保护、闭合 Shadow DOM 支持以及 Agent 缓存确认**。

## `session.screen` 与 `session.page` 怎么选？

| 入口 | 特点与适用场景 |
| --- | --- |
| `session.screen`（**推荐首选**） | 自动记入 `session.steps` / `steps.json`、统一使用秒级超时、共享会话剩余预算、支持闭合 Shadow DOM 查询，且在 CDP 重连后仍可安全继续读取。 |
| `session.page` | 原生同步 Playwright `Page`，当你需要调用 Playwright 特有底层能力或复用既有代码时可随时使用。 |

## 常用定位器

`session.screen` 鼓励按用户可见语义定位控件，减少对脆弱 CSS 类名的依赖：

| 方法 | 典型用途 | 示例 |
| --- | --- | --- |
| `get_by_role(role, name)` | 按钮、链接、标题、表格行、状态提示 | `screen.get_by_role("button", "提交")` |
| `get_by_label(text)` | 带 `<label>` 或 `aria-label` 的输入框 | `screen.get_by_label("电子邮箱")` |
| `get_by_placeholder(text)` | 按占位符定位输入框 | `screen.get_by_placeholder("搜索关键词")` |
| `get_by_text(text)` | 按可见文本定位（默认精确匹配，可用 `exact=False` 或正则） | `screen.get_by_text("订单已创建", exact=False)` |
| `get_by_test_id(value)` | 按测试属性定位（默认 `data-testid`，可用 `Web(test_id_attribute=...)` 自定义） | `screen.get_by_test_id("checkout-btn")` |
| `get_by_display_value(value)` | 按表单控件当前显示的值定位 | `screen.get_by_display_value("华南")` |
| `locator(css)` | 兜底使用 CSS 选择器 | `screen.locator("form.login button[type=submit]")` |
| `frame_locator(css)` | 进入 `iframe` 内部继续链式定位 | `screen.frame_locator("iframe#billing").get_by_label("卡号")` |

### 组合筛选与范围限定

页面中出现多个同名按钮（例如表格里的「支付」「编辑」）时，推荐先定位到行容器，再向下查找：

```python
screen = session.screen

# 先找到包含 "Invoice 42" 的表格行，再点击该行里的 Pay 按钮
invoice = screen.get_by_role("row").filter(has_text="Invoice 42")
invoice.get_by_role("button", "Pay").click(timeout=4)
session.expect(invoice.get_by_role("status")).to_have_text("Paid")

# 进入 iframe 操作控件
billing = screen.frame_locator("iframe#billing")
billing.get_by_label("Email").fill("demo@example.test")
```

你还可以用 `.first`、`.last`、`.nth(i)`、`.or_(other)` 以及 `filter(has=..., has_text=...)` 精确缩小范围。需要排查当前页面到底有哪些语义节点时，直接打印 `session.screen.tree()` 即可。

## 四类确定性断言

`e2e-web` 的所有断言都自带自动轮询与重试，并且在通过时会自动**确认之前的 `agent.act()` 缓存录制**。

### 1. 标准断言：`session.expect()`

断言失败时立即抛出 `AssertionFailed`（同时是 `AssertionError` 的子类，pytest / unittest 可直接识别）：

```python
# 控件断言
session.expect(screen.get_by_role("status")).to_have_text("已保存")
session.expect(screen.get_by_label("邮箱")).to_have_value("demo@example.test")
session.expect(screen.get_by_role("button", "提交")).to_be_enabled()

# 否定断言（使用 .not_）
session.expect(screen.get_by_text("加载中")).not_.to_be_visible()

# 页面级断言
session.expect(session.page).to_have_url("https://your-app.example/dashboard")
session.expect(session.page).to_have_title("控制台")
```

### 2. 软断言：`session.expect_soft()`

适合一次检查页面上的多个字段，失败时先累计错误而不立刻中断，最后统一报告：

```python
session.expect_soft(screen.get_by_role("heading")).to_have_text("个人资料")
session.expect_soft(screen.get_by_label("昵称")).to_have_value("Ada")

# 可提前检查，或在 with session 退出时自动统一抛出
session.assert_no_soft_errors()
```

### 3. 通用轮询断言：`session.expect_poll()`

用于轮询任意 Python 表达式（如 Cookie 数量、接口回包状态、元素计数），直到满足条件或超时：

```python
session.expect_poll(lambda: len(session.cookies()), timeout=5).to_equal(2)
session.expect_poll(lambda: screen.get_by_role("listitem").count(), timeout=8).to_be_greater_than_or_equal(3)
```

### 4. 视觉截图基线：`to_have_screenshot()`

支持对整页或指定控件进行像素级比对，且截图前会自动遮罩密码框与已登记的敏感字段：

```python
# 首次生成或需要刷新基线时传 update=True
session.expect(session.screen).to_have_screenshot("baselines/profile.png", max_diff_ratio=0.01)
session.expect(screen.get_by_role("navigation")).to_have_screenshot("baselines/nav.png", max_diff_pixels=20)
```

::: tip 设置统一默认超时
调用 `session.set_default_timeout(8.0)` 可以为该会话后续所有确定性操作和断言设置 8 秒默认超时；单次调用的 `timeout=...` 参数仍可按需覆盖。
:::

## 常用页面控制能力

### 导航、多标签与弹窗

```python
session.goto("/orders")                  # 基于 base_url 解析相对路径，默认等待 load
session.wait_for_url("/orders/1001")     # 等待 URL 匹配并确认前置录制

# 明确会打开新标签页的动作，用 open_popup 获取独立子会话
popup = session.open_popup(lambda: screen.get_by_role("link", "查看详情").click(), name="detail")
print(popup.page.title())
popup.close()
```

### 网络请求拦截与响应等待

```python
# 拦截接口并返回模拟数据
unroute = session.route("**/api/profile", lambda route: route.fulfill(json={"name": "Ada"}))

# 触发动作并等待指定接口响应
resp = session.wait_for_response("**/api/orders", trigger=lambda: screen.get_by_role("button", "刷新").click())
data = resp.json()

unroute()  # 幂等注销
```

### 保存与复用登录态

避免每个用例重复走登录页，可在登录后保存状态并在新会话直接注入：

```python
# 登录后保存快照（包含 cookies、localStorage 与 IndexedDB）
state = session.save_state(expires_in=3600)

# 在后续会话中直接复用
with web.session(name="orders", app_identity="my-app", storage_state=state) as s2:
    s2.goto("https://your-app.example/orders")
```

::: tip 更多进阶能力
需要了解 `evaluate()`、文件下载、原生对话框 `on_dialog()`、媒体仿真、Cookie 管理与完整 API 细节，请查阅 [SDK 使用参考 — 确定性操作与验证](/usage#确定性操作与验证)。
:::
