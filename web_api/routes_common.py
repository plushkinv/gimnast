"""Composition helpers for ordinary typed aiohttp route modules."""
from aiohttp import web
from aiohttp_pydantic.decorator import inject_params
from bot.application.contracts import PublicModel
from .protocol import validation_error

routes = web.RouteTableDef()
typed = inject_params.and_request(on_validation_error=validation_error)


class EmptyInput(PublicModel):
    pass


def api(request):
    from bot.application.api import BusinessAPI
    return BusinessAPI(request['gimnast_execution'])


def response(model):
    return web.json_response(model.model_dump(mode='json', by_alias=True))
