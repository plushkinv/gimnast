"""Channel-neutral extension operations and business registration contracts."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import asyncio
import inspect
from dataclasses import dataclass
from typing import Any

from bot.application.context import ExecutionContext
from bot.application.contracts import StartCheckoutResult, CheckoutResult
from .application import ApplicationReads
from .registry import require_capability
from .runtime_context import (
    CURRENT_EXTENSION, current_surface, ensure_mutation_allowed,
    extension_execution_context, extension_invocation, require_execution,
)


def _current_extension() -> str:
    extension_id = CURRENT_EXTENSION.get()
    if extension_id is None:
        raise PermissionError("operation requires an active extension invocation")
    return extension_id


def _public_access(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {
        key: record.get(key)
        for key in (
            "grant_id",
            "scope_key",
            "starts_at",
            "expires_at",
            "remaining_uses",
            "state",
            "is_effective",
            "reference",
        )
    }


def _public_quota(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {
        key: record.get(key)
        for key in (
            "quota_id",
            "resource_type",
            "resource_key",
            "feature_key",
            "quota_limit",
            "used",
            "remaining",
            "period",
            "reset_at",
            "expires_at",
            "state",
        )
    }


def _public_schedule(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: record.get(key) for key in (
        "id", "schedule_key", "status", "schedule_type", "timezone", "next_run_at", "last_run_at", "version",
    )}


def get_business_api() -> "ExtensionBusinessAPI":
    """Return an extension-bound facade without exposing core internals."""
    if current_surface() in {"presentation", "policy"}:
        raise PermissionError("read-only handlers use get_presentation_api")
    return ExtensionBusinessAPI(_current_extension())


@dataclass(frozen=True)
class ExtensionBusinessAPI(ApplicationReads):
    extension_id: str

    def start_admin_form(self, form_id, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.admin_start')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).start_admin_form(form_id, **values)

    def create_referral_code(self):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.create_referral_code')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_referral_code()

    def bind_referral(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.bind_referral')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).bind_referral(**values)

    def create_promo(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.create_promo')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_promo(**values)

    def update_promo(self, promo_id, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.update_promo')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_promo(promo_id, **values)

    async def issue_coupon(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.issue_coupon')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).issue_coupon(**values)

    async def issue_coupon_batch(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.issue_coupon_batch')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).issue_coupon_batch(**values)

    def configure_referral_program(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.configure_referral_program')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).configure_referral_program(**values)

    def configure_automatic_coupons(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.configure_automatic_coupons')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).configure_automatic_coupons(**values)

    def configure_lapsed_campaign(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('marketing.configure_lapsed_campaign')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).configure_lapsed_campaign(**values)

    def create_broadcast_draft(self):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.create_broadcast_draft')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_broadcast_draft()

    def stage_broadcast_message(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stage_broadcast_message')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).stage_broadcast_message(**values)

    def stage_broadcast_photo(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stage_broadcast_photo')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).stage_broadcast_photo(**values)

    def stage_broadcast_style(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stage_broadcast_style')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).stage_broadcast_style(**values)

    def stage_broadcast_poll(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stage_broadcast_poll')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).stage_broadcast_poll(**values)

    def stage_broadcast_audience(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stage_broadcast_audience')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).stage_broadcast_audience(**values)

    def save_broadcast_draft(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.save_broadcast_draft')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).save_broadcast_draft(**values)

    def discard_broadcast_draft(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.discard_broadcast_draft')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).discard_broadcast_draft(**values)

    def confirm_broadcast_draft(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.confirm_broadcast_draft')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).confirm_broadcast_draft(**values)

    async def launch_broadcast(self, **values):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.launch_broadcast')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).launch_broadcast(**values)

    async def stop_broadcast(self):
        require_capability('marketing.write', extension_id=self.extension_id)
        ensure_mutation_allowed('broadcast.stop_broadcast')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).stop_broadcast()

    def admin_enqueue_job(self, **values):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.enqueue_job')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).enqueue_job(**values)

    def cancel_job(self, job_id):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.cancel_job')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).cancel_job(job_id)

    def retry_job(self, job_id):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.retry_job')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).retry_job(job_id)

    def create_schedule(self, **values):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.create_schedule')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_schedule(**values)

    def admin_update_schedule(self, schedule_id, **values):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.update_schedule')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_schedule(schedule_id, **values)

    def set_schedule_status(self, schedule_id, **values):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.set_schedule_status')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_schedule_status(schedule_id, **values)

    def run_schedule(self, schedule_id, **values):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.run_schedule')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).run_schedule(schedule_id, **values)

    def retry_occurrence(self, occurrence_id):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.retry_occurrence')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).retry_occurrence(occurrence_id)

    def retry_event(self, origin, event_ref):
        require_capability('jobs.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('jobs.retry_event')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).retry_event(origin, event_ref)

    def create_catalog_group(self, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.create_catalog_group')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_catalog_group(**values)

    def update_catalog_group(self, group_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.update_catalog_group')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_catalog_group(group_id, **values)

    def archive_catalog_group(self, group_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.archive_catalog_group')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).archive_catalog_group(group_id, **values)

    def create_catalog_product(self, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.create_catalog_product')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_catalog_product(**values)

    def create_quick_product(self, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.create_quick_product')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_quick_product(**values)

    def update_catalog_product(self, product_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.update_catalog_product')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_catalog_product(product_id, **values)

    def set_catalog_media(self, kind, item_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.set_catalog_media')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_catalog_media(kind, item_id, **values)

    def archive_catalog_product(self, product_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.archive_catalog_product')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).archive_catalog_product(product_id, **values)

    def create_catalog_offer(self, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.create_catalog_offer')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_catalog_offer(**values)

    def update_catalog_offer(self, offer_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.update_catalog_offer')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_catalog_offer(offer_id, **values)

    def archive_catalog_offer(self, offer_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.archive_catalog_offer')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).archive_catalog_offer(offer_id, **values)

    def set_catalog_settings(self, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.set_catalog_settings')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_catalog_settings(**values)

    async def finish_manual_order(self, public_order_id):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.finish_manual_order')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).finish_manual_order(public_order_id)

    def admin_cancel_order(self, public_order_id):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.admin_cancel_order')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).admin_cancel_order(public_order_id)

    async def start_topup(self, **values):
        require_capability('commerce.checkout', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.start_topup')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).start_topup(**values)

    async def confirm_demo_payment(self, public_intent_id):
        require_capability('commerce.checkout', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.confirm_demo_payment')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).confirm_demo_payment(public_intent_id)

    async def recover_payments(self):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.recover_payments')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).recover_payments()

    def configure_payment_provider(self, provider_id, **values):
        require_capability('commerce.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('commerce.configure_payment_provider')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).configure_payment_provider(provider_id, **values)

    def update_preferences(self, **values):
        require_capability('account.write', extension_id=self.extension_id)
        ensure_mutation_allowed('accounts.update_preferences')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_preferences(**values)

    def configure_phone_verification(self, **values):
        require_capability('account.write', extension_id=self.extension_id)
        ensure_mutation_allowed('accounts.configure_phone_verification')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).configure_phone_verification(**values)

    def set_account_ban(self, account_id, **values):
        require_capability('account.write', extension_id=self.extension_id)
        ensure_mutation_allowed('accounts.set_account_ban')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_account_ban(account_id, **values)

    def save_role(self, **values):
        require_capability('account.write', extension_id=self.extension_id)
        ensure_mutation_allowed('accounts.save_role')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).save_role(**values)

    def assign_role(self, account_id, role_key, **values):
        require_capability('account.write', extension_id=self.extension_id)
        ensure_mutation_allowed('accounts.assign_role')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).assign_role(account_id, role_key, **values)

    def grant_access(self, **values):
        require_capability('access.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('access.grant_access')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).grant_access(**values)

    def provision_quota(self, **values):
        require_capability('access.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('access.provision_quota')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).provision_quota(**values)

    def revoke_access(self, grant_id, **values):
        require_capability('access.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('access.revoke_access')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).revoke_access(grant_id, **values)

    def compensate_quota(self, operation_id, **values):
        require_capability('access.manage', extension_id=self.extension_id)
        ensure_mutation_allowed('access.compensate_quota')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).compensate_quota(operation_id, **values)

    def start_form(self, form_id, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.start_form')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).start_form(form_id, **values)

    def create_form(self, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.create_form')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_form(**values)

    def clone_form_revision(self, form_id):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.clone_form_revision')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).clone_form_revision(form_id)

    def update_form_revision(self, revision_id, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.update_form_revision')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_form_revision(revision_id, **values)

    def save_form_field(self, revision_id, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.save_form_field')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).save_form_field(revision_id, **values)

    def delete_form_field(self, field_id):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.delete_form_field')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).delete_form_field(field_id)

    def publish_form(self, revision_id):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.publish_form')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).publish_form(revision_id)

    def set_form_status(self, form_id, **values):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed('forms.set_form_status')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_form_status(form_id, **values)

    async def start_workflow(self, workflow_key, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.start_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).start_workflow(workflow_key, **values)

    async def workflow_input(self, run_id, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.workflow_input')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).workflow_input(run_id, **values)

    async def cancel_workflow(self, run_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.cancel_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).cancel_workflow(run_id)

    def create_workflow(self, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.create_workflow')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_workflow(**values)

    def clone_workflow_revision(self, workflow_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.clone_workflow_revision')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).clone_workflow_revision(workflow_id)

    def update_workflow_revision(self, revision_id, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.update_workflow_revision')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).update_workflow_revision(revision_id, **values)

    def save_workflow_step(self, revision_id, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.save_workflow_step')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).save_workflow_step(revision_id, **values)

    def delete_workflow_step(self, step_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.delete_workflow_step')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).delete_workflow_step(step_id)

    def publish_workflow(self, revision_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.publish_workflow')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).publish_workflow(revision_id)

    def set_workflow_status(self, workflow_id, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.set_workflow_status')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_workflow_status(workflow_id, **values)

    async def admin_start_workflow(self, workflow_key, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.admin_start_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).admin_start_workflow(workflow_key, **values)

    async def admin_cancel_workflow(self, run_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.admin_cancel_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).admin_cancel_workflow(run_id)

    async def retry_workflow(self, run_id):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.retry_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).retry_workflow(run_id)

    async def decide_workflow(self, run_id, **values):
        require_capability('workflows.write', extension_id=self.extension_id)
        ensure_mutation_allowed('workflows.decide_workflow')
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).decide_workflow(run_id, **values)

    def assign_resource_permission(self, resource_id, **values):
        ensure_mutation_allowed('resources.assign')
        require_capability('account.write', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).assign_resource_permission(resource_id, **values)

    def resource_preferences(self, resource_id, **values):
        ensure_mutation_allowed('resources.preferences')
        require_capability('account.write', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).resource_preferences(resource_id, **values)

    def archive_resource(self, resource_id):
        ensure_mutation_allowed('resources.archive')
        require_capability('account.write', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).archive_resource(resource_id)

    async def bind_resource(self, **values):
        ensure_mutation_allowed('resources.bind')
        require_capability('telegram.write', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).bind_resource(**values)

    async def verify_resource(self, resource_id):
        ensure_mutation_allowed('resources.verify')
        require_capability('telegram.write', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        return await BusinessAPI(require_execution()).verify_resource(resource_id)

    def create_support(self, **values):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.create_support')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).create_support(**values)

    def admin_create_support(self, **values):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.admin_create_support')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).admin_create_support(**values)

    def send_support_message(self, thread_id, **values):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.send_support_message')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).send_support_message(thread_id, **values)

    def claim_support(self, thread_id):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.claim_support')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).claim_support(thread_id)

    def release_support(self, thread_id):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.release_support')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).release_support(thread_id)

    def set_support_status(self, thread_id, **values):
        require_capability('support', extension_id=self.extension_id)
        ensure_mutation_allowed('support.set_support_status')
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution()).set_support_status(thread_id, **values)

    def _forms(self, operation):
        require_capability('forms.write', extension_id=self.extension_id)
        ensure_mutation_allowed(operation)
        from bot.application.api import BusinessAPI
        return BusinessAPI(require_execution())

    def _commerce(self, operation: str):
        from bot.application.api import BusinessAPI
        ensure_mutation_allowed(operation)
        require_capability("commerce.checkout", extension_id=self.extension_id)
        return BusinessAPI(require_execution())

    def start_checkout(self, *, idempotency_key: str, items: list[Mapping[str, Any]], promo_code: str | None = None) -> StartCheckoutResult:
        return self._commerce("start_checkout").start_checkout(idempotency_key=idempotency_key, items=items, promo_code=promo_code, allow_hidden=True)

    def confirm_checkout(self, public_order_id: str, *, quote_version: int) -> CheckoutResult:
        return self._commerce("confirm_checkout").confirm_checkout(public_order_id, quote_version=quote_version)

    def add_cart_item(self, *, offer_id: int, quantity: int, expected_version: int, idempotency_key: str):
        return self._commerce("add_cart_item").add_cart_item(offer_id=offer_id, quantity=quantity, expected_version=expected_version, idempotency_key=idempotency_key)

    def set_cart_item(self, item_id: int, *, quantity: int, expected_version: int, idempotency_key: str):
        return self._commerce("set_cart_item").set_cart_item(item_id, quantity=quantity, expected_version=expected_version, idempotency_key=idempotency_key)

    def remove_cart_item(self, item_id: int, *, expected_version: int, idempotency_key: str):
        return self._commerce("remove_cart_item").remove_cart_item(item_id, expected_version=expected_version, idempotency_key=idempotency_key)

    def clear_cart(self, *, expected_version: int, idempotency_key: str):
        return self._commerce("clear_cart").clear_cart(expected_version=expected_version, idempotency_key=idempotency_key)

    def checkout_cart(self, *, expected_version: int, idempotency_key: str, promo_code: str | None = None, restart: bool = False):
        return self._commerce("checkout_cart").checkout_cart(expected_version=expected_version, idempotency_key=idempotency_key, promo_code=promo_code, restart=restart)

    def apply_order_promo(self, public_order_id: str, *, promo_code: str, quote_version: int):
        return self._commerce("apply_order_promo").apply_order_promo(public_order_id, promo_code=promo_code, quote_version=quote_version)

    def cancel_checkout(self, public_order_id: str):
        return self._commerce("cancel_checkout").cancel_checkout(public_order_id)

    def start_order_form(self, public_order_id: str, item_id: int):
        return self._commerce("start_order_form").start_order_form(public_order_id, item_id)

    def save_form_answer(self, form_session_id: str, field_key: str, *, value, expected_version: int):
        return self._forms("save_form_answer").save_form_answer(form_session_id, field_key, value=value, expected_version=expected_version)

    def complete_form(self, form_session_id: str, *, expected_version: int):
        return self._forms("complete_form").complete_form(form_session_id, expected_version=expected_version)

    def cancel_form(self, form_session_id: str, *, expected_version: int):
        return self._forms("cancel_form").cancel_form(form_session_id, expected_version=expected_version)

    async def upload_form_attachment(self, *, form_session_id: str, field_key: str, expected_version: int, media_type: str, mime_type: str, file_name: str, chunks):
        return await self._forms("upload_form_attachment").upload_form_attachment(form_session_id=form_session_id, field_key=field_key,
            expected_version=expected_version, media_type=media_type, mime_type=mime_type, file_name=file_name, chunks=chunks)

    async def upload_file(self, *, media_type: str, mime_type: str, file_name: str, chunks):
        from bot.application.api import BusinessAPI
        ensure_mutation_allowed('files.upload')
        require_capability('files', extension_id=self.extension_id)
        return await BusinessAPI(require_execution()).upload_file(media_type=media_type, mime_type=mime_type,
                                                                  file_name=file_name, chunks=chunks)

    def delete_file(self, file_id: str):
        from bot.application.api import BusinessAPI
        ensure_mutation_allowed('files.delete')
        require_capability('files', extension_id=self.extension_id)
        return BusinessAPI(require_execution()).delete_file(file_id)

    async def start_payment(self, public_order_id: str, *, provider_id: str, idempotency_key: str, expected_attempt_number: int):
        return await self._commerce("start_payment").start_payment(public_order_id, provider_id=provider_id, idempotency_key=idempotency_key, expected_attempt_number=expected_attempt_number)

    async def check_payment(self, public_intent_id: str):
        return await self._commerce("check_payment").check_payment(public_intent_id)

    def update_offer_stock(self, offer_id: int, *, enabled: bool, on_hand: int, expected_version: int,
                           reason: str, idempotency_key: str):
        return self._commerce("update_offer_stock").update_offer_stock(offer_id, enabled=enabled, on_hand=on_hand,
            expected_version=expected_version, reason=reason, idempotency_key=idempotency_key)

    def update_stock_policy(self, *, reservation_seconds: int, expected_seconds: int):
        return self._commerce("update_stock_policy").update_stock_policy(reservation_seconds=reservation_seconds, expected_seconds=expected_seconds)

    def allocate_order_stock(self, public_order_id: str, *, expected_version: int):
        return self._commerce("allocate_order_stock").allocate_order_stock(public_order_id, expected_version=expected_version)

    @property
    def context(self) -> ExecutionContext:
        return require_execution()

    @property
    def http(self) -> Any:
        from .http import ControlledExtensionHttp

        return ControlledExtensionHttp(self.extension_id)

    @property
    def storage(self) -> Any:
        require_capability("storage", extension_id=self.extension_id)
        from database.requests import get_extension_storage

        return get_extension_storage(self.extension_id)

    @property
    def files(self) -> Any:
        from bot.extensions.files import ExtensionFiles

        return ExtensionFiles(self.extension_id)

    def config(self) -> dict[str, Any]:
        from bot.utils.extension_settings import get_extension_config

        require_capability("settings", extension_id=self.extension_id)
        return get_extension_config(self.extension_id)

    def secret(self, key: str, default: str | None = None) -> str | None:
        ensure_mutation_allowed("secret access")
        from database.requests import get_extension_secret

        manifest = require_capability("settings", extension_id=self.extension_id)
        normalized = str(key or "").strip().casefold()
        if normalized not in manifest.secrets:
            raise PermissionError("extension secret is not declared in the manifest")
        return get_extension_secret(self.extension_id, normalized, default)

    def secret_state(self) -> dict[str, bool]:
        from database.requests import list_extension_secret_keys

        manifest = require_capability("settings", extension_id=self.extension_id)
        configured = set(list_extension_secret_keys(self.extension_id))
        return {key: key in configured for key in manifest.secrets}

    def access_status(self, scope_key: str) -> dict[str, Any] | None:
        """Read the current trusted actor's bounded access status."""
        require_capability("authorization.guards", extension_id=self.extension_id)
        from bot.services.access import get_access_status

        record = get_access_status(require_execution(), scope_key)
        return _public_access(record)

    def quota_status(
        self,
        feature_key: str,
        *,
        resource_type: str = "user",
        resource_key: str = "",
        required_amount: int = 1,
    ) -> dict[str, Any] | None:
        """Read the current trusted actor's bounded quota status."""
        require_capability("authorization.guards", extension_id=self.extension_id)
        from bot.services.access import get_quota_status

        record = get_quota_status(
            require_execution(),
            feature_key,
            resource_type=resource_type,
            resource_key=resource_key,
            required_amount=required_amount,
        )
        return _public_quota(record)

    def consume_quota(
        self,
        feature_key: str,
        *,
        idempotency_key: str,
        amount: int = 1,
        resource_type: str = "user",
        resource_key: str = "",
    ) -> dict[str, Any]:
        """Atomically consume only the current trusted actor's core-owned quota."""
        ensure_mutation_allowed("consume_quota")
        require_capability("authorization.guards", extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        from bot.application.errors import _input
        from bot.application.contracts import RequestKey
        import hashlib

        key = _input(RequestKey, idempotency_key)
        semantic_key = 'ext.' + hashlib.sha256(f'{self.extension_id}:{key}'.encode()).hexdigest()
        return BusinessAPI(require_execution()).consume_quota(
            feature_key=feature_key, amount=amount, resource_type=resource_type,
            resource_key=resource_key, idempotency_key=semantic_key,
        ).model_dump(mode='json')


    def consume_access(self, **values):
        ensure_mutation_allowed('access.consume')
        require_capability('authorization.guards', extension_id=self.extension_id)
        from bot.application.api import BusinessAPI
        from bot.application.access_contracts import ConsumeAccess
        from bot.application.errors import _input
        import hashlib
        body = _input(ConsumeAccess, values)
        semantic_key = 'ext.' + hashlib.sha256(f'{self.extension_id}:{body.idempotency_key}'.encode()).hexdigest()
        return BusinessAPI(require_execution()).consume_access(
            **body.model_dump(exclude={'idempotency_key'}), idempotency_key=semantic_key)

    def form_answers(
        self, field_keys: Sequence[str], *, form_session_id: str | None = None,
        workflow_run_id: str | None = None, workflow_step_key: str | None = None,
    ) -> dict[str, Any]:
        """Read selected completed values belonging to the current trusted account."""
        require_capability("forms.read", extension_id=self.extension_id)
        from bot.application.forms import read_form_answers

        answers = read_form_answers(
            field_keys, execution=require_execution(), form_session_id=form_session_id,
            workflow_run_id=workflow_run_id, workflow_step_key=workflow_step_key,
        )
        return {key: answer.value for key, answer in answers.items()}

    def publish_event(
        self, event_type: str, payload: Mapping[str, Any] | None = None, *,
        actor: Mapping[str, Any] | None = None, chat: Mapping[str, Any] | None = None,
        subject: Mapping[str, Any] | None = None, idempotency_key: str,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self._publish_event(event_type, payload, actor=actor, chat=chat, subject=subject,
                                   idempotency_key=idempotency_key, correlation_id=correlation_id)

    def _publish_event(
        self,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        actor: Mapping[str, Any] | None = None,
        chat: Mapping[str, Any] | None = None,
        subject: Mapping[str, Any] | None = None,
        idempotency_key: str,
        correlation_id: str | None = None,
        _conn=None,
    ) -> dict[str, Any]:
        ensure_mutation_allowed("publish_event")
        from bot.services.domain_events import create_domain_event, publish_domain_event

        manifest = require_capability(
            "events.publish", extension_id=self.extension_id
        )
        if actor is not None or chat is not None:
            raise PermissionError(
                "extension event actor and chat are provided by the runtime"
            )
        normalized_type = str(event_type or "").strip().casefold()
        prefix = f"ext.{self.extension_id}."
        if not normalized_type.startswith(prefix):
            raise PermissionError("extensions cannot publish core or foreign events")
        if normalized_type not in manifest.event_publications:
            raise PermissionError("event publication is not declared in the manifest")
        execution = require_execution()
        actor_id = execution.actor_id
        trusted_actor: dict[str, Any] = {
            "kind": "extension",
            "extension_id": self.extension_id,
        }
        if isinstance(actor_id, int) and not isinstance(actor_id, bool) and actor_id > 0:
            trusted_actor = {
                "kind": "user",
                "user_id": actor_id,
                "via_extension": self.extension_id,
            }
        trusted_chat = execution.event_metadata()
        envelope = create_domain_event(
            normalized_type,
            source_type="extension",
            actor=trusted_actor,
            chat=trusted_chat,
            subject=subject,
            payload=payload,
            correlation_id=correlation_id or execution.correlation_id,
            idempotency_key=idempotency_key,
        )
        record, created = publish_domain_event(envelope, _conn=_conn)
        if not created:
            import json

            requested = envelope.to_record()
            if any(json.loads(record[key]) != json.loads(requested[key])
                   for key in ('actor_json', 'subject_json', 'payload_json')):
                raise ValueError('event idempotency key was reused with another request')
        return {
            "event_id": str(record["event_id"]),
            "event_type": str(record["event_type"]),
            "created": created,
            "correlation_id": str(record["correlation_id"]),
        }

    def enqueue_job(
        self, job_name: str, payload: Mapping[str, Any] | None, *, idempotency_key: str,
        correlation_id: str | None = None, priority: int = 0, timeout_seconds: int | None = None,
        max_attempts: int | None = None, resource_id: int | None = None, message_id: int | None = None,
    ) -> dict[str, Any]:
        return self._enqueue_job(job_name, payload, idempotency_key=idempotency_key,
                                 correlation_id=correlation_id, priority=priority, timeout_seconds=timeout_seconds,
                                 max_attempts=max_attempts, resource_id=resource_id, message_id=message_id)

    def _enqueue_job(
        self,
        job_name: str,
        payload: Mapping[str, Any] | None,
        *,
        idempotency_key: str,
        correlation_id: str | None = None,
        priority: int = 0,
        timeout_seconds: int | None = None,
        max_attempts: int | None = None,
        resource_id: int | None = None,
        message_id: int | None = None,
        _conn=None,
    ) -> dict[str, Any]:
        ensure_mutation_allowed("enqueue_job")
        from bot.services.background_jobs import enqueue_background_job
        from .jobs import declared_local, job_execution_context

        manifest = require_capability("jobs", extension_id=self.extension_id)
        local = declared_local(job_name, manifest.jobs, "extension job")
        job, created = enqueue_background_job(
            f"ext.{self.extension_id}.{local}",
            {} if payload is None else payload,
            execution=job_execution_context(
                extension_id=self.extension_id,
                resource_id=resource_id,
                message_id=message_id,
            ),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            priority=priority,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            _conn=_conn,
        )
        return {
            "job_id": str(job["job_id"]),
            "job_type": str(job["job_type"]),
            "state": str(job["state"]),
            "created": created,
            "correlation_id": str(job["correlation_id"]),
        }

    def schedule_job(
        self, job_name: str, payload: Mapping[str, Any] | None, *, schedule_key: str,
        schedule_type: str, schedule_config: Mapping[str, Any], timezone_name: str = "UTC",
        misfire_policy: str = "coalesce",
    ) -> dict[str, Any]:
        """Create an owned durable schedule while retaining the initiating authority."""
        import hashlib
        from bot.services.schedules import create_schedule_definition
        from .jobs import declared_local

        manifest = require_capability("jobs", extension_id=self.extension_id)
        local = declared_local(job_name, manifest.jobs, "extension job")
        execution = require_execution()
        if not isinstance(schedule_key, str) or not schedule_key.strip() or len(schedule_key) > 128:
            raise ValueError("invalid extension schedule key")
        identity = hashlib.sha256(f"{execution.actor_id}:{schedule_key}".encode()).hexdigest()
        record, created = create_schedule_definition(
            schedule_key=f"ext.{self.extension_id}.{identity}",
            schedule_type=schedule_type, schedule_config=schedule_config,
            timezone_name=timezone_name, misfire_policy=misfire_policy,
            target_type="job", target_config={"job_type": f"ext.{self.extension_id}.{local}", "payload": payload or {}},
            owner_type="extension", owner_id=self.extension_id,
            execution=execution, _extension_owner=self.extension_id,
        )
        return {**_public_schedule(record), "created": created}

    def schedules(self, *, status: str = "all", offset: int = 0, limit: int = 50) -> dict[str, Any]:
        from database.requests import list_schedule_definitions

        require_capability("jobs", extension_id=self.extension_id)
        rows, total = list_schedule_definitions(
            owner_type="extension", owner_id=self.extension_id, filter_actor=True,
            actor_id=require_execution().actor_id, status=status, offset=offset, limit=limit,
        )
        return {"items": [_public_schedule(row) for row in rows], "total": total}

    def update_schedule(self, schedule_id: int, patch: Mapping[str, Any]) -> dict[str, Any]:
        require_capability("jobs", extension_id=self.extension_id)
        ensure_mutation_allowed("schedule.update")
        from bot.services.schedules import update_schedule_definition

        return _public_schedule(update_schedule_definition(
            schedule_id, patch, execution=require_execution(), _extension_owner=self.extension_id,
        ))

    def stop_schedule(self, schedule_id: int) -> dict[str, Any]:
        require_capability("jobs", extension_id=self.extension_id)
        ensure_mutation_allowed("schedule.stop")
        from bot.services.schedules import set_schedule_status

        return _public_schedule(set_schedule_status(
            schedule_id, "archived", execution=require_execution(), _extension_owner=self.extension_id,
        ))

    async def resume_workflow(
        self,
        run_id: str,
        *,
        idempotency_key: str,
        step_key: str | None = None,
        result: Mapping[str, Any] | None = None,
        context_patch: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        ensure_mutation_allowed("resume_workflow")
        require_capability("workflows.actions", extension_id=self.extension_id)
        from bot.services.workflow_runtime import resume_workflow_extension

        run, changed = await resume_workflow_extension(
            run_id,
            extension_id=self.extension_id,
            idempotency_key=idempotency_key,
            step_key=step_key,
            result=result,
            context_patch=context_patch,
            execution=require_execution(),
        )
        return {
            "run_id": str(run["run_id"]),
            "status": str(run["status"]),
            "current_step_key": run.get("current_step_key"),
            "changed": changed,
        }

    async def execute_action(self, action_key: str, payload: Mapping[str, Any] | None = None) -> "BusinessActionResult":
        ensure_mutation_allowed("execute_business_action")
        key = f"{self.extension_id}.{action_key}"
        return await invoke_business_action(key, payload or {}, execution=require_execution())


@dataclass(frozen=True)
class BusinessPolicyDecision:
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class BusinessActionResult:
    action_key: str
    data: Mapping[str, Any]


@dataclass(frozen=True)
class BusinessRegistration:
    extension_id: str
    key: str
    handler: Callable[..., Any]
    operations: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    permission: str | None = None
    requires_actor: bool = True


BUSINESS_ACTIONS: dict[str, BusinessRegistration] = {}
BUSINESS_POLICIES: dict[str, BusinessRegistration] = {}


def _sources(values: Sequence[str]) -> tuple[str, ...]:
    from bot.application.context import SOURCES

    if isinstance(values, (str, bytes)):
        raise TypeError("sources must be a sequence")
    result = tuple(values)
    if any(value not in SOURCES for value in result) or len(set(result)) != len(result):
        raise ValueError("sources must contain distinct supported interfaces")
    return result


def register_business_action(
    name: str,
    handler: Callable[..., Any],
    *,
    permission: str | None = None,
    requires_actor: bool = True,
    sources: Sequence[str] = (),
    replace: bool = False,
) -> str:
    """Register one manifest-declared server operation, independent of its caller UI."""
    ensure_mutation_allowed("register_business_action")
    manifest = require_capability("business.actions")
    from .registry import _local_key

    local = _local_key(name, "business action")
    if local not in manifest.business_actions:
        raise PermissionError("business action is not declared in the manifest")
    if permission is not None and permission not in {item["key"] for item in manifest.permissions}:
        raise PermissionError("business action permission must be declared by its extension")
    if not callable(handler) or type(requires_actor) is not bool:
        raise TypeError("invalid business action handler or actor requirement")
    key = f"{manifest.extension_id}.{local}"
    if key in BUSINESS_ACTIONS and not replace:
        raise ValueError("business action is already registered")
    BUSINESS_ACTIONS[key] = BusinessRegistration(
        manifest.extension_id, key, handler, sources=_sources(sources),
        permission=permission, requires_actor=requires_actor,
    )
    _record("business_actions", key)
    return key


def register_business_policy(
    name: str,
    *,
    operations: Sequence[str],
    handler: Callable[..., Any],
    sources: Sequence[str] = (),
    replace: bool = False,
) -> str:
    """Register validation/allow/deny only; pricing and financial effects stay in Core."""
    ensure_mutation_allowed("register_business_policy")
    manifest = require_capability("business.policies")
    from .registry import _local_key

    local = _local_key(name, "business policy")
    if local not in manifest.business_policies:
        raise PermissionError("business policy is not declared in the manifest")
    if isinstance(operations, (str, bytes)) or not operations or not callable(handler):
        raise TypeError("policy requires operations and a callable handler")
    if inspect.iscoroutinefunction(handler):
        raise TypeError("business validation policies must be synchronous")
    normalized = tuple(_local_key(value, "business operation") for value in operations)
    key = f"{manifest.extension_id}.{local}"
    if key in BUSINESS_POLICIES and not replace:
        raise ValueError("business policy is already registered")
    BUSINESS_POLICIES[key] = BusinessRegistration(
        manifest.extension_id, key, handler, operations=normalized, sources=_sources(sources),
    )
    _record("business_policies", key)
    return key


def evaluate_business_policies(
    operation: str,
    payload: Mapping[str, Any],
    *,
    execution: ExecutionContext,
) -> BusinessPolicyDecision:
    from .registry import _json_mapping
    from bot.utils.action_policy import ensure_action_policy_read_only

    bounded = _json_mapping(payload, "business policy input")
    for registration in tuple(BUSINESS_POLICIES.values()):
        if operation not in registration.operations:
            continue
        if registration.sources and execution.origin_source not in registration.sources:
            continue
        with extension_execution_context(execution, surface="policy"):
            with extension_invocation(registration.extension_id):
                try:
                    value = registration.handler(execution, ensure_action_policy_read_only(bounded))
                    if inspect.isawaitable(value):
                        close = getattr(value, "close", None)
                        if callable(close):
                            close()
                        raise TypeError("business validation policies must be synchronous")
                    if type(value) is bool:
                        decision = BusinessPolicyDecision(value)
                    elif isinstance(value, Mapping) and not set(value) - {"allowed", "reason"}:
                        allowed, reason = value.get("allowed"), value.get("reason", "")
                        if type(allowed) is not bool or not isinstance(reason, str) or len(reason) > 256:
                            raise ValueError("invalid business policy decision")
                        decision = BusinessPolicyDecision(allowed, reason)
                    else:
                        raise ValueError("business policy must return an allow/deny decision")
                except Exception:
                    return BusinessPolicyDecision(False, "business_policy_failed")
        if not decision.allowed:
            return decision
    return BusinessPolicyDecision(True)


async def invoke_business_action(
    action_key: str,
    payload: Mapping[str, Any],
    *,
    execution: ExecutionContext,
) -> BusinessActionResult:
    ensure_mutation_allowed("execute_business_action")
    from .registry import _json_mapping

    registration = BUSINESS_ACTIONS.get(action_key)
    if registration is None:
        raise LookupError("business action is unavailable")
    require_capability("business.actions", extension_id=registration.extension_id)
    if registration.sources and execution.origin_source not in registration.sources:
        raise PermissionError("business action does not support this interface")
    if registration.requires_actor or registration.permission:
        execution.require_actor()
    if execution.actor_id is not None:
        from bot.application.authorization import require_account_action

        require_account_action(execution)
    if registration.permission:
        from bot.services.authorization import require_permission

        require_permission(execution.actor_id, registration.permission, resource_id=execution.resource_id)
    bounded = _json_mapping(payload, "business action input")
    decision = evaluate_business_policies(action_key, bounded, execution=execution)
    if not decision.allowed:
        raise PermissionError(decision.reason or "business_policy_denied")
    with extension_execution_context(execution, surface="business"):
        with extension_invocation(registration.extension_id):
            value = registration.handler(execution, bounded)
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=30.0)
    return BusinessActionResult(action_key, _json_mapping({} if value is None else value, "business action result"))


def _record(kind: str, key: str) -> None:
    from .registration import record_registration

    record_registration(kind, key)
