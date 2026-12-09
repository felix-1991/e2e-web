# 结构化提取

`session.agent.extract()` 用于从页面语义树（及可选截图）中提取结构化业务数据。你直接用**标准 Python 类型**声明期望结果，SDK 会自动将其编译为传输层 JSON Schema 发送给模型，并在本地按严格 JSON 语义校验、反序列化为强类型 Python 对象。

```python
def extract(
    instruction: str,
    schema: Any = None,
    *,
    params: dict[str, Any] | None = None,
    timeout: float | None = None,
    vision: VisionMode | None = None,
) -> Any: ...
```

## 快速上手：文本、基础类型与可选值

::: code-group

```python [1. 默认文本（str）]
# 不传类型时默认返回 str
order_no = session.agent.extract("提取页面显示的订单编号")
status = session.agent.extract("提取当前配送状态")
```

```python [2. 可选值（T | None）]
# 顶层允许 None：页面未找到该信息时直接返回 None，而不是抛 ASSERTION_INCONCLUSIVE
coupon = session.agent.extract("提取当前使用的优惠券码", str | None)
discount = session.agent.extract("提取立减金额", float | None)
```

```python [3. 标量、富类型与枚举]
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID


class OrderStatus(StrEnum):
    PAID = "paid"
    PENDING = "pending"


price = session.agent.extract("提取应付总金额", Decimal)         # -> Decimal
count = session.agent.extract("提取商品件数", int)                # -> int
in_stock = session.agent.extract("当前商品是否有货", bool)         # -> bool
order_date = session.agent.extract("提取下单日期", date)          # -> datetime.date
order_id = session.agent.extract("提取订单 UUID", UUID)           # -> UUID
tags = session.agent.extract("提取全部商品标签", list[str])       # -> list[str]
status = session.agent.extract("提取支付状态", OrderStatus)       # -> OrderStatus
stage = session.agent.extract(
    "提取物流阶段",
    Literal["待发货", "运输中", "已签收"],
)
```

:::

::: tip 为什么推荐直接传 Python 类型
传 `int`、`OrderSummary`、`@dataclass`、`TypedDict` 等类型时，IDE 与静态类型检查器会自动推导出精确返回类型与字段补全；同时底层校验在严格 JSON 模式下运行，自动拦截诸如把 `true` 当成 `1`、把 `"42"` 当成整数等模型类型幻觉。
:::

---

## 结构化对象与列表提取

支持标准库 `@dataclass`、`TypedDict` 以及 Pydantic v2 `BaseModel`，并且可以直接套进 `list[T]`、`dict[str, T]`、`tuple[...]` 等任意泛型容器。

::: code-group

```python [@dataclass（零额外依赖）]
from dataclasses import dataclass


@dataclass
class SearchResult:
    """单条搜索结果"""

    title: str
    url: str


# 类 docstring 会自动作为 schema description 传给模型
items = session.agent.extract("提取前三条搜索结果", list[SearchResult])
print(items[0].title, items[0].url)
```

```python [Pydantic BaseModel（推荐复杂结构）]
from pydantic import BaseModel, Field


class OrderSummary(BaseModel):
    """结算页的订单金额汇总"""

    item: str = Field(description="商品主标题")
    total: float = Field(gt=0, description="实付金额数值，不含货币符号")


summary = session.agent.extract("提取商品名称和应付总金额", OrderSummary)
assert summary.total > 0
```

```python [TypedDict（返回原生 dict）]
from typing_extensions import TypedDict


class ProductRow(TypedDict):
    """商品列表单行"""

    sku: str
    price: float


rows = session.agent.extract("提取商品明细表", list[ProductRow])
print(rows[0]["sku"], rows[0]["price"])
```

:::

---

## 约束、自定义校验与模板参数

### 使用 `Annotated` 附加约束或清洗逻辑

无需为了加长度限制、正则或货币符号清洗专门新建包装类，直接用 `Annotated` 组合即可：

```python
from typing import Annotated
from pydantic import BeforeValidator, Field

# 1. 限制列表长度与正则格式（校验失败会自动触发一次带字段路径的修复）
TopThree = Annotated[list[SearchResult], Field(max_length=3, description="最多返回前三条")]
OrderCode = Annotated[str, Field(pattern=r"^ORD-\d+$")]

items = session.agent.extract("提取前三条搜索结果", TopThree)
code = session.agent.extract("提取订单编号", OrderCode)

# 2. 自定义前置清洗（如去掉页面自带的货币符号）
CleanPrice = Annotated[
    float,
    BeforeValidator(lambda v: float(v.lstrip("¥$")) if isinstance(v, str) else v),
]
amount = session.agent.extract("提取实付金额", CleanPrice)
```

### 使用 `params` 参数模板与 `Secret`

与 `act()` / `assert_()` 一致，`extract()` 支持通过 `params` 传入动态参数（包括 `Secret` 自动脱敏）：

```python
price = session.agent.extract(
    "提取商品 {sku} 对应的单价",
    float,
    params={"sku": "K8-PRO"},
)
```

### 高阶：`TypeAdapter` 与自定义 `strict`

- **泛型返回类型**：可直接传 `TypeAdapter(list[SearchResult])`，在静态类型检查器（如 mypy）下获得返回类型 `list[SearchResult]`。
- **自定义严格度**：默认使用严格 JSON 校验。如果需要转换某个字段的值（如把 `"42"` 转为 `42`），可为该字段设置 `Field(strict=False)`，或为整个 `BaseModel` 设置 `ConfigDict(strict=False)`。通用的 `TypeAdapter(..., config=ConfigDict(strict=False))` 也支持显式配置。
- 在 Pydantic 2.11 中，嵌套模型使用预建校验器。在同一提取类型中显式放宽部分字段时，可对仍需严格校验的嵌套字段显式设置 `Field(strict=True)`。
- Pydantic 模型通过 `json_schema_extra` 增加的 JSON Schema 约束会对转换前的响应生效。

---

## 缺失语义、自动修复与兼容性

| 情况 | 行为说明 |
| --- | --- |
| 页面无此信息（非可空类型，如 `str` / `OrderSummary`） | 抛出 `AssertionFailed("ASSERTION_INCONCLUSIVE", ...)`，若未开视觉会附带开启 `vision=True` 提示 |
| 页面无此信息（顶层可空类型，如 `str | None` / `OrderSummary | None`） | 直接返回 `None`，并将缺失原因记入 `StepRecord.explanation` |
| 模型输出不符合类型或约束 | 自动拼接带字段路径（如 `[0].url: Field required`）的修复提示，至多自动修复一次；仍失败抛 `E2EError("MODEL_OUTPUT_INVALID")` |
| 缓存录制 | `extract()` 只读页面，**不会**确认前置 `act()` 缓存落盘；如需确认请配合 [断言与等待](/guide/assertions) |

### 兼容原生 JSON Schema

提取规则来自外部配置或在运行时生成时，可以用位置参数或 `schema=` 传入 JSON Schema 字典。布尔 schema 也受支持，`True` 接受任意 JSON 值，`False` 拒绝所有 JSON 值。

```python
result = session.agent.extract(
    "提取分页信息",
    schema={
        "type": "object",
        "properties": {"page": {"type": "integer", "minimum": 1}, "total": {"type": "integer"}},
        "required": ["page", "total"],
    },
)
```

更多模型执行器与协议细节见 [SDK 参考 — Agent 与模型](/usage#agent-与模型)。
