"""FSM states used by the retained user support flow."""

from aiogram.fsm.state import State, StatesGroup


class SupportUserStates(StatesGroup):
    waiting_for_message = State()


__all__ = ["SupportUserStates"]
