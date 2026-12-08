# AI 语义模式

`e2e-web` 默认提取页面的**结构化语义树**（角色、名称、状态、行/列表层级、iframe 与弹窗事件）并采用**有状态增量更新（`changes`）**，不盲目每步截大图。

| 对比项 | 传统 Playwright | 纯截图视觉 Agent | `e2e-web` AI 语义模式 |
| --- | --- | --- | --- |
| 定位方式 | 手写选择器 | 每步截大图估坐标 | **结构化语义树 + 增量 diff**，按需视觉 |
| 模型成本 | 无 | 需高价视觉模型 | **纯文本模型（如 DeepSeek）即可胜任** |
| 抗改版能力 | 弱 | 较强但易受布局影响 | **强**，支持语义锚点缓存与自愈 |
| CI 稳定性 | 高 | 波动大 | **缓存回放确定性高**，可与传统代码混用 |

随时调用 `print(session.screen.tree())` 可查看模型实际收到的精简语义结构：

```text
page url="https://shop.example/cart" title="购物车"
  heading "购物车 (2)"
  row "机械键盘 K8 · ¥499 · 有货"
    spinbutton "数量" value="1"
    button "移除"
  button "去结算"
```

## 配置模型

SDK 自动读取当前工作目录的 `.env`（进程环境变量优先）：

::: code-group

```dotenv [DeepSeek]
DEEPSEEK_API_KEY=your-deepseek-api-key
DEEPSEEK_MODEL=deepseek-flash
# 基础地址，不要加 /chat/completions
# DEEPSEEK_BASE_URL=https://api.deepseek.com
```

```dotenv [OpenAI / 兼容网关]
# 必须填写包含 /chat/completions 的完整路径
E2E_MODEL_ENDPOINT=https://api.openai.com/v1/chat/completions
E2E_MODEL=your-model-id
E2E_MODEL_API_KEY=your-api-key
```

```python [自定义 Python SDK]
from e2e_web import FunctionExecutor

def decide(request, *, timeout):
    return your_model_sdk.decide(request, timeout=timeout)

executor = FunctionExecutor(decide)
```

:::

::: warning 路径差异
`DEEPSEEK_BASE_URL` 填基础地址（SDK 自动拼接 `/chat/completions`）；`E2E_MODEL_ENDPOINT` 必须填完整 `/chat/completions` 路径。
:::

## 核心原语（从最简用法开始）

| 方法 | 用途 |
| --- | --- |
| `session.agent.act(instruction, params)` | 多步自然语言操作，直到满足完成条件；经断言确认后自动缓存 |
| `session.agent.act_once(instruction, params)` | 仅执行单个动作即返回，方便紧接确定性断言 |
| `session.agent.wait_for(instruction, params)` | 等待异步状态；页面静止时不调用模型，变化时才判断 |
| `session.agent.assert_(instruction, params)` | 自然语言语义断言；传 `explore=True` 支持长页滚动取证 |
| `session.agent.extract(instruction, schema)` | 提取页面信息，默认返回 `str`，也支持 Pydantic 或 JSON Schema |
| `session.agent.explore(goal)` | 按目标自主探索页面并收集问题发现（`ExploreResult`） |

最简闭环只需几行：

```python
session.agent.act("在搜索框输入 {query} 并提交", {"query": "分布式系统"})
session.agent.wait_for("结果列表加载完成", timeout=15)
session.agent.assert_("列表至少显示一条与 {query} 相关的结果", {"query": "分布式系统"})
title = session.agent.extract("提取第一条结果的标题")  # 默认返回 str
```

需要检查长页面顶部和底部时，给 `assert_()` 加上 `explore=True` 自动滚动取证：

```python
session.agent.assert_("顶部显示「配送区域：华南」，底部页脚显示「配送总览结束」", explore=True)
```

## 数据提取：从默认 `str` 到复杂结构

`session.agent.extract()` 按需求复杂度由浅入深使用，不必一开始就手写冗长的 JSON Schema：

::: code-group

```python [1. 默认文本（返回 str）]
# 不传 schema 时，默认返回 str
order_no = session.agent.extract("提取页面显示的订单编号")
status = session.agent.extract("提取当前配送状态")
```

```python [2. 简洁基础类型]
# 数值、布尔或简单列表，一行 JSON Schema 即可
price = session.agent.extract("提取应付总金额", schema={"type": "number"})
in_stock = session.agent.extract("当前商品是否有货", schema={"type": "boolean"})
tags = session.agent.extract("提取全部商品标签", schema={"type": "array", "items": {"type": "string"}})
```

```python [3. 简洁结构化（Pydantic v2，推荐）]
from pydantic import BaseModel


class OrderSummary(BaseModel):
    item: str
    total: float


# 直接传 Pydantic 模型类，返回校验后的模型实例
summary = session.agent.extract("提取商品名称和应付总金额", schema=OrderSummary)
print(summary.item, summary.total)
```

```python [4. 复杂嵌套结构（JSON Schema）]
result_schema = {
    "type": "array",
    "maxItems": 3,
    "items": {
        "type": "object",
        "properties": {"title": {"type": "string"}, "url": {"type": "string"}},
        "required": ["title", "url"],
    },
}
items = session.agent.extract("提取前三条搜索结果", schema=result_schema)
```

:::

## 完整端到端示例（含缓存、证据与嵌套提取）

准备 `.env`（使用 DeepSeek 时将下面代码中的 `ChatCompletionsExecutor()` 改为 `DeepSeekExecutor()`）：

<!--@include: ../../README.md#agent-environment-->

保存为 `search.py` 并运行 `python search.py`：

<!--@include: ../../README.md#agent-search-example-->

## 指令编写建议

1. **写明操作对象与完成条件**：推荐 `"在搜索框输入 {query} 并提交，直到打开结果页"`，避免模糊的 `"搜一下..."`。
2. **动态数据放进 `params`**：用 `{query}` 占位符传参，指令模板稳定才能复用缓存。
3. **操作与验证拆分**：`act()` 后接 `assert_()` 或 `session.expect()`，录制才会落盘。
4. **敏感值用 `Secret`，随机值用 `Unique`**：密码绝不暴露给模型，随机名称也能命中同一缓存：

```python
import os
from e2e_web import Secret, Unique

session.agent.act(
    "使用账号密码登录，然后创建名为 {project} 的新项目",
    {
        "password": Secret("password", os.environ["TEST_PASSWORD"], purpose="password"),
        "project": Unique(f"demo-{run_id}"),
    },
)
```

## 进阶选项

- **按需视觉**：图标/画布场景传 `vision="on_demand"`（语义不足时模型主动申请截图），或全局设 `E2E_VISION=true`（DeepSeek 需同时设 `DEEPSEEK_SUPPORTS_VISION=true`）。
- **原生函数调用**：支持 Function Calling 的模型传 `native_tools=True`。
- **双模型分离**：`web.session(..., executor=fast_model, judge=strong_model)` 让快模型执行动作、强模型负责断言与提取。
- **预算与费用**：用 `AgentConfig(timeout=120, max_actions=30, max_input_tokens=64000)` 控上限；执行器传 `price_per_mtok=(in_price, out_price)` 后可在 `session.total_usage` 读取估算费用。

更多协议与自定义工具（`define_tool`）见 [SDK 参考 — Agent 与模型](/usage#agent-与模型)。
