# 接入测试项目

`e2e-web` 刻意不捆绑私有的测试运行器或用例调度器。你可以把它作为普通 Python 库，无缝接入 `pytest`、`pytest-playwright` 或标准库 `unittest`。

## 1. 在 pytest 中使用（推荐）

最常见的实践是在 `conftest.py` 中用 `scope="session"` 共享同一个 `Web()` 浏览器进程，每个测试函数再创建独立的 `web.session(...)` 上下文——这样既启动快，又保证用例之间 Cookie 和存储完全隔离。

::: code-group

```python [conftest.py]
from pathlib import Path
import pytest

from e2e_web import CacheConfig, Web


@pytest.fixture(scope="session")
def web():
    with Web() as host:
        yield host


@pytest.fixture
def e2e_session(web, request):
    evidence = Path(".e2e/evidence") / request.node.name
    with web.session(
        name=request.node.name,
        app_identity="my-app",
        cache=CacheConfig(directory=".e2e/cache"),
        artifacts_dir=evidence,
        video="retain-on-failure",
    ) as session:
        yield session
```

```python [test_profile.py]
def test_profile_form(e2e_session):
    e2e_session.page.set_content('<label>Email <input type="email"></label>')
    email = e2e_session.screen.get_by_label("Email")
    email.fill("demo@example.test")
    e2e_session.expect(email).to_have_value("demo@example.test")
```

:::

运行测试：

```bash
python -m pytest -q test_profile.py
```

::: tip 并行运行测试（如 pytest-xdist）
Playwright 同步对象绑定创建它的线程。使用多进程或多线程并行时，请确保每个 worker / 线程各自创建独立的 `Web()` 实例，不要跨线程共享同一个 `Web` 或 `WebSession`。
:::

## 2. 借用已有的 Playwright Page

如果项目已经在使用 `pytest-playwright` 并提供同步 `page` fixture，不需要重写基础设施。用 `Web.attach(page, ...)` 可以直接把 `e2e-web` 的定位、断言、Agent 和证据能力叠加到现有 `page` 上：

<!--@include: ../../README.md#attach-example-->

::: info 生命周期边界
`Web.attach()` 只借用 `page`：当 `with` 退出或调用 `session.close()` 时，SDK 只会清理自己注册的监听器并落盘证据，**不会关闭**调用方的 `Page`、`Context` 或 `Browser`。
:::

## 3. 在 unittest 中使用

在 `unittest.TestCase` 中，可以在 `setUpClass` / `tearDownClass` 管理浏览器宿主，在单个测试方法中用 `with self.web.session(...)` 隔离会话：

```python
import unittest

from e2e_web import Web


class ProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = Web()
        cls.web.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.web.close()

    def test_fill_email(self):
        with self.web.session(name="profile", app_identity="local-demo") as session:
            session.page.set_content('<label>Email <input type="email"></label>')
            email = session.screen.get_by_label("Email")
            email.fill("demo@example.test")
            session.expect(email).to_have_value("demo@example.test")
```

仓库还提供了可接入模型的完整 `unittest` 集成示例，配置好 `.env` 后可直接运行：

```bash
python -m unittest examples.unittest_example
```

## 4. 工程化最佳实践

### 复用登录态，避免每个用例重复登录

在 `scope="session"` 的 fixture 中登录一次并调用 `save_state()`，后续测试会话通过 `storage_state=auth_state` 直接处于已登录状态：

```python
@pytest.fixture(scope="session")
def auth_state(web):
    with web.session(name="login-setup", app_identity="my-app") as session:
        session.goto("https://your-app.example/login")
        # 完成登录...
        return session.save_state(expires_in=3600)


def test_orders(web, auth_state):
    with web.session(name="orders", app_identity="my-app", storage_state=auth_state) as session:
        session.goto("https://your-app.example/orders")
        session.expect(session.screen.get_by_role("heading")).to_have_text("我的订单")
```

### 将既有断言接入缓存确认

如果项目里已经有封装好的断言函数（普通 `assert` 或第三方断言库），可以用 `session.verify()` 包一层，让它们也能确认前置的 `agent.act()` 录制：

```python
session.agent.act("提交订单并等待成功提示")
session.verify(lambda: assert_order_created_in_db(order_id), label="订单已落库")
```

### 结合失败重试（如 pytest-rerunfailures）

用例重试时，通过 `CacheConfig(attempt=retry_count)` 告知 SDK 这是第几次重试：当 `attempt > 0` 时，SDK 会跳过刚刚失败的旧录制，由模型直接重新操作，避免机械重复同一次失败。

更多可运行的完整项目示例，请参考仓库中的 [examples/README.md](https://github.com/felix-1991/e2e-web/blob/main/examples/README.md)。
