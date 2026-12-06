"""Classify Yadreno Admin failures for the release-owned Telegram interface."""
from __future__ import annotations

from bot.services.yadreno_admin import YadrenoAdminError


def yadreno_admin_error_page(error: YadrenoAdminError, *, cancelling: bool = False) -> tuple[str, dict]:
    """Expose safe authored details; stock labels and recovery hints live in the assistant catalogs."""
    if error.kind == "configuration":
        return "yaa_error_configuration", {}
    if error.kind == "authentication" or error.status_code in {401, 403} or "invalid api_key" in str(error).casefold():
        return "yaa_error_authentication", {}
    if error.kind == "protocol" and error.status_code in {400, 422}:
        return "yaa_error_request_format", {"http_status": error.status_code}
    local_pages = {
        "upload_limit": "yaa_error_upload_limit", "upload_missing": "yaa_error_upload_missing",
        "upload_failed": "yaa_error_upload_failed", "upload_empty": "yaa_error_upload_empty",
        "runtime_context": "yaa_error_runtime_context",
        "broadcast_contract": "yaa_error_broadcast_contract",
        "customization_contract": "yaa_error_customization_contract",
        "outcome_unknown": "yaa_error_outcome_unknown",
    }
    if error.kind in local_pages:
        return local_pages[error.kind], {"max_mb": error.details.get("max_mb")}
    detail = str(error.user_message or "")
    if cancelling:
        return "yaa_error_cancel", {"detail": detail}
    if error.kind == "maintenance":
        return "yaa_error_maintenance", {"detail": detail}
    if error.kind == "service_unavailable":
        return "yaa_error_unavailable", {"detail": detail}
    return ("yaa_error_request" if detail else "yaa_error_transport"), {"detail": detail}
