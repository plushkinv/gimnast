"""Inline field editor. A draft belongs to the current FSM actor and is submitted once."""
import asyncio
import json
from copy import deepcopy
import re
from uuid import uuid4
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.admin_field_specs import (
    ARRAY, AUDIENCE_FILTER_FIELDS, BOOL, EDITOR_PAGES, NESTED, SCHEMAS, choices, field_kind,
)
from bot.services.authorization import actor_has_permission
from bot.states.admin_states import AdminStates
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage
from localization.runtime import ui_text

router = Router()
_savers = {}
_locks = WeakValueDictionary()
_PAGE_SIZE = 8


def saves(*forms):
    def register(function):
        for form in forms:
            _savers[form] = function
        return function
    return register


def _label(key, locale):
    try:
        return ui_text("runtime.editor." + str(key), locale=locale)
    except KeyError:
        return str(key).replace("_", " ")


def _node(draft, path):
    node = draft["values"]
    for part in path:
        node = node[part]
    return node


def _value(value, locale):
    if isinstance(value, bool):
        return _label("yes" if value else "no", locale)
    if isinstance(value, (list, dict)):
        return str(len(value))
    return " ".join(str(value).split())[:36] if value is not None else "—"


async def start_edit(target, state, form, *, permission, parent, initial=None):
    if not actor_has_permission(build_telegram_execution_context(target).actor_id, permission):
        return await answer_page(target, "admin_business_denied", show_alert=True)
    initial = initial or {}
    fields = SCHEMAS[form].split()
    values = {}
    for key in fields:
        if key + "_json" in initial:
            stored = initial[key + "_json"]
            if stored is not None:
                values[key] = json.loads(stored) if isinstance(stored, str) else stored
        elif key in initial:
            values[key] = bool(initial[key]) if key in BOOL else initial[key]
        elif "is_" + key in initial:
            values[key] = bool(initial["is_" + key])
    if form in {"audience", "lapsed"}:
        values["contract_version"] = 1
    patch = form.endswith(("_revision", "_edit")) or (form.startswith("catalog_") and bool(initial))
    draft = {"form": form, "permission": permission, "parent": parent, "values": deepcopy(values),
             "baseline": values if patch else None, "path": [], "offset": 0, "input": None}
    await state.set_state(AdminStates.field_editor)
    await _show(target, state, draft)


async def _show(target, state, draft, *, error=""):
    execution = build_telegram_execution_context(target)
    locale = execution.locale
    path = draft["path"]
    node = _node(draft, path)
    form = draft["form"]
    controls = []
    def add(label, action, arg=None):
        controls.append((label, action, arg))

    group = next((key for key in reversed(path) if isinstance(key, str)), "")
    current = draft["input"]
    title = _label(form, locale)
    if path:
        title += " › " + " › ".join(str(key + 1) if isinstance(key, int) else _label(key, locale) for key in path)
    if current:
        key, kind = current
        title += " › " + _label(key, locale)
        if kind == "choice":
            for value in choices(key, form):
                add(_label(value, locale), "value", value)
        elif kind == "bool":
            for value in (True, False):
                add(_label("yes" if value else "no", locale), "value", value)
        elif kind == "type":
            for value in ("text", "int", "bool", "object", "list"):
                add(_label(value, locale), "type", value)
        if isinstance(node, dict) and key in node:
            add(_label("remove", locale), "remove", key)
        add(_label("back", locale), "close_input")
    else:
        if isinstance(node, list):
            fields = list(range(len(node)))
        elif not path:
            fields = SCHEMAS[form].split()
        elif group == "filters":
            fields = ["type", *AUDIENCE_FILTER_FIELDS.get(node.get("type"), ())]
        else:
            fields = list(dict.fromkeys([*NESTED.get(group, "").split(), *node]))
        offset = min(max(draft["offset"], 0), max(0, len(fields) - 1) // _PAGE_SIZE * _PAGE_SIZE)
        for key in fields[offset:offset + _PAGE_SIZE]:
            value = node[key] if isinstance(node, list) else node.get(key)
            caption = str(key + 1) if isinstance(key, int) else _label(key, locale)
            add(f"{caption} · {_value(value, locale)}", "field", key)
        if offset:
            add(ui_text("runtime.navigation.previous_page", locale=locale), "offset", offset - _PAGE_SIZE)
        if offset + _PAGE_SIZE < len(fields):
            add(ui_text("runtime.navigation.next_page", locale=locale), "offset", offset + _PAGE_SIZE)
        if isinstance(node, list):
            add(_label("add", locale), "add")
        elif path and group not in {"filters", "levels", "options"}:
            add(_label("add_field", locale), "key")
        if path:
            add(_label("remove", locale), "remove_node")
            add(_label("back", locale), "up")
        else:
            add(_label("save", locale), "save")
        add(_label("cancel", locale), "cancel")
    nonce = uuid4().hex[:12]
    draft["nonce"] = nonce
    draft["controls"] = [[action, arg] for _, action, arg in controls]
    await state.update_data(admin_edit=draft)
    hint = (_label("enter_key" if current[1] == "key" else "enter_" + current[1], locale) if current
            else _label("select_field", locale))
    await render_page(target, EDITOR_PAGES[form], context={"data": {"title": title, "hint": hint, "error": error,
        "items": [{"label": label, "callback": f"editv:{nonce}:{idx}",
                   "is_field": action == "field", "is_choice": action in {"value", "type"}}
                  for idx, (label, action, _) in enumerate(controls)]}},
        execution=execution, force_new=isinstance(target, Message))


def _open(draft, key, kind):
    node = _node(draft, draft["path"])
    if kind in ("object", "list"):
        if isinstance(node, dict) and node.get(key) is None:
            node[key] = {} if kind == "object" else []
        draft["path"].append(key)
        draft["offset"] = 0
        draft["input"] = None
    else:
        draft["input"] = [key, kind]


@router.callback_query(F.data.startswith("editv:"))
async def edit_control(callback: CallbackQuery, state: FSMContext):
    lock = _locks.setdefault(state.key, asyncio.Lock())
    async with lock:
        draft = (await state.get_data()).get("admin_edit")
        parts = callback.data.split(":")
        execution = build_telegram_execution_context(callback)
        if (await state.get_state() != AdminStates.field_editor.state or not draft or len(parts) != 3 or parts[1] != draft["nonce"] or not parts[2].isdigit()
                or int(parts[2]) >= len(draft["controls"]) or not actor_has_permission(execution.actor_id, draft["permission"])):
            return await answer_page(callback, "system_action_unavailable", show_alert=True)
        action, key = draft["controls"][int(parts[2])]
        node = _node(draft, draft["path"])
        if action == "save":
            await state.update_data(admin_edit=None)
            values = deepcopy(draft["values"])
            baseline = draft["baseline"]
            if baseline is not None:
                values = {key: values.get(key) for key in baseline.keys() | values.keys() if values.get(key) != baseline.get(key)}
            await _savers[draft["form"]](callback, state, values)
            if await state.get_state() == AdminStates.field_editor.state:
                await _show(callback, state, draft, error=_label("invalid", execution.locale))
        elif action == "cancel":
            await state.clear()
            await render_page(callback, "admin_field_cancelled", context={"data": {"parent": draft["parent"]}}, execution=execution)
        else:
            if action == "field":
                value = node[key] if isinstance(node, list) else node.get(key)
                _open(draft, key, field_kind(str(key), draft["form"], value))
            elif action == "add":
                if len(node) >= 100:
                    return await answer_page(callback, "system_action_unavailable", show_alert=True)
                name = draft["path"][-1]
                if name in ARRAY:
                    node.append({})
                    _open(draft, len(node) - 1, "object")
                else:
                    node.append("")
                    draft["input"] = [len(node) - 1, "type"]
            elif action == "key":
                draft["input"] = ["key", "key"]
            elif action == "type":
                field = draft["input"][0]
                if key in {"object", "list"}:
                    node[field] = {} if key == "object" else []
                _open(draft, field, key)
            elif action == "value":
                field = draft["input"][0]
                if field == "type" and draft["path"][:1] == ["filters"] and len(draft["path"]) == 2:
                    for old_key in set(node) - {"type", *AUDIENCE_FILTER_FIELDS[key]}:
                        del node[old_key]
                node[field] = key
                draft["input"] = None
            elif action in {"up", "remove_node"}:
                last = draft["path"].pop()
                if action == "remove_node":
                    del _node(draft, draft["path"])[last]
                draft["offset"] = 0
            elif action == "remove":
                del node[key]
                draft["input"] = None
            elif action == "offset":
                draft["offset"] = key
            elif action == "close_input":
                draft["input"] = None
            await _show(callback, state, draft)
        await callback.answer()


@router.message(AdminStates.field_editor, F.text, ~F.text.startswith("/"))
async def edit_value(message: Message, state: FSMContext):
    lock = _locks.setdefault(state.key, asyncio.Lock())
    async with lock:
        draft = (await state.get_data()).get("admin_edit")
        execution = build_telegram_execution_context(message)
        if not draft or not draft["input"] or not actor_has_permission(execution.actor_id, draft["permission"]):
            return
        key, kind = draft["input"]
        value = get_message_text_for_storage(message, "plain").strip()
        try:
            if not value or len(value) > 4000:
                raise ValueError
            if kind == "key":
                if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}", value):
                    raise ValueError
                draft["input"] = [value, "type"]
            else:
                if kind == "int":
                    value = int(value)
                    if key in {"discount_percent", "coupon_discount_percent"} and not 0 <= value <= 100:
                        raise ValueError
                elif kind == "integers":
                    value = [int(x) for x in re.split(r"[,\s]+", value)]
                elif kind == "strings":
                    value = [item.strip() for item in value.split(",") if item.strip()]
                elif kind != "text":
                    raise ValueError
                _node(draft, draft["path"])[key] = value
                draft["input"] = None
        except ValueError:
            return await _show(message, state, draft, error=_label("invalid", execution.locale))
        await _show(message, state, draft)
