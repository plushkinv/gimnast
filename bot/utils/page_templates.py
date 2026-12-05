"""Small data-only templates for stored page text and repeated button records.

Templates have scalar paths and positive/inverse sections. They cannot evaluate
expressions, access Python attributes, call functions, or include other pages.
Only template literals are passed to the older canonical placeholder renderer;
values supplied by a caller are never interpreted as another template.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from bot.utils.text import escape_html, html_to_plain_text


_TOKEN = re.compile(r"{{{(.*?)}}}|{{(.*?)}}", re.DOTALL)
_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
_MAX_DEPTH = 32
OWNED_DATA_ROOTS = frozenset({"actor", "chat", "form_answer"})


def page_data_value(path: str, context: Mapping[str, Any], item: Any = None) -> Any:
    """Read mapping keys only; explicit data/item prefixes cannot shadow identity."""
    if not isinstance(path, str) or not _PATH.fullmatch(path):
        raise ValueError("page template fields must be dotted data paths")
    parts = path.split(".")
    data = context.get("data")
    data = data if isinstance(data, Mapping) else {}
    current_item = context.get("item") if item is None else item
    if parts[0] == "data":
        value: Any = data
        parts = parts[1:]
    elif parts[0] == "item":
        value = current_item
        parts = parts[1:]
    elif parts[0] in OWNED_DATA_ROOTS:
        value = data
    elif isinstance(current_item, Mapping) and parts[0] in current_item:
        value = current_item
    else:
        value = data
    for part in parts:
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


def _parse_template(source: str) -> list:
    root: list = []
    stack = [(None, root)]
    position = 0
    for match in _TOKEN.finditer(source):
        stack[-1][1].append(("literal", source[position:match.start()]))
        authored_html = match.group(1) is not None
        token = (match.group(1) if authored_html else match.group(2)).strip()
        kind = token[:1]
        if authored_html:
            if not _PATH.fullmatch(token):
                raise ValueError("invalid authored page content field")
            stack[-1][1].append(("html", token))
            position = match.end()
            continue
        path = token[1:].strip() if kind in {"#", "^", "/"} else token
        if not _PATH.fullmatch(path):
            raise ValueError("invalid page template field")
        if kind == "/":
            if len(stack) == 1 or stack[-1][0] != path:
                raise ValueError("unmatched page template section")
            stack.pop()
        elif kind in {"#", "^"}:
            if len(stack) >= _MAX_DEPTH:
                raise ValueError("page template sections are nested too deeply")
            children: list = []
            stack[-1][1].append((kind, path, children))
            stack.append((path, children))
        else:
            stack[-1][1].append(("value", path))
        position = match.end()
    stack[-1][1].append(("literal", source[position:]))
    if len(stack) != 1:
        raise ValueError("unclosed page template section")
    return root


def template_data_paths(source: str) -> set[str]:
    """Reuse the template parser to select the values needed before rendering."""
    paths: set[str] = set()

    def visit(nodes: list) -> None:
        for node in nodes:
            if node[0] == "literal":
                continue
            paths.add(node[1])
            if len(node) == 3:
                visit(node[2])

    visit(_parse_template(source))
    return paths


def render_data_template(
    source: str,
    context: Mapping[str, Any] | None = None,
    *,
    mode: str = "html",
    literal_renderer: Callable[[str], str] | None = None,
) -> str:
    """Render escaped scalars and sections from a stored, non-executable template."""
    if mode not in {"html", "button_label", "url", "plain"}:
        raise ValueError("unsupported page data template mode")
    runtime = context or {}

    def scalar(value: Any, *, authored_html: bool = False) -> str:
        if value is None:
            return ""
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError("page template output fields must be scalar values")
        raw = str(value)
        if mode == "html":
            return raw if authored_html else escape_html(raw).replace('"', '&quot;').replace("'", '&#x27;')
        if authored_html:
            raw = html_to_plain_text(raw)
        if mode == "url":
            return quote(raw, safe="")
        return " ".join(raw.split()) if mode == "button_label" else raw

    def render(nodes: list, item: Any, untrusted_item: bool = False) -> str:
        parts = []
        for node in nodes:
            kind, value = node[:2]
            if kind == "literal":
                parts.append(literal_renderer(value) if literal_renderer else value)
                continue
            resolved = page_data_value(value, runtime, item)
            root = value.removeprefix("data.").split(".", 1)[0]
            if kind in {"value", "html"}:
                parts.append(scalar(resolved, authored_html=kind == "html" and root not in OWNED_DATA_ROOTS and not untrusted_item))
            elif kind == "^":
                if not resolved:
                    parts.append(render(node[2], item, untrusted_item))
            elif isinstance(resolved, (list, tuple)):
                parts.extend(render(node[2], entry, untrusted_item or root in OWNED_DATA_ROOTS) for entry in resolved)
            elif resolved:
                parts.append(render(node[2], item, untrusted_item))
        return "".join(parts)

    return render(_parse_template(str(source)), runtime.get("item"))


def expand_page_buttons(buttons: list, context: Mapping[str, Any]):
    """Yield stored button records with data rows; labels/layout stay in the DB."""
    for button in buttons:
        if not isinstance(button, Mapping):
            continue
        repeat = button.get("repeat")
        if repeat is None:
            entries = [context.get("item")]
        else:
            entries = page_data_value(repeat, context)
            if entries is None:
                entries = []
            if not isinstance(entries, (list, tuple)):
                raise ValueError("page button repeat must reference a data list")
        columns = button.get("columns", 1)
        if isinstance(columns, bool) or columns not in {1, 2}:
            raise ValueError("page button columns must be 1 or 2")
        for index, item in enumerate(entries):
            item_context = dict(context)
            item_context["item"] = item
            when, unless = button.get("when"), button.get("unless")
            if when is not None and not page_data_value(when, item_context):
                continue
            if unless is not None and page_data_value(unless, item_context):
                continue
            record = dict(button)
            if repeat is not None:
                row, col = record.get("row", 0), record.get("col", 0)
                if any(isinstance(value, bool) or not isinstance(value, int) for value in (row, col)):
                    raise ValueError("page button positions must be integers")
                record["row"] = row + index // columns
                record["col"] = col + index % columns
            yield record, item_context
