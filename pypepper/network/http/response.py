import http
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from pypepper.common.log import log


def build_response(code: str, data: Any, msg: str | None = None, status_code: int = http.HTTPStatus.OK) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(
            {
                "code": code,
                "msg": msg,
                "data": data,
            }
        ),
    )


def bad_request(code: str = "400") -> JSONResponse:
    return JSONResponse(
        status_code=http.HTTPStatus.BAD_REQUEST,
        content=jsonable_encoder(
            {
                "code": code,
                "msg": "Bad request",
            }
        ),
    )


def not_found(code: str = "404") -> JSONResponse:
    return JSONResponse(
        status_code=http.HTTPStatus.NOT_FOUND,
        content=jsonable_encoder(
            {
                "code": code,
                "msg": "Not found",
            }
        ),
    )


def error(
    e: Exception | None,
    code: str | None = None,
    *,
    msg: str = "Internal server error",
    expose_detail: bool = False,
) -> JSONResponse:
    """Return an HTTP 500 JSON error response while logging ``e`` internally."""
    if e is not None:
        log.error("message={}", e)

    client_msg = str(e) if (expose_detail and e is not None) else msg
    return JSONResponse(
        status_code=http.HTTPStatus.INTERNAL_SERVER_ERROR,
        content=jsonable_encoder(
            {
                "code": code,
                "msg": client_msg,
            }
        ),
    )
