"""FSM states used by retained administrator workflows."""

from aiogram.fsm.state import State, StatesGroup


class AdminStates(StatesGroup):
    admin_menu = State()
    users_menu = State()
    users_list = State()
    user_view = State()
    waiting_user_id = State()
    resource_waiting_reference = State()
    support_waiting_message = State()
    broadcast_menu = State()
    broadcast_waiting_message = State()
    waiting_for_message = State()
    waiting_for_link_url = State()
    waiting_for_link_button_name = State()
    extension_setting_value = State()
    extension_admin_collection_search = State()
    extension_admin_form_value = State()
    custom_reset_confirm_phrase = State()
    yadreno_waiting_api_key = State()
    yadreno_chat = State()
    inventory_policy = State()
    catalog_quick_group_name = State()
    catalog_quick_product_name = State()
    catalog_quick_product_price = State()
    field_editor = State()
    payment_provider_field = State()
    payment_provider_review = State()
    payment_rate = State()
    order_filter_value = State()


__all__ = ["AdminStates"]
