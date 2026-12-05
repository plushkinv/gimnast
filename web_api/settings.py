"""Installation-owned web infrastructure settings, independent of UI activation."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def public_origin(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("public origin must be an HTTPS origin without credentials or path")
    port = parsed.port
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    return f"https://{host}" + (f":{port}" if port and port != 443 else "")


@dataclass(frozen=True)
class WebSettings:
    enabled: bool = False
    origin: str = ""
    bind: str = "127.0.0.1"
    port: int = 8080
    trusted_proxies: tuple[str, ...] = ("127.0.0.1/32", "::1/128")
    installation_id: str = ""
    proxy_mode: str = "external"
    ready: bool = False

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.ready) is not bool:
            raise ValueError("web readiness flags must be booleans")
        if self.proxy_mode not in {"external", "managed-nginx"}:
            raise ValueError("invalid proxy mode")
        if not isinstance(self.installation_id, str) or (self.installation_id and not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", self.installation_id)):
            raise ValueError("invalid installation identity")
        if not isinstance(self.trusted_proxies, tuple) or not self.trusted_proxies:
            raise ValueError("explicit trusted proxies are required")
        address = ipaddress.ip_address(self.bind)
        if not (address.is_loopback or (address.is_private and not address.is_unspecified and not address.is_multicast)):
            raise ValueError("web upstream must use loopback or an explicit private address")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("invalid upstream port")
        if self.origin:
            object.__setattr__(self, "origin", public_origin(self.origin))
        if self.enabled and (not self.origin or not self.installation_id):
            raise ValueError("enabled web listener requires origin and installation identity")
        for network in self.trusted_proxies:
            parsed = ipaddress.ip_network(network, strict=True)
            if not parsed.is_private or parsed.prefixlen == 0:
                raise ValueError("trusted proxies must be explicit private networks")

    @property
    def callback_url(self) -> str:
        return self.origin + "/api/v1/auth/telegram/callback"


def load_settings(project_root: Path = PROJECT_ROOT) -> WebSettings:
    path = project_root / "web_runtime" / "private" / "settings.json"
    if not path.exists():
        return WebSettings()
    if any(parent.is_symlink() for parent in (path, path.parent, path.parent.parent)) or path.stat().st_size > 16384:
        raise ValueError("unsafe web settings file")
    data = json.loads(path.read_text(encoding="utf-8"))
    if "trusted_proxies" in data:
        data["trusted_proxies"] = tuple(data["trusted_proxies"])
    return WebSettings(**data)
