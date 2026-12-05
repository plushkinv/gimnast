"""Reproducible schema export from native route annotations, without runtime I/O."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from aiohttp import web
from aiohttp_pydantic.oas.view import generate_oas
from aiohttp_pydantic.oas.pydantic_schema_to_oas import add_or_replace_translater

from bot.application.contracts import ErrorResponse
from .routes import routes


def application_schema(application: web.Application) -> dict:
    # 2.6's OpenAPI 3.0 translator cannot handle unions of model references.
    # Its documented hook keeps Pydantic's native JSON Schema for OpenAPI 3.1.
    add_or_replace_translater("3.0.0", lambda schema: None)
    schema = generate_oas([application], title_spec="gimnast Business API", version_spec="1")
    errors = ErrorResponse.model_json_schema()
    schema["openapi"] = "3.1.0"
    schema.setdefault("components", {}).setdefault("schemas", {})["ErrorResponse"] = errors
    schema["components"]["securitySchemes"] = {
        "session": {"type": "apiKey", "in": "cookie", "name": "__Host-gimnast-session"},
    }
    for route in application.router.routes():
        path = route.resource.canonical
        operations = schema.get("paths", {}).get(path, {})
        methods = operations if route.method == "*" else [route.method.lower()]
        for method in methods:
            operation = operations.get(method)
            if operation is None:
                continue
            policy = getattr(route.handler, "__gimnast_http_access__", None)
            base = route.name or (path.strip("/").replace("/", ".").replace("{", "").replace("}", ""))
            operation["operationId"] = base + "." + method
            operation["security"] = [{"session": []}] if policy and policy.access == "user" else []
            if policy:
                operation["x-gimnast-access"] = policy.access
            if route.name in {"forms.upload", "files.upload"}:
                operation["requestBody"] = {"required": True, "content": {"multipart/form-data": {"schema": {
                    "type": "object", "additionalProperties": False, "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary", "description": "At most 20 MiB; validated against the selected media type and binding policy."}}}}}}
            if route.name in {"files.read", "catalog.media"}:
                operation["responses"]["200"]["content"] = {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}
            if "requestBody" in operation:
                operation["requestBody"]["required"] = True
            if not path.startswith("/api/v1/"):
                # Ordinary handlers own their native responses and provider protocol.
                continue
            for status in (400, 401, 403, 404, 409, 413, 415, 429, 500, 503):
                operation["responses"].setdefault(str(status), {
                    "description": "Bounded error code; no submitted values or internal exception text.",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
                })
    return schema


def core_schema() -> dict:
    application = web.Application()
    application.add_routes(routes)
    return application_schema(application)


def encoded_schema() -> str:
    return json.dumps(core_schema(), ensure_ascii=False, sort_keys=True, indent=2) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "web/openapi.json")
    args = parser.parse_args()
    content = encoded_schema()
    if args.check:
        if not args.output.is_file() or args.output.read_text(encoding="utf-8") != content:
            raise SystemExit("OpenAPI artifact is stale; regenerate the API contract")
    else:
        args.output.write_text(content, encoding="utf-8", newline="\n")
