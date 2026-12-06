"""Capability-gated delegation to the shared application contract."""
from bot.application.contracts import (
    AccountSnapshot, GroupSnapshot, ProductSnapshot, OfferSnapshot, OrderSnapshot, Page,
)
from .registry import require_capability
from .runtime_context import require_execution


class ApplicationReads:
    def credential_profile(self):
        return self._application().credential_profile()

    def phone_verification_configuration(self):
        return self._application().phone_verification_configuration()

    def resources(self, **filters):
        return self._application().resources(**filters)

    def resource(self, resource_id):
        return self._application().resource(resource_id)

    def resource_permissions(self, resource_id):
        return self._application().resource_permissions(resource_id)

    def admin_support_threads(self, *, offset=0, limit=25, user_id=None):
        return self._application().admin_support_threads(offset=offset, limit=limit, user_id=user_id)

    def _application(self):
        from bot.application.api import BusinessAPI
        require_capability("business.read", extension_id=self.extension_id)
        return BusinessAPI(require_execution())

    def account_snapshot(self) -> AccountSnapshot:
        return self._application().account_snapshot()

    def catalog_groups(self, *, offset: int = 0, limit: int = 50) -> Page[GroupSnapshot]:
        return self._application().catalog_groups(offset=offset, limit=limit)

    def products(self, group_id: int, *, offset: int = 0, limit: int = 50) -> Page[ProductSnapshot]:
        return self._application().products(group_id, offset=offset, limit=limit)

    def product(self, product_id: int) -> ProductSnapshot:
        return self._application().product(product_id)

    def offers(self, product_id: int, *, offset: int = 0, limit: int = 50) -> Page[OfferSnapshot]:
        return self._application().offers(product_id, offset=offset, limit=limit)

    def offer(self, *, offer_id: int | None = None, offer_key: str | None = None) -> OfferSnapshot:
        return self._application().offer(offer_id=offer_id, offer_key=offer_key, allow_hidden=True)

    def orders(self, *, offset: int = 0, limit: int = 25) -> Page[OrderSnapshot]:
        return self._application().orders(offset=offset, limit=limit)

    def order(self, public_order_id: str) -> OrderSnapshot:
        return self._application().order(public_order_id)

    def cart(self):
        return self._application().cart()

    def form(self, form_session_id: str):
        return self._application().form(form_session_id)

    def payment_methods(self, public_order_id: str):
        return self._application().payment_methods(public_order_id)

    def read_file(self, file_id: str):
        return self._application().read_file(file_id)

    def catalog_media(self, kind, item_id):
        return self._application().catalog_media(kind, item_id)

    def payment_attempts(self, public_order_id: str, *, offset: int = 0, limit: int = 25):
        return self._application().payment_attempts(public_order_id, offset=offset, limit=limit)


    def inventory_offers(self, *, offset: int = 0, limit: int = 25):
        return self._application().inventory_offers(offset=offset, limit=limit)

    def inventory_access(self):
        return self._application().inventory_access()

    def offer_stock(self, offer_id: int):
        return self._application().offer_stock(offer_id)

    def stock_history(self, offer_id: int, *, offset: int = 0, limit: int = 25):
        return self._application().stock_history(offer_id, offset=offset, limit=limit)

    def stock_policy(self):
        return self._application().stock_policy()

    def inventory_order(self, public_order_id: str):
        return self._application().inventory_order(public_order_id)

    def support_threads(self, *, offset=0, limit=25, public_order_id=None):
        return self._application().support_threads(offset=offset, limit=limit, public_order_id=public_order_id)

    def support_thread(self, thread_id):
        return self._application().support_thread(thread_id)

    def support_messages(self, thread_id, *, offset=0, limit=25):
        return self._application().support_messages(thread_id, offset=offset, limit=limit)

    def account_capabilities(self):
        return self._application().account_capabilities()

    def admin_accounts(self, *, offset=0, limit=25, search='', state='all'):
        return self._application().admin_accounts(offset=offset, limit=limit, search=search, state=state)

    def admin_account(self, account_id):
        return self._application().admin_account(account_id)

    def roles(self):
        return self._application().roles()

    def accesses(self, *, offset=0, limit=25):
        return self._application().accesses(offset=offset, limit=limit)

    def access(self, grant_id):
        return self._application().access(grant_id)

    def quotas(self, *, offset=0, limit=25):
        return self._application().quotas(offset=offset, limit=limit)

    def quota(self, quota_id):
        return self._application().quota(quota_id)

    def admin_accesses(self, *, user_id=None, offset=0, limit=25):
        return self._application().admin_accesses(user_id=user_id, offset=offset, limit=limit)

    def admin_quotas(self, *, user_id=None, offset=0, limit=25):
        return self._application().admin_quotas(user_id=user_id, offset=offset, limit=limit)

    def quota_history(self, quota_id, *, offset=0, limit=25, administrative=False):
        return self._application().quota_history(quota_id, offset=offset, limit=limit, administrative=administrative)

    def available_forms(self, *, offset=0, limit=25):
        return self._application().available_forms(offset=offset, limit=limit)

    def form_sessions(self, *, offset=0, limit=25):
        return self._application().form_sessions(offset=offset, limit=limit)

    def admin_forms(self, *, offset=0, limit=25):
        return self._application().admin_forms(offset=offset, limit=limit)

    def form_definition(self, form_id):
        return self._application().form_definition(form_id)

    def admin_form_sessions(self, *, user_id=None, offset=0, limit=25):
        return self._application().admin_form_sessions(user_id=user_id, offset=offset, limit=limit)

    def admin_form_answers(self, form_session_id):
        return self._application().admin_form_answers(form_session_id)

    def available_workflows(self, *, offset=0, limit=25):
        return self._application().available_workflows(offset=offset, limit=limit)

    def workflow_runs(self, *, offset=0, limit=25):
        return self._application().workflow_runs(offset=offset, limit=limit)

    def workflow_run(self, run_id):
        return self._application().workflow_run(run_id)

    def admin_workflows(self, *, offset=0, limit=25):
        return self._application().admin_workflows(offset=offset, limit=limit)

    def workflow_definition(self, workflow_id):
        return self._application().workflow_definition(workflow_id)

    def admin_workflow_runs(self, *, offset=0, limit=25, user_id=None):
        return self._application().admin_workflow_runs(offset=offset, limit=limit, user_id=user_id)

    def admin_workflow_run(self, run_id):
        return self._application().admin_workflow_run(run_id)

    def coupons(self, *, offset=0, limit=25):
        return self._application().coupons(offset=offset, limit=limit)

    def referral_overview(self):
        return self._application().referral_overview()

    def referral_rewards(self, *, offset=0, limit=25):
        return self._application().referral_rewards(offset=offset, limit=limit)

    def admin_promos(self, *, include_archived=False, offset=0, limit=25):
        return self._application().admin_promos(include_archived=include_archived, offset=offset, limit=limit)

    def admin_coupons(self, *, recipient_user_id=None, offset=0, limit=25):
        return self._application().admin_coupons(recipient_user_id=recipient_user_id, offset=offset, limit=limit)

    def referral_program(self):
        return self._application().referral_program()

    def automatic_coupons(self):
        return self._application().automatic_coupons()

    def lapsed_campaign(self):
        return self._application().lapsed_campaign()

    def preview_audience(self, **values):
        return self._application().preview_audience(**values)

    def broadcast_state(self):
        return self._application().broadcast_state()

    def broadcast_run(self, run_id):
        return self._application().broadcast_run(run_id)

    def jobs(self, *, offset=0, limit=25):
        return self._application().jobs(offset=offset, limit=limit)

    def job(self, job_id):
        return self._application().job(job_id)

    def job_overview(self):
        return self._application().job_overview()

    def admin_schedules(self, *, offset=0, limit=25):
        return self._application().schedules(offset=offset, limit=limit)

    def schedule(self, schedule_id):
        return self._application().schedule(schedule_id)

    def schedule_history(self, schedule_id, *, offset=0, limit=25):
        return self._application().schedule_history(schedule_id, offset=offset, limit=limit)

    def events(self, *, offset=0, limit=25):
        return self._application().events(offset=offset, limit=limit)

    def event(self, origin, event_ref):
        return self._application().event(origin, event_ref)

    def admin_catalog_group(self, group_id):
        return self._application().admin_catalog_group(group_id)

    def admin_catalog_product(self, product_id):
        return self._application().admin_catalog_product(product_id)

    def admin_catalog_offer(self, offer_id):
        return self._application().admin_catalog_offer(offer_id)

    def admin_catalog_groups(self, *, offset=0, limit=25):
        return self._application().admin_catalog_groups(offset=offset, limit=limit)

    def admin_catalog_products(self, *, group_id=None, offset=0, limit=25):
        return self._application().admin_catalog_products(group_id=group_id, offset=offset, limit=limit)

    def admin_catalog_offers(self, *, product_id=None, offset=0, limit=25):
        return self._application().admin_catalog_offers(product_id=product_id, offset=offset, limit=limit)

    def catalog_settings(self):
        return self._application().catalog_settings()

    def admin_orders(self, *, offset=0, limit=25, **filters):
        return self._application().admin_orders(offset=offset, limit=limit, **filters)

    def admin_order(self, public_order_id):
        return self._application().admin_order(public_order_id)

    def balance(self):
        return self._application().balance()

    def balance_history(self, *, offset=0, limit=25):
        return self._application().balance_history(offset=offset, limit=limit)

    def topup_methods(self, **values):
        return self._application().topup_methods(**values)

    def payment(self, public_intent_id):
        return self._application().payment(public_intent_id)

    def payments(self, *, offset=0, limit=25):
        return self._application().payments(offset=offset, limit=limit)

    def admin_payments(self, *, user_id=None, offset=0, limit=25):
        return self._application().admin_payments(user_id=user_id, offset=offset, limit=limit)

    def admin_payment(self, public_intent_id):
        return self._application().admin_payment(public_intent_id)

    def admin_payment_effects(self, public_intent_id):
        return self._application().admin_payment_effects(public_intent_id)

    def admin_balance(self, account_id):
        return self._application().admin_balance(account_id)

    def admin_balance_history(self, account_id, *, offset=0, limit=25):
        return self._application().admin_balance_history(account_id, offset=offset, limit=limit)

    def payment_providers(self):
        return self._application().payment_providers()

    def admin_order_payments(self, public_order_id, *, offset=0, limit=25):
        return self._application().admin_order_payments(public_order_id, offset=offset, limit=limit)

    def admin_order_forms(self, public_order_id, *, offset=0, limit=25):
        return self._application().admin_order_forms(public_order_id, offset=offset, limit=limit)

    def admin_order_jobs(self, public_order_id, *, offset=0, limit=25):
        return self._application().admin_order_jobs(public_order_id, offset=offset, limit=limit)

    def admin_order_events(self, public_order_id, *, offset=0, limit=25):
        return self._application().admin_order_events(public_order_id, offset=offset, limit=limit)

    def admin_order_accesses(self, public_order_id, *, offset=0, limit=25):
        return self._application().admin_order_accesses(public_order_id, offset=offset, limit=limit)
