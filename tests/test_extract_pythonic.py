"""Unit tests for Pythonic `Agent.extract()` types, Optional semantics, params, and validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, field_validator
import pytest
from typing_extensions import TypedDict

from e2e_web import AssertionFailed, CacheConfig, E2EError, FunctionExecutor, Secret, WebSession
from e2e_web.model_prompts import _schema_envelope


class StubEngine:
    name = "stub"

    def observe(self, *, timeout: float) -> dict:
        return {"id": "obs-1", "url": "https://app.example/checkout", "title": "Checkout", "nodes": []}

    def perform(self, action: dict, *, timeout: float):
        return None


def _make_session(fn):
    return WebSession(
        StubEngine(),
        name="extract-pythonic",
        app_identity="app",
        executor=FunctionExecutor(fn),
        cache=CacheConfig(mode="off"),
    )


@dataclass
class SearchResult:
    """单条搜索结果"""

    title: str
    url: str


class SearchRow(TypedDict):
    """表格行"""

    title: str
    url: str


class OrderStatus(StrEnum):
    PAID = "paid"
    PENDING = "pending"


class OrderSummary(BaseModel):
    """结算页订单汇总"""

    item: str = Field(description="商品主标题")
    total: float = Field(gt=0, description="实付金额数值")


def test_extract_primitive_python_types_and_strict_json_rejection():
    replies = iter([
        {"value": True},   # rejected for int (JSON bool is not int)
        {"value": 42},
        {"value": 12},     # accepted for float -> 12.0
        {"value": "true"}, # rejected for bool
        {"value": True},
    ])
    requests: list[dict] = []

    def decide(req, *, timeout):
        requests.append(req)
        return next(replies)

    with _make_session(decide) as session:
        assert session.agent.extract("提取数量", int) == 42
        assert session.agent.extract("提取金额", float) == 12.0
        assert session.agent.extract("是否有货", bool) is True

    assert requests[0]["schema"] == {"type": "integer"}
    assert "repair" in requests[1]
    assert requests[2]["schema"] == {"type": "number"}
    assert requests[3]["schema"] == {"type": "boolean"}
    assert "repair" in requests[4]


def test_extract_rich_stdlib_types_enum_and_literal():
    uid = "550e8400-e29b-41d4-a716-446655440000"
    replies = iter([
        {"value": "199.90"},
        {"value": "2026-12-09"},
        {"value": uid},
        {"value": "paid"},
        {"value": "shipped"},
    ])
    with _make_session(lambda req, *, timeout: next(replies)) as session:
        assert session.agent.extract("金额", Decimal) == Decimal("199.90")
        assert session.agent.extract("下单日期", date) == date(2026, 12, 9)
        assert session.agent.extract("订单ID", UUID) == UUID(uid)
        assert session.agent.extract("支付状态", OrderStatus) is OrderStatus.PAID
        assert session.agent.extract("物流状态", Literal["pending", "shipped"]) == "shipped"


def test_extract_dataclass_typeddict_basemodel_and_generics():
    seen: list[dict] = []
    replies = iter([
        {"value": [{"title": "A", "url": "https://a.test"}]},
        {"value": [{"title": "B", "url": "https://b.test"}]},
        {"value": {"item": "Keyboard", "total": 499.0}},
        {"value": ["tag1", "tag2"]},
        {"value": {"subtotal": 499.0, "shipping": 0.0}},
        {"value": ["SKU-1", 3]},
    ])

    def decide(req, *, timeout):
        seen.append(req)
        return next(replies)

    with _make_session(decide) as session:
        dc_items = session.agent.extract("提取结果", list[SearchResult])
        td_items = session.agent.extract("提取表格行", list[SearchRow])
        summary = session.agent.extract("提取汇总", OrderSummary)
        tags = session.agent.extract("提取标签", list[str])
        breakdown = session.agent.extract("提取费用明细", dict[str, float])
        pair = session.agent.extract("提取 SKU 与数量", tuple[str, int])

    assert dc_items == [SearchResult(title="A", url="https://a.test")]
    assert td_items == [{"title": "B", "url": "https://b.test"}]
    assert summary == OrderSummary(item="Keyboard", total=499.0)
    assert tags == ["tag1", "tag2"]
    assert breakdown == {"subtotal": 499.0, "shipping": 0.0}
    assert pair == ("SKU-1", 3)

    # Docstrings and Field descriptions flow into wire schema, while validation constraints are stripped.
    assert seen[0]["schema"]["$defs"]["SearchResult"]["description"] == "单条搜索结果"
    assert seen[2]["schema"]["description"] == "结算页订单汇总"
    assert seen[2]["schema"]["properties"]["total"] == {"type": "number", "description": "实付金额数值"}


def test_extract_annotated_constraints_and_nested_repair_diagnostics():
    seen: list[dict] = []
    replies = iter([
        {"value": [{"title": "1", "url": "u1"}, {"title": "2", "url": "u2"}, {"title": "3", "url": "u3"}]},
        {"value": [{"title": "1", "url": "u1"}, {"title": "2", "url": "u2"}]},
        {"value": [{"title": "1"}]},
        {"value": [{"title": "1", "url": "u1"}]},
    ])

    def decide(req, *, timeout):
        seen.append(req)
        return next(replies)

    TopTwo = Annotated[list[SearchResult], Field(max_length=2, description="最多两条结果")]
    with _make_session(decide) as session:
        got = session.agent.extract("提取前两条结果", TopTwo)
        got2 = session.agent.extract("提取结果", TypeAdapter(list[SearchResult]))

    assert len(got) == 2 and isinstance(got[0], SearchResult)
    assert got2 == [SearchResult(title="1", url="u1")]
    assert seen[0]["schema"]["description"] == "最多两条结果"
    assert "maxItems" not in seen[0]["schema"]
    assert "repair" in seen[1]
    assert "[0].url" in seen[3]["repair"]


def test_extract_custom_validators_and_explicit_strict_config():
    class CleanPrice(BaseModel):
        price: float

        @field_validator("price", mode="before")
        @classmethod
        def strip_symbol(cls, value):
            return float(value.lstrip("¥$")) if isinstance(value, str) else value

    class LaxModel(BaseModel):
        model_config = ConfigDict(strict=False)
        count: int

    CleanFloat = Annotated[float, BeforeValidator(lambda v: float(v.lstrip("¥$")) if isinstance(v, str) else v)]

    replies = iter([
        {"value": {"price": "¥128.50"}},
        {"value": {"count": "7"}},
        {"value": "$99.5"},
    ])
    with _make_session(lambda req, *, timeout: next(replies)) as session:
        assert session.agent.extract("价格", CleanPrice) == CleanPrice(price=128.5)
        assert session.agent.extract("数量", LaxModel) == LaxModel(count=7)
        assert session.agent.extract("折后价", CleanFloat) == 99.5


def test_extract_preserves_explicit_strictness_with_containers_and_adapters():
    class LaxModel(BaseModel):
        model_config = ConfigDict(strict=False)
        count: int

    class MixedModel(BaseModel):
        lax_count: int = Field(strict=False)
        strict_count: int

    replies = iter([
        {"value": {"count": "7"}},
        {"value": {"count": "7"}},
        {"value": [{"count": "7"}]},
        {"value": "7"},
        {"value": "7"},
        {"value": {"lax_count": "7", "strict_count": "8"}},
        {"value": {"lax_count": "7", "strict_count": 9}},
    ])
    seen = []

    def decide(request, *, timeout):
        seen.append(request)
        return next(replies)

    with _make_session(decide) as session:
        assert session.agent.extract("数量", TypeAdapter(LaxModel)) == LaxModel(count=7)
        assert session.agent.extract("数量", LaxModel | None) == LaxModel(count=7)
        assert session.agent.extract("数量", list[LaxModel]) == [LaxModel(count=7)]
        assert session.agent.extract("数量", TypeAdapter(int, config=ConfigDict(strict=False))) == 7
        assert session.agent.extract("数量", Annotated[int, Field(strict=False)]) == 7
        assert session.agent.extract("数量", MixedModel) == MixedModel(lax_count=7, strict_count=9)

    assert "strict_count" in seen[-1]["repair"]


def test_extract_enforces_model_json_schema_extra_before_field_coercion():
    from pydantic.dataclasses import dataclass as pydantic_dataclass

    class ClosedModel(BaseModel):
        model_config = ConfigDict(json_schema_extra={"additionalProperties": False})
        name: str

    @pydantic_dataclass(config=ConfigDict(json_schema_extra={"additionalProperties": False}))
    class ClosedDataclass:
        name: str

    class ClosedTypedDict(TypedDict):
        __pydantic_config__ = ConfigDict(json_schema_extra={"additionalProperties": False})
        name: str

    replies = iter([
        {"value": {"name": "A", "extra": "unexpected"}},
        {"value": {"name": "B"}},
        {"value": [{"name": "A", "extra": "unexpected"}]},
        {"value": [{"name": "B"}]},
        {"value": {"name": "C", "extra": "unexpected"}},
        {"value": {"name": "C"}},
        {"value": {"name": "D", "extra": "unexpected"}},
        {"value": {"name": "D"}},
    ])
    with _make_session(lambda req, *, timeout: next(replies)) as session:
        assert session.agent.extract("名称", ClosedModel) == ClosedModel(name="B")
        assert session.agent.extract("名称", list[ClosedModel]) == [ClosedModel(name="B")]
        assert session.agent.extract("名称", ClosedDataclass) == ClosedDataclass(name="C")
        assert session.agent.extract("名称", ClosedTypedDict) == {"name": "D"}


def test_extract_optional_returns_none_when_missing_and_avoids_nested_null_envelope():
    seen: list[dict] = []
    replies = iter([
        {"found": False, "missing": "页面没有优惠券码"},
        {"value": None},
        {"found": False, "missing": "暂无订单摘要"},
        {"found": False, "missing": "页面没有订单号"},
    ])

    def decide(req, *, timeout):
        seen.append(req)
        return next(replies)

    with _make_session(decide) as session:
        assert session.agent.extract("提取优惠券码", str | None) is None
        assert "优惠券码" in session.steps[-1].explanation
        assert session.agent.extract("提取优惠券码", str | None) is None
        assert session.agent.extract("提取订单摘要", OrderSummary | None) is None
        with pytest.raises(AssertionFailed, match="ASSERTION_INCONCLUSIVE.*页面没有订单号"):
            session.agent.extract("提取订单号", str)

    envelope = _schema_envelope(seen[0]["schema"])
    assert envelope["properties"]["value"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}


@pytest.mark.parametrize(
    ("schema", "allows_none"),
    [
        ({"$defs": {"item": {"type": ["string", "null"]}}, "$ref": "#/$defs/item"}, True),
        ({"enum": [None, "present"]}, True),
        ({"allOf": [{"type": ["string", "null"]}, {"not": {"type": "number"}}]}, True),
        ({"oneOf": [{"type": "null"}, {"type": ["null", "string"]}]}, False),
        ({"type": "string", "anyOf": [{"type": "string"}, {"type": "null"}]}, False),
    ],
)
def test_extract_missing_uses_json_schema_null_semantics(schema, allows_none):
    with _make_session(lambda req, *, timeout: {"found": False, "missing": "absent"}) as session:
        if allows_none:
            assert session.agent.extract("名称", schema) is None
            assert session.steps[-1].explanation == "absent"
        else:
            with pytest.raises(AssertionFailed, match="ASSERTION_INCONCLUSIVE"):
                session.agent.extract("名称", schema)


def test_extract_supports_boolean_json_schemas():
    seen = []

    def decide(request, *, timeout):
        seen.append(request)
        return {"value": {"anything": [1, None]}}

    with _make_session(decide) as session:
        assert session.agent.extract("名称", schema=True) == {"anything": [1, None]}
        with pytest.raises(E2EError, match="MODEL_OUTPUT_INVALID"):
            session.agent.extract("名称", schema=False)

    assert [request["schema"] for request in seen] == [True, False, False]
    assert "repair" in seen[-1]


def test_extract_supports_params_and_secret_projection():
    seen: list[dict] = []

    def decide(req, *, timeout):
        seen.append(req)
        return {"value": 499.0}

    with _make_session(decide) as session:
        got = session.agent.extract(
            "提取商品 {sku} 的价格",
            float,
            params={"sku": "K8", "token": Secret("token", "top-secret-value")},
        )
        assert got == 499.0
        with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
            session.agent.extract("提取价格", float, params=["bad"])  # type: ignore[arg-type]

    assert seen[0]["params"]["sku"] == "K8"
    assert "top-secret-value" not in str(seen[0])


def test_extract_rejects_invalid_schema_and_supports_duck_typed_model():
    class DuckModel:
        @staticmethod
        def model_json_schema():
            return {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}

        @staticmethod
        def model_validate(value):
            return ("duck", value["code"])

    with _make_session(lambda req, *, timeout: {"value": {"code": "OK"}}) as session:
        assert session.agent.extract("读取编码", DuckModel) == ("duck", "OK")
        assert session.agent.extract("读取编码", {"type": "object", "required": ["code"]}) == {"code": "OK"}
        for bad_schema in ("string", 123, ["a"], {"type": "not-a-valid-type"}):
            with pytest.raises(E2EError, match="INVALID_ARGUMENT"):
                session.agent.extract("读取编码", bad_schema)
