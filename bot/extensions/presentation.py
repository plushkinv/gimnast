"""Read-only display data; no business effect or transport object is exposed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .application import ApplicationReads
from .business import ExtensionBusinessAPI, _current_extension
from .runtime_context import require_execution


class SelectionUnavailable(ValueError):
    """The selected object no longer belongs to the available collection."""


def get_presentation_api() -> "ExtensionPresentationAPI":
    return ExtensionPresentationAPI(_current_extension())


@dataclass(frozen=True)
class ExtensionPresentationAPI(ApplicationReads):
    extension_id: str

    @property
    def context(self):
        return require_execution()

    @property
    def storage(self) -> "ReadOnlyStorage":
        return ReadOnlyStorage(ExtensionBusinessAPI(self.extension_id).storage)

    @property
    def files(self) -> "ReadOnlyFiles":
        return ReadOnlyFiles(ExtensionBusinessAPI(self.extension_id).files)

    def config(self) -> dict[str, Any]:
        return ExtensionBusinessAPI(self.extension_id).config()

    def access_status(self, scope_key: str):
        return ExtensionBusinessAPI(self.extension_id).access_status(scope_key)

    def quota_status(self, feature_key: str, **selectors):
        return ExtensionBusinessAPI(self.extension_id).quota_status(feature_key, **selectors)

    def form_answers(self, field_keys, **selectors):
        return ExtensionBusinessAPI(self.extension_id).form_answers(field_keys, **selectors)

    async def own_membership(self, resource_id: int) -> dict[str, Any]:
        """Return the current participant's membership without exposing transport."""
        from bot.application.ports import current_presentation
        from .registry import require_capability
        from .http import CandidateHttpNotAuthorized, _VALIDATION_LIVE_REQUESTS

        require_capability("telegram.read", extension_id=self.extension_id)
        execution = require_execution()
        execution.require_actor()
        if _VALIDATION_LIVE_REQUESTS.get() is False:
            raise CandidateHttpNotAuthorized("candidate Telegram reads require live-check authorization")
        port = current_presentation()
        if port is None:
            return {"ok": False, "reason": "telegram_unavailable"}
        return await port.own_membership(resource_id, execution=execution)

    def selection_items(self, kind: str, *, scope: str = "accessible", search: str = "",
                        offset: int = 0, limit: int = 10, selected_id: int | None = None) -> dict[str, Any]:
        """Current authorized users/resources for ordinary pages and admin collections."""
        from .registry import require_capability
        from bot.services.authorization import require_permission
        from database.requests import get_all_users_paginated, list_managed_resources

        require_capability("ui.presentation", extension_id=self.extension_id)
        actor_id = require_execution().require_actor()
        search = str(search).strip()[:128]
        if scope not in {"owned", "accessible"}:
            raise ValueError("selector scope must be owned or accessible")
        if kind == "user":
            if scope != "accessible":
                raise ValueError("user selection requires accessible scope")
            require_permission(actor_id, "core.users.view")
            rows, total = get_all_users_paginated(
                offset=offset, limit=limit, search=search, user_id=selected_id,
            )
            items = [{"id": str(row["id"]), "title": str(row.get("username") or row["id"]),
                      "subtitle": str(row.get("telegram_id") or "")} for row in rows]
        elif kind in {"chat", "channel"}:
            rows, total = list_managed_resources(
                owner_user_id=actor_id if scope == "owned" else None,
                resource_types=("channel",) if kind == "channel" else ("group", "supergroup", "topic"),
                search=search, resource_id=selected_id, offset=offset, limit=limit,
                visible_to_actor_id=actor_id, additional_permission=f"{self.extension_id}.telegram_write",
            )
            items = [{"id": str(row["id"]), "title": str(row.get("title") or row["chat_id"]),
                      "subtitle": str(row.get("username") or row["resource_type"])} for row in rows]
        else:
            raise ValueError("selector kind must be user, chat or channel")
        for item in items:
            item["title"] = item["title"][:160]
        return {"items": items, "total": total}


@dataclass(frozen=True)
class ReadOnlyStorage:
    _storage: Any

    def get(self, key: str, default: Any = None) -> Any:
        return self._storage.get(key, default)

    def items(self, prefix: str | None = None) -> dict[str, Any]:
        return self._storage.items(prefix)

    def table(self, name: str) -> "ReadOnlyTable":
        return ReadOnlyTable(self._storage.table(name))

    def model(self, model, table_name, *, owner_field='account_id', admin_permission=None):
        return ReadOnlyRepository(self._storage.model(model, table_name, owner_field=owner_field,
                                                      admin_permission=admin_permission))


@dataclass(frozen=True)
class ReadOnlyRepository:
    _repository: Any

    def get(self, identity):
        return self._repository.get(identity)

    def find(self, **query):
        return self._repository.find(**query)

    def count(self, **query):
        return self._repository.count(**query)

    def files(self, identity):
        return self._repository.files(identity)


@dataclass(frozen=True)
class ReadOnlyTable:
    _table: Any

    def get_by(self, column: str, value: Any):
        return self._table.get_by(column, value)

    def find(self, filters=None, *, limit: int = 100):
        return self._table.find(filters, limit=limit)


@dataclass(frozen=True)
class ReadOnlyFiles:
    _files: Any

    def read_temp_bytes(self, relative_path: str) -> bytes:
        return self._files.read_temp_bytes(relative_path)

    def read_data_bytes(self, relative_path: str) -> bytes:
        return self._files.read_data_bytes(relative_path)

    def read_data_text(self, relative_path: str) -> str:
        return self._files.read_data_text(relative_path)
