"""User-area router composition."""

from aiogram import Router

from bot.middlewares.page_context_reset import ResetAdminPageContextMiddleware
from bot.middlewares.user_access_guard import UserAccessGuardMiddleware

from .support import router as support_router
from .interactions import router as interactions_router
from .forms import router as forms_router
from .workflows import router as workflows_router
from .catalog import router as catalog_router
from .orders import router as orders_router
from .cart import router as cart_router
from .access import router as access_router
from .referrals import router as referrals_router
from .semantic_actions import router as semantic_actions_router
from .extension_callbacks import router as extension_callbacks_router
from .page_routes import router as page_routes_router
from .start import router as start_router
from .extension_commands import router as extension_commands_router
from .custom_pages import router as custom_pages_router


router = Router()
router.message.outer_middleware(ResetAdminPageContextMiddleware())
router.callback_query.outer_middleware(ResetAdminPageContextMiddleware())
router.message.outer_middleware(UserAccessGuardMiddleware())
router.callback_query.outer_middleware(UserAccessGuardMiddleware())

router.include_router(interactions_router)
router.include_router(orders_router)
router.include_router(cart_router)
router.include_router(access_router)
router.include_router(referrals_router)
router.include_router(catalog_router)
router.include_router(workflows_router)
router.include_router(forms_router)
router.include_router(support_router)
router.include_router(semantic_actions_router)
router.include_router(extension_callbacks_router)
router.include_router(page_routes_router)
router.include_router(start_router)
router.include_router(extension_commands_router)
router.include_router(custom_pages_router)

__all__ = ["router"]
