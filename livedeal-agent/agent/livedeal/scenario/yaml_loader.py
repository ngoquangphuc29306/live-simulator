"""Small YAML loading seam for scenario files.

PyYAML is used when the dependency is present (P3 adds it in B2b). Until then this
module uses the strict, line-oriented subset parser below. The subset intentionally
covers the scenario-file features only: nested mappings/lists, comments, quoted and
unquoted UTF-8 scalars, numbers, booleans, nulls, and inline lists/dicts.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # pragma: no cover - depends on whether P3's dependency has landed
    import yaml as _pyyaml
except ImportError:  # pragma: no cover - exercised indirectly when PyYAML exists
    _pyyaml = None


class YamlSubsetError(ValueError):
    """Raised when a file uses YAML outside the supported subset."""


def loads(text: str) -> Any:
    """Load YAML text, preferring PyYAML and falling back to the local subset."""
    if _pyyaml is not None:
        return _pyyaml.safe_load(text)
    return parse_yaml_subset(text)


def load(path: str | Path) -> Any:
    return loads(Path(path).read_text(encoding="utf-8"))


@dataclass
class _Line:
    indent: int
    text: str
    number: int


def parse_yaml_subset(text: str) -> Any:
    parser = _SubsetParser(text)
    return parser.parse()


class _SubsetParser:
    def __init__(self, text: str):
        self.lines = self._prepare_lines(text)

    def parse(self) -> Any:
        if not self.lines:
            return None
        if self.lines[0].indent != 0:
            self._error(self.lines[0], "root block must start at indentation zero")
        value, index = self._parse_block(0, 0)
        if index != len(self.lines):
            self._error(self.lines[index], "unexpected trailing content")
        return value

    @staticmethod
    def _prepare_lines(text: str) -> list[_Line]:
        lines: list[_Line] = []
        for number, raw in enumerate(text.splitlines(), 1):
            if "\t" in raw[: len(raw) - len(raw.lstrip())]:
                raise YamlSubsetError(f"line {number}: tabs are not valid indentation")
            without_comment = _strip_comment(raw).rstrip()
            if not without_comment.strip():
                continue
            indent = len(without_comment) - len(without_comment.lstrip(" "))
            lines.append(_Line(indent, without_comment.strip(), number))
        if lines:
            # Tests and embedded YAML snippets often carry one common Python-string
            # indentation level. YAML structure is relative, so normalize it away.
            common = min(line.indent for line in lines)
            if common:
                lines = [_Line(line.indent - common, line.text, line.number) for line in lines]
        return lines

    def _parse_block(self, index: int, indent: int) -> tuple[Any, int]:
        if index >= len(self.lines):
            raise YamlSubsetError("unexpected end of document")
        line = self.lines[index]
        if line.indent != indent:
            self._error(line, f"expected indentation {indent}, got {line.indent}")
        if self._is_sequence_item(line, indent):
            return self._parse_sequence(index, indent)
        return self._parse_mapping(index, indent)

    def _parse_mapping(self, index: int, indent: int) -> tuple[dict[str, Any], int]:
        result: dict[str, Any] = {}
        while index < len(self.lines):
            line = self.lines[index]
            if line.indent < indent or self._is_sequence_item(line, indent):
                break
            if line.indent > indent:
                self._error(line, "unexpected indentation inside mapping")

            key, remainder = _split_key_value(line.text, line.number)
            if key in result:
                self._error(line, f"duplicate key {key!r}")
            index += 1

            if remainder:
                value = _parse_inline_value(remainder, line.number)
            elif index < len(self.lines) and self.lines[index].indent > indent:
                value, index = self._parse_block(index, self.lines[index].indent)
            else:
                value = None
            result[key] = value
        return result, index

    def _parse_sequence(self, index: int, indent: int) -> tuple[list[Any], int]:
        result: list[Any] = []
        while index < len(self.lines):
            line = self.lines[index]
            if line.indent < indent:
                break
            if line.indent > indent:
                self._error(line, "unexpected indentation inside sequence")
            if not self._is_sequence_item(line, indent):
                break

            remainder = line.text[1:].lstrip(" ")
            if not remainder:
                index += 1
                if index < len(self.lines) and self.lines[index].indent > indent:
                    value, index = self._parse_block(index, self.lines[index].indent)
                else:
                    value = None
            elif _has_mapping_colon(remainder):
                # YAML's compact mapping-in-sequence form:
                #   - key: value
                #     other: value
                # Treat the text after '-' as the first line of a child mapping.
                self.lines[index] = _Line(indent + 2, remainder, line.number)
                value, index = self._parse_block(index, indent + 2)
            else:
                value = _parse_inline_value(remainder, line.number)
                index += 1
            result.append(value)
        return result, index

    @staticmethod
    def _is_sequence_item(line: _Line, indent: int) -> bool:
        return line.indent == indent and (line.text == "-" or line.text.startswith("- "))

    @staticmethod
    def _error(line: _Line, message: str) -> None:
        raise YamlSubsetError(f"line {line.number}: {message}")


def _strip_comment(raw: str) -> str:
    quote: str | None = None
    escaped = False
    index = 0
    while index < len(raw):
        char = raw[index]
        if quote == '"':
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
        elif quote == "'":
            if char == "'":
                if index + 1 < len(raw) and raw[index + 1] == "'":
                    index += 2
                    continue
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "#" and (index == 0 or raw[index - 1].isspace()):
            return raw[:index]
        index += 1
    return raw


def _has_mapping_colon(text: str) -> bool:
    try:
        _split_key_value(text, 0)
    except YamlSubsetError:
        return False
    return True


def _split_key_value(text: str, line_number: int) -> tuple[str, str]:
    quote: str | None = None
    escaped = False
    depth = 0
    for index, char in enumerate(text):
        if quote == '"':
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
            continue
        if quote == "'":
            if char == "'":
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == ":" and depth == 0 and (index + 1 == len(text) or text[index + 1].isspace()):
            raw_key = text[:index].strip()
            if not raw_key:
                raise YamlSubsetError(f"line {line_number}: empty mapping key")
            return _parse_key(raw_key, line_number), text[index + 1 :].strip()
    raise YamlSubsetError(f"line {line_number}: expected 'key: value' mapping entry")


def _parse_key(raw: str, line_number: int) -> str:
    if raw.startswith(('"', "'")):
        value = _parse_inline_value(raw, line_number)
        if not isinstance(value, str):
            raise YamlSubsetError(f"line {line_number}: mapping key must be a string")
        return value
    return raw


def _parse_inline_value(text: str, line_number: int = 0) -> Any:
    parser = _InlineParser(text, line_number)
    value = parser.parse_value()
    parser.skip_space()
    if not parser.at_end:
        parser.error(f"unexpected trailing text {parser.remaining!r}")
    return value


class _InlineParser:
    def __init__(self, text: str, line_number: int):
        self.text = text
        self.line_number = line_number
        self.pos = 0

    @property
    def at_end(self) -> bool:
        return self.pos >= len(self.text)

    @property
    def remaining(self) -> str:
        return self.text[self.pos :]

    def error(self, message: str) -> None:
        where = f"line {self.line_number}: " if self.line_number else ""
        raise YamlSubsetError(f"{where}{message}")

    def skip_space(self) -> None:
        while not self.at_end and self.text[self.pos].isspace():
            self.pos += 1

    def parse_value(self, *, inline: bool = False) -> Any:
        self.skip_space()
        if self.at_end:
            return None
        char = self.text[self.pos]
        if char == "[":
            return self.parse_list()
        if char == "{":
            return self.parse_dict()
        if char in ("'", '"'):
            return self.parse_quoted()
        return self.parse_bare(inline=inline)

    def parse_list(self) -> list[Any]:
        self.pos += 1
        result: list[Any] = []
        self.skip_space()
        if self._consume("]"):
            return result
        while True:
            result.append(self.parse_value(inline=True))
            self.skip_space()
            if self._consume("]"):
                return result
            if not self._consume(","):
                self.error("expected ',' or ']' in inline list")
            self.skip_space()
            if self._consume("]"):
                return result

    def parse_dict(self) -> dict[str, Any]:
        self.pos += 1
        result: dict[str, Any] = {}
        self.skip_space()
        if self._consume("}"):
            return result
        while True:
            self.skip_space()
            key = self.parse_key_token()
            self.skip_space()
            if not self._consume(":"):
                self.error("expected ':' in inline dict")
            value = self.parse_value(inline=True)
            if key in result:
                self.error(f"duplicate inline key {key!r}")
            result[key] = value
            self.skip_space()
            if self._consume("}"):
                return result
            if not self._consume(","):
                self.error("expected ',' or '}' in inline dict")
            self.skip_space()
            if self._consume("}"):
                return result

    def parse_key_token(self) -> str:
        self.skip_space()
        if self.at_end:
            self.error("missing inline dict key")
        if self.text[self.pos] in ("'", '"'):
            value = self.parse_quoted()
            return str(value)
        start = self.pos
        while not self.at_end and self.text[self.pos] not in ":,{}[]":
            self.pos += 1
        key = self.text[start : self.pos].strip()
        if not key:
            self.error("empty inline dict key")
        return key

    def parse_quoted(self) -> str:
        quote = self.text[self.pos]
        start = self.pos
        self.pos += 1
        escaped = False
        while not self.at_end:
            char = self.text[self.pos]
            if quote == '"':
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    self.pos += 1
                    raw = self.text[start : self.pos]
                    try:
                        return json.loads(raw)
                    except json.JSONDecodeError as exc:
                        self.error(f"invalid double-quoted string: {exc.msg}")
            else:
                if char == "'":
                    if self.pos + 1 < len(self.text) and self.text[self.pos + 1] == "'":
                        self.pos += 2
                        continue
                    raw_inner = self.text[start + 1 : self.pos]
                    self.pos += 1
                    return raw_inner.replace("''", "'")
            self.pos += 1
        self.error("unterminated quoted string")

    def parse_bare(self, *, inline: bool) -> Any:
        start = self.pos
        depth = 0
        while not self.at_end:
            char = self.text[self.pos]
            if inline and depth == 0 and char in ",]}":
                break
            if char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            self.pos += 1
        return _coerce_scalar(self.text[start : self.pos].strip())

    def _consume(self, expected: str) -> bool:
        if not self.at_end and self.text[self.pos] == expected:
            self.pos += 1
            return True
        return False


_INT = re.compile(r"[+-]?\d+")
_FLOAT = re.compile(r"[+-]?(?:(?:\d+\.\d*)|(?:\.\d+)|(?:\d+))(?:[eE][+-]?\d+)?")


def _coerce_scalar(text: str) -> Any:
    lowered = text.lower()
    if lowered in {"null", "~"}:
        return None
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if _INT.fullmatch(text):
        return int(text)
    if _FLOAT.fullmatch(text) and any(c in text for c in ".eE"):
        return float(text)
    return text
