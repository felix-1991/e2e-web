---
layout: home

hero:
  name: e2e-web
  text: 精准定位与自然语言并行的 Python 网页自动化 SDK
  tagline: 基于同步 Playwright：既可以用定位器与断言稳定控制页面，也可以接入大模型用自然语言执行任务、验证结果并自动缓存回放。
  image:
    src: /logo.svg
    alt: e2e-web
  actions:
    - theme: brand
      text: 5 分钟快速上手
      link: /guide/quickstart
    - theme: alt
      text: 配置自然语言 Agent
      link: /guide/agent
    - theme: alt
      text: SDK 使用参考
      link: /usage

features:
  - icon: 🎯
    title: 确定性定位与断言
    details: 通过 session.screen 定位控件、使用秒级超时与自动等待，支持软断言、轮询断言和视觉截图基线。
    link: /guide/locators
    linkText: 了解定位与断言
  - icon: 🤖
    title: 自然语言驱动页面
    details: 接入 DeepSeek 或任意兼容 Chat Completions 的模型，用 act、wait_for、assert_、extract 描述业务流程。
    link: /guide/agent
    linkText: 接入 AI 模型
  - icon: ⚡
    title: 录制缓存与 CI 回放
    details: 本地自动录制经断言确认的语义动作，CI 启用只读或严格回放模式，降低模型开销并保持测试稳定。
    link: /guide/caching
    linkText: 查看缓存与 CI 实践
  - icon: 🧪
    title: 无缝融入测试框架
    details: 不绑定私有测试运行器，可直接用于 Python 脚本、pytest、unittest，也能通过 Web.attach() 借用已有 Page。
    link: /guide/testing
    linkText: 接入测试项目
  - icon: 🔒
    title: Secret 隔离与自动脱敏
    details: Secret 仅在填表边界解析，密码框与敏感信息自动脱敏并从观察、历史、日志和截图中隔离。
    link: /guide/caching#secret-动态参数与隐私
    linkText: 了解安全机制
  - icon: 📽️
    title: 完整证据链便于排错
    details: 自动记录 steps.json、页面控制台/网络日志、AI 交互轨迹和失败录屏，定位偶现问题有据可查。
    link: /guide/caching#证据-录屏与调试
    linkText: 查看调试与证据
---

<div class="home-section">
  <div class="home-section-header">
    <h2>30 秒看懂 e2e-web 的两种写法</h2>
    <p>可以从零模型依赖的确定性脚本起步，也可以在复杂交互中按需引入自然语言 Agent，两者能在同一个会话中自由混用。</p>
  </div>

::: code-group

```python [确定性定位（无需模型）]
from e2e_web import Web

with Web() as web, web.session(name="profile", app_identity="my-app") as session:
    session.goto("https://your-app.example/profile")
    email = session.screen.get_by_label("Email")
    email.fill("demo@example.test")
    session.screen.get_by_role("button", "保存").click()
    session.expect(session.screen.get_by_role("status")).to_have_text("已保存")
```

```python [自然语言 Agent]
from e2e_web import CacheConfig, DeepSeekExecutor, Web

model = DeepSeekExecutor()

with Web() as web, web.session(
    name="search",
    app_identity="my-app",
    executor=model,
    cache=CacheConfig(directory=".e2e/cache"),
    artifacts_dir=".e2e/evidence/search",
) as session:
    session.goto("https://your-app.example/search")
    session.agent.act("在搜索框输入 {query} 并提交搜索", {"query": "分布式系统"})
    session.agent.wait_for("搜索结果列表加载完成", timeout=15)
    session.agent.assert_("结果列表中至少包含一条与 {query} 相关的条目", {"query": "分布式系统"})
```

```python [混合模式（推荐）]
from e2e_web import DeepSeekExecutor, Secret, Web

with Web() as web, web.session(
    name="checkout",
    app_identity="shop",
    base_url="https://shop.example",
    executor=DeepSeekExecutor(),
) as session:
    # 1. 关键入口用确定性操作，快且稳
    session.goto("/login")
    session.fill_secret({"by": "label", "value": "密码"}, Secret("password", "s3cr3t!", purpose="password"))
    session.screen.get_by_role("button", "登录").click()

    # 2. 复杂多步交互交给 Agent，再用确定性断言确认结果与缓存
    session.agent.act("将第一件现货商品加入购物车并进入结算页")
    session.wait_for_url("/checkout")
    session.expect(session.screen.get_by_role("heading")).to_have_text("订单确认")
```

:::

</div>

<div class="home-section">
  <div class="home-section-header">
    <h2>按你的目标选择上手路径</h2>
    <p>不需要一次看完所有文档，选一条最贴近当前需求的主线即可跑通。</p>
  </div>
  <div class="home-paths">
    <a class="home-path-card" href="/guide/quickstart">
      <span class="home-path-step">路径 1 · 零配置跑通</span>
      <h3>第一次接触 e2e-web</h3>
      <p>安装 Python 依赖与 Chromium，用 10 行代码跑通首个本地表单用例，无需任何 API Key。</p>
      <span class="home-path-link">进入快速开始 →</span>
    </a>
    <a class="home-path-card" href="/guide/agent">
      <span class="home-path-step">路径 2 · 接入大模型</span>
      <h3>想用自然语言驱动网页</h3>
      <p>配置 DeepSeek 或兼容 Chat Completions 的服务，掌握 act / wait_for / assert_ / extract 的最佳实践。</p>
      <span class="home-path-link">配置自然语言 Agent →</span>
    </a>
    <a class="home-path-card" href="/guide/testing">
      <span class="home-path-step">路径 3 · 融入现有工程</span>
      <h3>已有 pytest 或 Playwright 项目</h3>
      <p>了解 pytest fixture、unittest 接入方式，或用 Web.attach() 直接增强现有的同步 Page。</p>
      <span class="home-path-link">查看测试项目集成 →</span>
    </a>
  </div>
</div>
