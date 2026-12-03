"""Trusted typed attribute definitions shipped with the agent; seller speech cannot add definitions."""
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter


class AttributeDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    value_type: Literal["number", "choice"]
    label: str
    unit: str | None = None


ATTRIBUTES = TypeAdapter(dict[str, AttributeDefinition]).validate_json(
    Path(__file__).with_name("attribute_catalog.json").read_text(encoding="utf8")
)
KNOWN_SPEC_KEYS = frozenset(ATTRIBUTES)
