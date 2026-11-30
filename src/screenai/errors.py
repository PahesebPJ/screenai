from __future__ import annotations

from typing import Literal

ErrorKind = Literal["auth", "rate_limit", "unavailable", "timeout", "bad_request", "not_found", "config", "billing", "unknown"]

RETRYABLE: frozenset[str] = frozenset({"rate_limit", "unavailable", "timeout"})

_HINTS: dict[str, str] = {
    "auth": "Revisa la API key (screenai provider key <proveedor>)",
    "rate_limit": "Cuota agotada o demasiadas peticiones",
    "unavailable": "El servicio no está disponible ahora",
    "timeout": "La petición tardó demasiado",
    "not_found": "El modelo no existe o no tienes acceso (screenai model list)",
    "config": "Revisa la configuración (screenai config validate)",
}

BILLING_URLS: dict[str, str] = {
    "gemini": "https://aistudio.google.com/apikey",
    "openai": "https://platform.openai.com/settings/organization/billing/overview",
    "claude": "https://console.anthropic.com/settings/billing",
}

# Markers of "this model/account has no paid quota", as opposed to a transient rate limit.
# Gemini's ordinary 429s also mention "plan and billing details", so "billing" alone is not a signal.
_BILLING_MARKERS = ("limit: 0", "insufficient_quota", "credit balance is too low")


class ScreenAIError(Exception):
    """Base error; its message is always safe to show to the user (no secrets)."""


class ConfigError(ScreenAIError):
    pass


class ProviderError(ScreenAIError):
    def __init__(self, kind: ErrorKind, message: str, *, provider: str = "", model: str = "",
                 status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.provider = provider
        self.model = model
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE

    def user_message(self) -> str:
        where = f"{self.provider}:{self.model}" if self.model else self.provider
        if self.kind == "billing":
            url = BILLING_URLS.get(self.provider, "")
            tail = f": activa la facturación en {url}" if url else ""
            return f"[{where}] Este modelo requiere facturación{tail}"
        hint = _HINTS.get(self.kind, "")
        base = f"[{where}] {self}" if where else str(self)
        return f"{base} — {hint}" if hint else base


def kind_from_status(status: int | None, message: str = "") -> ErrorKind:
    """Map an HTTP status (plus provider message quirks) to an ErrorKind."""
    low = message.lower()
    if status in (401, 403) or "api key" in low or "api_key" in low:
        return "auth"
    if status == 429 or "resource_exhausted" in low or "quota" in low:
        return "rate_limit"
    if status == 404:
        return "not_found"
    if status in (408, 504):
        return "timeout"
    if status is not None and status >= 500:
        return "unavailable"
    if status is not None and 400 <= status < 500:
        return "bad_request"
    return "unknown"


def billing_error(raw_message: str, *, provider: str, model: str, status: int | None) -> ProviderError | None:
    """Detect a quota-zero / no-credit error from the untruncated provider message.

    Retrying or falling back would only hide it, so it is reported as its own non-retryable kind.
    """
    low = raw_message.lower()
    if not any(marker in low for marker in _BILLING_MARKERS):
        return None
    return ProviderError("billing", "el modelo no tiene cuota en tu plan", provider=provider, model=model,
                         status=status)
