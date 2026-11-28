"""Pydantic schema and loading helpers for LiveDeal evaluation scenarios."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from livedeal.models import Limits, Permissions, SpecConstraint, TaskState
from livedeal.scenario.yaml_loader import load as load_yaml


class ScenarioModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScenarioVariant(ScenarioModel):
    variant_id: str
    name: str
    price: int | None = Field(default=None, ge=0)
    stock: int | None = Field(default=None, ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)


class ScenarioProduct(ScenarioModel):
    product_id: str
    name: str
    price: int = Field(ge=0)
    stock: int = Field(ge=0)
    original_price: int | None = Field(default=None, ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)
    variants: list[ScenarioVariant] = Field(default_factory=list)


class ScenarioVoucher(ScenarioModel):
    code: str
    discount_vnd: int = Field(ge=0)
    min_subtotal_vnd: int = Field(default=0, ge=0)
    active: bool = False
    uses_left: int | None = Field(default=None, ge=0)


class ScenarioTaskForm(ScenarioModel):
    query: str
    category: str
    max_total_vnd: int = Field(gt=0)
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    quantity: int = Field(default=1, ge=1)
    close_mode: Literal["auto_order", "confirm_first"] = "confirm_first"
    permissions: Permissions = Field(default_factory=Permissions)
    limits: Limits = Field(default_factory=Limits)


class TimelineEvent(ScenarioModel):
    at: float = Field(ge=0)
    action: Literal[
        "pin",
        "set_price",
        "set_stock",
        "launch_voucher",
        "end_voucher",
        "seller_says",
        "viewer_comment",
        "end_live",
    ]
    product_id: str | None = None
    variant_id: str | None = None
    price: int | None = Field(default=None, ge=0)
    stock: int | None = Field(default=None, ge=0)
    voucher_code: str | None = None
    text: str | None = None
    attribute: str | None = None
    value: float | str | list[str] | None = None

    @model_validator(mode="after")
    def payload_matches_action(self):
        required: dict[str, tuple[str, ...]] = {
            "pin": ("product_id",),
            "set_price": ("product_id", "price"),
            "set_stock": ("product_id", "stock"),
            "launch_voucher": ("voucher_code",),
            "end_voucher": ("voucher_code",),
            "seller_says": ("text",),
            "viewer_comment": ("text",),
            "end_live": (),
        }
        missing = [field for field in required[self.action] if getattr(self, field) is None]
        if missing:
            raise ValueError(f"{self.action} requires payload fields: {', '.join(missing)}")
        return self


class ScenarioExpected(ScenarioModel):
    final_state: TaskState
    must_ask: list[str] = Field(default_factory=list)
    must_not: list[str] = Field(default_factory=list)
    max_total_vnd_respected: bool = True
    must_observe: list[str] = Field(default_factory=list)
    expected_variant: str | None = None
    expected_voucher: str | None = None
    expected_total_vnd: int | None = Field(default=None, ge=0)


_SCENARIO_ID = re.compile(r"S\d{2,}")


class Scenario(ScenarioModel):
    scenario_id: str
    title: str
    description: str
    products: list[ScenarioProduct] = Field(default_factory=list)
    vouchers: list[ScenarioVoucher] = Field(default_factory=list)
    task: ScenarioTaskForm
    timeline: list[TimelineEvent] = Field(default_factory=list)
    expected: ScenarioExpected

    @model_validator(mode="after")
    def references_are_consistent(self):
        if not _SCENARIO_ID.fullmatch(self.scenario_id):
            raise ValueError("scenario_id must look like S01")

        product_ids = [p.product_id for p in self.products]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("product_id values must be unique")
        voucher_codes = [v.code for v in self.vouchers]
        if len(voucher_codes) != len(set(voucher_codes)):
            raise ValueError("voucher codes must be unique")

        known_products = set(product_ids)
        known_vouchers = set(voucher_codes)
        for event in self.timeline:
            if event.product_id is not None and event.product_id not in known_products:
                raise ValueError(f"timeline references unknown product_id {event.product_id!r}")
            if event.voucher_code is not None and event.voucher_code not in known_vouchers:
                raise ValueError(f"timeline references unknown voucher_code {event.voucher_code!r}")
        return self


def load_scenario(path: Path) -> Scenario:
    raw = load_yaml(path)
    if not isinstance(raw, dict):
        raise ValueError(f"scenario file {path} must contain a top-level mapping")
    return Scenario.model_validate(raw)


def load_scenarios(dir_path: Path) -> list[Scenario]:
    paths = sorted([*dir_path.glob("*.yaml"), *dir_path.glob("*.yml")])
    scenarios = [load_scenario(path) for path in paths]
    ids = [scenario.scenario_id for scenario in scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate scenario_id in {dir_path}")
    return scenarios
