"""Risposte di errore standardizzate secondo la specifica Diamond Sync v2.0.0."""

from __future__ import annotations

from typing import Any
from fastapi.responses import JSONResponse


class ApiError(Exception):
    """Eccezione applicativa convertita automaticamente nel formato JSON richiesto dall'app."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}

    def to_response(self) -> JSONResponse:
        error_payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        error_payload.update(self.extra)
        return JSONResponse(
            status_code=self.status_code,
            content={"error": error_payload},
            media_type="application/json; charset=UTF-8",
        )


def error_response(
    status_code: int,
    code: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    return ApiError(status_code=status_code, code=code, message=message, extra=extra).to_response()
