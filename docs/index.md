---
layout: home

hero:
  name: e2e-web
  text: AI 语义驱动的 Python 网页自动化 SDK
  tagline: 基于同步 Playwright：用结构化语义树让 AI 理解并操作页面，同时无缝结合传统定位断言与语义缓存回放。
  image:
    src: /logo.svg
    alt: e2e-web
  actions:
    - theme: brand
      text: 快速开始
      link: /guide/quickstart
    - theme: alt
      text: AI 语义模式
      link: /guide/agent
    - theme: alt
      text: SDK 参考
      link: /usage

features:
  - icon: 🤖
    title: AI 语义树驱动
    details: 默认发送结构化语义树与增量 diff，纯文本模型即可稳定执行 act / wait_for / assert_ / extract，复杂场景按需视觉。
    link: /guide/agent
    linkText: AI 语义模式
  - icon: 🧩
    title: AI + 工程自由混合
    details: 同一会话内混用自然语言与 session.screen / session.expect / 原生 session.page，完全沿用既有 Playwright 习惯。
    link: /guide/locators
    linkText: 定位与页面控制
  - icon: ⚡
    title: 语义缓存与自愈回放
    details: 断言确认后的 AI 动作自动沉淀为语义锚点缓存，CI 零决策高速回放，页面微调时本地自动自愈。
    link: /guide/caching
    linkText: 缓存与隐私
  - icon: 🧪
    title: 无缝接入测试框架
    details: 直接用于 pytest、unittest，或通过 Web.attach(page) 零改造增强现有 pytest-playwright 用例。
    link: /guide/testing
    linkText: 接入测试框架
  - icon: 🔒
    title: Secret 隔离脱敏
    details: 密码与令牌绝不发给模型，仅在填表边界解析，日志、缓存、历史与截图全链路脱敏遮罩。
    link: /guide/caching#secret-与-unique
    linkText: 隐私机制
  - icon: 📽️
    title: 统一证据链
    details: AI 与确定性步骤统一产出 steps.json、页面控制台/网络日志、脱敏 ai-trace.json 与失败录屏。
    link: /guide/caching#证据与录屏
    linkText: 证据与调试
---

<div class="home-section">
  <div class="home-section-header">
    <h2>三种用法，一套会话</h2>
    <p>先用 AI 语义模式表达业务意图，再结合确定性工程控制；无需模型时也可沿用传统写法。</p>
  </div>

::: code-group

```python [AI 语义模式]
from e2e_web import DeepSeekExecutor, Web

with Web() as web, web.session(
    name="search",
    app_identity="my-app",
    executor=DeepSeekExecutor(),
) as session:
    session.goto("https://your-app.example/search")
    session.agent.act("在搜索框输入 {query} 并提交", {"query": "分布式系统"})
    session.agent.assert_("结果列表中至少包含一条与 {query} 相关的条目", {"query": "分布式系统"})
    top_title = session.agent.extract("提取第一条结果的标题")  # 默认返回 str
```

```python [AI + 工程混合（推荐）]
from e2e_web import CacheConfig, DeepSeekExecutor, Web

with Web() as web, web.session(
    name="checkout",
    app_identity="shop",
    base_url="https://shop.example",
    executor=DeepSeekExecutor(),
    cache=CacheConfig(directory=".e2e/cache"),
) as session:
    # 固定入口：确定性操作，0 Token
    session.goto("/catalog")
    # 复杂多步交互：交给 AI 语义模式
    session.agent.act("筛选有货的机械键盘，将第一件加入购物车并去结算")
    # 关键结果：确定性断言精确核对，并自动锁定上一步 AI 缓存
    session.wait_for_url("/checkout")
    session.expect(session.screen.get_by_role("heading")).to_have_text("订单确认")
```

```python [传统确定性模式]
from e2e_web import Web

# 零模型依赖，沿用熟悉的 Playwright 定位与断言
with Web() as web, web.session(name="profile", app_identity="my-app") as session:
    session.goto("https://your-app.example/profile")
    email = session.screen.get_by_label("Email")
    email.fill("demo@example.test")
    session.screen.get_by_role("button", "保存").click(timeout=5)
    session.expect(session.screen.get_by_role("status")).to_have_text("已保存")
```

:::

</div>

<div class="home-section">
  <div class="home-section-header">
    <h2>上手路线</h2>
  </div>
  <div class="home-paths">
    <a class="home-path-card" href="/guide/quickstart">
      <span class="home-path-step">01</span>
      <h3>快速开始</h3>
      <p>安装 Chromium，先跑通首个 AI 语义用例（附零 Key 传统示例）。</p>
      <span class="home-path-link">开始 →</span>
    </a>
    <a class="home-path-card" href="/guide/agent">
      <span class="home-path-step">02</span>
      <h3>AI 语义模式</h3>
      <p>语义树原理、act / wait_for / assert_ / extract 与按需视觉。</p>
      <span class="home-path-link">了解 →</span>
    </a>
    <a class="home-path-card" href="/guide/locators">
      <span class="home-path-step">03</span>
      <h3>定位、断言与提取</h3>
      <p>确定性定位、语义与工程断言、Python 类型结构化提取。</p>
      <span class="home-path-link">查看 →</span>
    </a>
    <a class="home-path-card" href="/guide/caching">
      <span class="home-path-step">04</span>
      <h3>缓存与工程落地</h3>
      <p>语义锚点回放、Secret 隐私隔离与 pytest / CI 接入。</p>
      <span class="home-path-link">接入 →</span>
    </a>
  </div>
</div>
