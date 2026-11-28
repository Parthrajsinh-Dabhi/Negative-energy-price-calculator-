"""Error bodies `{error, message_de, message_en}` (never a stack trace) and the handlers that produce them."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("api")


class ApiError(Exception):
    """An error the user should see in plain words."""

    def __init__(self, status: int, error: str, message_de: str, message_en: str,
                 details: Optional[Any] = None):
        super().__init__(message_en)
        self.status = status
        self.body = {"error": error, "message_de": message_de, "message_en": message_en}
        if details is not None:
            self.body["details"] = details


def error_body(error: str, message_de: str, message_en: str) -> dict:
    return {"error": error, "message_de": message_de, "message_en": message_en}


def pydantic_details(exc) -> list[dict]:
    """[{loc, msg}] of a pydantic ValidationError / RequestValidationError, without input values."""
    out = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e.get("loc", ()) if p not in ("body",))
        out.append({"loc": loc, "msg": str(e.get("msg", ""))})
    return out[:20]


def _details_text(details: list[dict]) -> str:
    parts = [f"{d['loc']}: {d['msg']}" if d["loc"] else d["msg"] for d in details[:3]]
    more = f" (+{len(details) - 3})" if len(details) > 3 else ""
    return "; ".join(parts) + more


def invalid_site(exc) -> ApiError:
    details = pydantic_details(exc)
    text = _details_text(details)
    return ApiError(422, "invalid_site",
                    f"Die Anlagendaten sind unvollständig oder nicht stimmig. Bitte prüfen Sie die Einrichtung ({text}).",
                    f"The site settings are incomplete or inconsistent. Please check the setup ({text}).",
                    details)


_HTTP_TEXT = {
    404: ("not_found", "Diese Seite oder Adresse gibt es nicht.", "This page or address does not exist."),
    405: ("method_not_allowed", "Diese Anfrage ist hier nicht erlaubt.", "This request is not allowed here."),
}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse(exc.body, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        details = pydantic_details(exc)
        text = _details_text(details)
        return JSONResponse({**error_body("invalid_request",
                                          f"Die Anfrage ist unvollständig oder fehlerhaft ({text}).",
                                          f"The request is incomplete or malformed ({text})."),
                             "details": details}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code, de, en = _HTTP_TEXT.get(exc.status_code, (f"http_{exc.status_code}",
                                                         "Die Anfrage konnte nicht bearbeitet werden.",
                                                         "The request could not be processed."))
        return JSONResponse(error_body(code, de, en), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        log.exception("unexpected error on %s %s", request.method, request.url.path)
        return JSONResponse(error_body("internal",
                                       "Ein interner Fehler ist aufgetreten. Bitte versuchen Sie es später erneut.",
                                       "An internal error occurred. Please try again later."), status_code=500)
