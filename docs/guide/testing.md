# 接入测试框架

`e2e-web` 不绑定私有测试运行器，可直接接入 `pytest`、`unittest` 或已有 `pytest-playwright` 项目。

## pytest

在 `conftest.py` 用 `scope="session"` 共享浏览器宿主与模型执行器，每个测试函数分配独立 `web.session(...)`。同一套件里可以并存 **AI 混合用例** 与 **传统确定性用例**：

::: code-group

```python [conftest.py]
from pathlib import Path
import pytest

from e2e_web import CacheConfig, DeepSeekExecutor, Web


@pytest.fixture(scope="session")
def web():
    with Web() as host:
        yield host


@pytest.fixture(scope="session")
def ai_model():
    return DeepSeekExecutor()


@pytest.fixture
def e2e_session(web, ai_model, request):
    evidence = Path(".e2e/evidence") / request.node.name
    with web.session(
        name=request.node.name,
        app_identity="my-app",
        executor=ai_model,
        cache=CacheConfig(directory=".e2e/cache"),
        artifacts_dir=evidence,
        video="retain-on-failure",
    ) as session:
        yield session
```

```python [test_checkout.py（AI + 工程混合）]
def test_delivery_region(e2e_session):
    e2e_session.goto("https://your-app.example/delivery")
    e2e_session.agent.act(
        "打开「配送设置」，将「配送区域」改为「{region}」并保存。",
        {"region": "华南"},
    )
    e2e_session.expect(e2e_session.screen.get_by_text("配送区域：华南")).to_be_visible()
```

```python [test_profile.py（传统确定性）]
def test_profile_form(web):
    with web.session(name="profile-form", app_identity="my-app") as session:
        session.page.set_content('<label>Email <input type="email"></label>')
        email = session.screen.get_by_label("Email")
        email.fill("demo@example.test")
        session.expect(email).to_have_value("demo@example.test")
```

:::

::: tip 并行运行（如 pytest-xdist）
Playwright 同步对象绑定创建它的线程，每个 worker / 线程需创建独立的 `Web()` 实例。
:::

## 已有 Playwright 项目（`Web.attach`）

已有 `pytest-playwright` 的同步 `page` fixture 时，无需重构基础设施，用 `Web.attach(page, ...)` 直接按需叠加 AI 或断言与证据能力：

::: code-group

```python [给老用例叠加 AI 能力]
from e2e_web import CacheConfig, DeepSeekExecutor, Web


def test_legacy_checkout(page):
    page.goto("https://your-app.example/cart")
    page.get_by_role("button", name="应用默认地址").click()

    with Web.attach(
        page,
        name="checkout-ai",
        app_identity="shop",
        executor=DeepSeekExecutor(),
        cache=CacheConfig(directory=".e2e/cache"),
        artifacts_dir=".e2e/evidence/checkout-ai",
    ) as session:
        session.agent.act("选择发票抬头为「个人」，勾选同意协议并提交订单")
        session.agent.assert_("页面显示订单提交成功并给出订单编号")
```

```python [零模型模式]
from e2e_web import Web


def test_profile_form(page):
    with Web.attach(page, name="profile", app_identity="profile-app") as session:
        session.page.set_content('<label>Email <input type="email"></label>')
        email = session.page.get_by_label("Email")
        email.fill("demo@example.test")
        session.expect(email).to_have_value("demo@example.test")
```

:::

::: info 生命周期边界
`Web.attach()` 只借用 `page`，退出时仅清理 SDK 自身监听器并落盘证据，不会关闭调用方的 `Page` / `Context` / `Browser`。
:::

## unittest

不传 `executor` 时同样可直接写纯确定性测试：

```python
import unittest

from e2e_web import CacheConfig, DeepSeekExecutor, Web


class DeliveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = Web()
        cls.web.__enter__()
        cls.model = DeepSeekExecutor()

    @classmethod
    def tearDownClass(cls):
        cls.web.close()

    def test_update_region(self):
        with self.web.session(
            name="delivery-region",
            app_identity="local-demo",
            executor=self.model,
            cache=CacheConfig(directory=".e2e/cache"),
        ) as session:
            session.goto("https://your-app.example/delivery")
            session.agent.act("将配送区域改为「华南」并保存")
            session.expect(session.screen.get_by_text("配送区域：华南")).to_be_visible()
```

也可直接运行仓库内置示例：`python -m pytest examples/pytest_example.py` 或 `python -m unittest examples.unittest_example`。

## 工程技巧

- **复用登录态**：在 `scope="session"` fixture 中登录一次并返回 `session.save_state(expires_in=3600)`，后续会话传 `storage_state=auth_state`。
- **自定义断言确认缓存**：`session.verify(lambda: assert_order_in_db(order_id), label="订单已落库")`。
- **结合失败重试**：配合 `pytest-rerunfailures` 等插件时传入 `CacheConfig(directory=".e2e/cache", attempt=retry_count)`，重试时自动跳过刚失败的旧录制改由 AI 重跑。

更多完整示例见 [examples/README.md](https://github.com/felix-1991/e2e-web/blob/main/examples/README.md)。
