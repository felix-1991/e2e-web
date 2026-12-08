# 用自然语言操作页面

当页面流程较长、控件结构频繁调整，或你想按业务意图描述测试步骤时，可以给会话传入模型执行器（`executor`），通过 `session.agent` 用自然语言操作页面、等待异步状态、做语义断言以及按 JSON Schema 提取数据。

## 工作原理

默认情况下，`e2e-web` **不会盲目把整屏截图发给模型**，而是提取页面的**结构化语义观察树**（角色、标签、状态、表格行/列表项层级、iframe 边界与弹窗事件），再交给模型决策下一步动作。

- **速度快、Token 省**：纯文本模型（如 DeepSeek）即可直接驱动绝大多数 Web 页面。
- **按需启用视觉**：遇到图标按钮、画布或复杂排版时，可开启 `vision=True` 或 `vision="on_demand"`（模型觉得语义信息不够时主动申请截图）。
- **可沉淀为缓存**：经断言验证通过的操作步骤会自动录制，后续运行可复用回放，详见 [缓存、证据与隐私](/guide/caching)。

## 什么时候该用哪个方法？

| 我想做什么 | 推荐方法 | 说明 |
| --- | --- | --- |
| 执行多步操作直到达到目标状态 | `session.agent.act()` | 最常用；内部自动循环观察与执行，直到模型判定完成 |
| 只执行单个动作后立即返回 | `session.agent.act_once()` | 适合执行一次点击/填表后，立刻接确定性断言 |
| 等待页面出现某种异步状态 | `session.agent.wait_for()` | 静止页面只在本地观察，发生变化时才调用模型，节省费用 |
| 用自然语言检查页面是否符合预期 | `session.agent.assert_()` | 失败抛出 `AssertionFailed`；传 `explore=True` 可自动滚动取证 |
| 读取页面信息并按结构返回 | `session.agent.extract()` | 支持纯文本、JSON Schema 或 Pydantic v2 模型类 |
| 精确核对已知控件的值、文本或 URL | `session.expect()` | **不消耗模型调用**，快且确定，推荐与 `act()` 搭配使用 |

## 1. 选择并配置模型执行器

SDK 启动时会自动读取当前工作目录的 `.env`（进程环境变量优先级更高）。根据你使用的服务，选择下面对应的一种配置即可：

::: code-group

```dotenv [DeepSeek（内置执行器）]
# .env（DeepSeekExecutor 自动读取）
DEEPSEEK_API_KEY=your-deepseek-api-key
DEEPSEEK_MODEL=deepseek-flash
# 可选：自定义网关地址，不要加 /chat/completions 后缀
# DEEPSEEK_BASE_URL=https://api.deepseek.com
```

```dotenv [OpenAI / 兼容 Chat Completions 网关]
# .env（ChatCompletionsExecutor 自动读取）
# 注意：必须填写包含 /chat/completions 的完整路径
E2E_MODEL_ENDPOINT=https://api.openai.com/v1/chat/completions
E2E_MODEL=your-model-id
E2E_MODEL_API_KEY=your-api-key
```

```python [自定义 Python 模型 SDK]
from e2e_web import FunctionExecutor

def decide(request, *, timeout):
    # 接入公司内部模型或任意 Python SDK，遵守 timeout 并返回决策 JSON 字典
    return your_model_sdk.decide(request, timeout=timeout)

executor = FunctionExecutor(decide)
```

:::

::: warning 常见路径配置区分
- `DEEPSEEK_BASE_URL` 填**基础地址**（如 `https://api.deepseek.com`），SDK 会自动拼接 `/chat/completions`。
- `E2E_MODEL_ENDPOINT` 必须填**完整请求地址**（必须以 `/chat/completions` 结尾）。
:::

### 快速体验：用 DeepSeek 跑内置表单

如果你已经克隆了仓库，可以直接运行内置示例验证配置是否通畅（无需外网测试站点）：

```bash
cp -n examples/deepseek.env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL
python examples/deepseek_example.py
```

终端打印 `Task completed and verified.` 即表示模型接入成功。在自己的脚本中使用 `DeepSeekExecutor()` 即可创建同名执行器。

## 2. 完整实战：站内搜索与结构化提取

在脚本所在目录创建 `.env`（填入兼容接口地址或改用 `DeepSeekExecutor()`），并将 `APP_URL` 替换为你的目标搜索页：

<!--@include: ../../README.md#agent-environment-->

将以下代码保存为 `search.py` 并运行 `python search.py`：

<!--@include: ../../README.md#agent-search-example-->

这段代码完整展示了推荐的 Agent 使用闭环：

1. **`act` + `params`**：把业务数据放进 `search_params` 参数字典，指令模板复用同一份缓存键。
2. **`wait_for`**：等待异步结果渲染完成，避免在加载动画期间误判。
3. **`assert_`**：独立核对搜索结果是否满足预期，同时**确认前面 `act` 的录制写入缓存**。
4. **`extract` + `schema`**：按 JSON Schema 返回结构化列表（同样支持传 Pydantic v2 模型类）。
5. **`artifacts_dir`**：会话结束后，在 `.e2e/evidence/search/steps.json` 中可查看每一步动作、耗时与 Token 用量。

## 3. 写好自然语言指令的 4 条经验

1. **写明「操作对象」和「完成条件」**
   - 推荐：`"在站内搜索框输入 {query} 并提交搜索，直到打开搜索结果页。"`
   - 避免：`"搜一下分布式系统"`（完成边界模糊，模型容易提前结束或多余点击）。
2. **把变化的数据放进 `params`，不要硬编码进指令文本**
   - 使用 `{query}` 占位符传参，既方便参数化测试，也能配合 `Unique(...)` 复用缓存录制。
3. **把「操作」和「验证」拆成两步**
   - 先用 `act()` 完成交互，再单独用 `assert_()` 或 `session.expect()` 检查结果；只有独立的断言通过后，录制才会正式落盘。
4. **敏感信息用 `Secret`，随机数据用 `Unique`**
   - 密码、Token 必须用 `Secret("password", value, purpose="password")` 传入，模型永远看不到明文；每次运行不同的随机名称（如订单号、测试账号名）用 `Unique(value)` 包装，保证多次运行命中同一缓存。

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

## 4. 进阶模型选项速览

- **开启视觉模式**：支持图像的模型可在 `.env` 设置 `E2E_VISION=true`（使用 DeepSeek 时同时设 `DEEPSEEK_SUPPORTS_VISION=true`），或在单次调用传 `vision=True` / `vision="on_demand"`。
- **使用原生函数调用**：支持 OpenAI 风格 Function Calling 的模型可传 `DeepSeekExecutor(native_tools=True)` 或 `ChatCompletionsExecutor(..., native_tools=True)`。
- **动作模型与判断模型分离**：在 `web.session(..., executor=fast_model, judge=strong_model)` 中，可以为 `assert_` / `wait_for` / `extract` 单独指定判断模型。
- **控制预算与费用估算**：通过 `AgentConfig(timeout=120, max_actions=30, max_input_tokens=64000)` 限制上限，给执行器传 `price_per_mtok=(输入单价, 输出单价)` 后，可在 `session.total_usage` 中查看整场估算费用。

更多执行器参数与协议细节，请参考 [SDK 使用参考 — Agent 与模型](/usage#agent-与模型) 和 [DeepSeek 模型配置](/usage#deepseek-模型配置)。
