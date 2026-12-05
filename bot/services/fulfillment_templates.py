"""Reusable stock fulfillment workflows composed from ordinary core actions."""

from __future__ import annotations
from localization.runtime import ui_text
from bot.services.locale import installation_locale

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bot.services.access import normalize_offer_access_config
from bot.services.catalog import update_offer_definition
from bot.services.workflow_actions import normalize_workflow_action_config
from bot.services.workflow_definitions import (
    create_workflow,
    normalize_workflow_key,
    publish_workflow_revision,
    save_workflow_step,
)
from database.requests import get_offer_record


STOCK_FULFILLMENT_TEMPLATE_KEYS = (
    "digital_delivery",
    "service_request",
    "access_grant",
)


@dataclass(frozen=True)
class FulfillmentTemplateResult:
    template_key: str
    workflow: Mapping[str, Any]
    revision: Mapping[str, Any]
    offer: Mapping[str, Any] | None = None


def list_stock_fulfillment_templates() -> tuple[dict[str, str], ...]:
    return (
        {
            "template_key": "digital_delivery",
            "title": ui_text('runtime.bb138b635caf'),
            "description": ui_text('runtime.c2a6c11af3c2'),
        },
        {
            "template_key": "service_request",
            "title": ui_text('runtime.1d22b435e68c'),
            "description": ui_text('runtime.69719bd3c712'),
        },
        {
            "template_key": "access_grant",
            "title": ui_text('runtime.8ff80c24b9c4'),
            "description": ui_text('runtime.f419c70c0df9'),
        },
    )


def _template_steps(
    template_key: str, configuration: Mapping[str, Any]
) -> list[dict[str, Any]]:
    config = dict(configuration)
    if template_key == "digital_delivery":
        unknown = set(config) - {"delivery_action", "delivery_config"}
        if unknown:
            raise ValueError(f"unknown digital template fields: {sorted(unknown)}")
        action = str(config.get("delivery_action") or "show_page").strip().casefold()
        if action not in {
            "send_generated_file",
            "show_page",
        }:
            raise ValueError("unsupported digital delivery action")
        action_config = normalize_workflow_action_config(
            action, config.get("delivery_config")
        )
        return [
            {
                "step_key": "deliver",
                "position": 0,
                "action_type": action,
                "action_config": action_config,
                "next_step_key": "complete",
            },
            {
                "step_key": "complete",
                "position": 1,
                "action_type": "complete_subject",
                "action_config": {"status": "completed"},
            },
        ]
    if template_key == "service_request":
        unknown = set(config) - {"permission_key", "page_key"}
        if unknown:
            raise ValueError(f"unknown service template fields: {sorted(unknown)}")
        permission = str(config.get("permission_key") or "core.orders.manage")
        notify = normalize_workflow_action_config(
            "notify_admin",
            {
                "permission_key": permission,
                "page_key": config.get("page_key") or "workflow_service_request_notice",
            },
        )
        wait = normalize_workflow_action_config(
            "await_admin",
            {
                "permission_key": permission,
            },
        )
        return [
            {
                "step_key": "notify",
                "position": 0,
                "action_type": "notify_admin",
                "action_config": notify,
                "next_step_key": "review",
            },
            {
                "step_key": "review",
                "position": 1,
                "action_type": "await_admin",
                "action_config": wait,
                "next_step_key": "complete",
            },
            {
                "step_key": "complete",
                "position": 2,
                "action_type": "complete_subject",
                "action_config": {"status": "completed"},
            },
        ]
    if template_key == "access_grant":
        unknown = set(config) - {"config_key"}
        if unknown:
            raise ValueError(f"unknown access template fields: {sorted(unknown)}")
        grant = normalize_workflow_action_config(
            "grant_access", {"config_key": config.get("config_key")}
        )
        return [
            {
                "step_key": "grant",
                "position": 0,
                "action_type": "grant_access",
                "action_config": grant,
                "next_step_key": "complete",
            },
            {
                "step_key": "complete",
                "position": 1,
                "action_type": "complete_subject",
                "action_config": {"status": "completed"},
            },
        ]
    raise ValueError("unknown stock fulfillment template")


def create_stock_fulfillment_template(
    *,
    template_key: object,
    workflow_key: object,
    title: object,
    configuration: Mapping[str, Any] | None = None,
    offer_id: int | None = None,
    execution: ExecutionContext,
) -> FulfillmentTemplateResult:
    """Create, publish, and optionally bind one ordinary immutable workflow."""
    require_permission(execution.require_actor(), "core.workflows.manage")
    if offer_id is not None:
        require_permission(execution.require_actor(), "core.catalog.manage")
    normalized_template = str(template_key or "").strip().casefold()
    if normalized_template not in STOCK_FULFILLMENT_TEMPLATE_KEYS:
        raise ValueError("unknown stock fulfillment template")
    normalized_workflow_key = normalize_workflow_key(workflow_key)
    config = dict(configuration or {})
    steps = _template_steps(normalized_template, config)

    offer = get_offer_record(int(offer_id)) if offer_id is not None else None
    if offer_id is not None and offer is None:
        raise KeyError("Offer not found")
    if normalized_template == "access_grant" and offer is not None:
        access_config = normalize_offer_access_config(offer.get("access_config_json"))
        configured_keys = {item["key"] for item in access_config.get("grants", [])}
        if str(config.get("config_key") or "").strip().casefold() not in configured_keys:
            raise ValueError("Offer does not contain the template access config key")

    workflow, revision = create_workflow(
        workflow_key=normalized_workflow_key,
        title=title,
        audience="user",
        description={
            installation_locale(): ui_text('runtime.95a63a173b5b', p0=f'{normalized_template}')
        },
        trigger_type="payment_confirmation",
        trigger_config={},
        owner_type="core",
        owner_id="core.fulfillment_templates",
        is_system=False,
        execution=execution,
    )
    for step in steps:
        save_workflow_step(int(revision["id"]), step, execution=execution)
    workflow, revision = publish_workflow_revision(int(revision["id"]), execution=execution)

    hydrated_offer = None
    if offer is not None:
        quantity_mode = "single"
        if normalized_template == "service_request":
            quantity_mode = "workflow"
        elif normalized_template == "access_grant" and offer["quantity_mode"] in {"access_duration", "access_capacity"}:
            quantity_mode = offer["quantity_mode"]
        hydrated_offer = update_offer_definition(
            int(offer["id"]),
            {"fulfillment_workflow_revision_id": int(revision["id"]), "quantity_mode": quantity_mode},
            expected_version=int(offer["version"]),
            execution=execution,
        )
    return FulfillmentTemplateResult(
        normalized_template,
        workflow,
        revision,
        hydrated_offer,
    )


__all__ = [
    "FulfillmentTemplateResult",
    "STOCK_FULFILLMENT_TEMPLATE_KEYS",
    "create_stock_fulfillment_template",
    "list_stock_fulfillment_templates",
]
