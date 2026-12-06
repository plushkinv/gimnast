"""Administrator router composition for the retained platform."""

from aiogram import Router

from bot.handlers.admin.access import router as access_router
from bot.handlers.admin.backups import router as backups_router
from bot.handlers.admin.bot_templates import router as bot_templates_router
from bot.handlers.admin.broadcast import router as broadcast_router
from bot.handlers.admin.broadcast_editor import router as broadcast_editor_router
from bot.handlers.admin.catalog import router as catalog_router
from bot.handlers.admin.commerce import router as commerce_router
from bot.handlers.admin.customization_reset import router as customization_reset_router
from bot.handlers.admin.field_editor import router as field_editor_router
from bot.handlers.admin.forms import router as forms_router
from bot.handlers.admin.inventory import router as inventory_router
from bot.handlers.admin.jobs import router as jobs_router
from bot.handlers.admin.main import router as main_router
from bot.handlers.admin.marketing import router as marketing_router
from bot.handlers.admin.message_editor import router as message_editor_router
from bot.handlers.admin.payment_setup import router as payment_setup_router
from bot.handlers.admin.resources import router as resources_router
from bot.handlers.admin.support import router as support_router
from bot.handlers.admin.system import router as system_router
from bot.handlers.admin.users_list import router as users_router
from bot.handlers.admin.web_project import router as web_project_router
from bot.handlers.admin.workflows import router as workflows_router
from bot.handlers.admin.yadreno_admin import router as yadreno_admin_router

admin_router = Router()
admin_router.include_router(backups_router)
admin_router.include_router(field_editor_router)
admin_router.include_router(main_router)
admin_router.include_router(yadreno_admin_router)
admin_router.include_router(bot_templates_router)
admin_router.include_router(web_project_router)
admin_router.include_router(catalog_router)
admin_router.include_router(inventory_router)
admin_router.include_router(payment_setup_router)
admin_router.include_router(commerce_router)
admin_router.include_router(access_router)
admin_router.include_router(marketing_router)
admin_router.include_router(forms_router)
admin_router.include_router(jobs_router)
admin_router.include_router(workflows_router)
admin_router.include_router(message_editor_router)
admin_router.include_router(resources_router)
admin_router.include_router(broadcast_router)
admin_router.include_router(broadcast_editor_router)
admin_router.include_router(users_router)
admin_router.include_router(support_router)
admin_router.include_router(system_router)
admin_router.include_router(customization_reset_router)
