"""Safe HTTP error responses shared by both applications."""

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

from url_shortener.api.problems import Problem, response

HTTP_CODES = {
    404: "not_found",
    405: "method_not_allowed",
}


def install_error_handlers(app: FastAPI) -> None:
    """Register shared error handlers on the supplied application."""

    @app.exception_handler(Problem)
    async def problem_handler(request, error):
        return response(error)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        detail = (
            "The requested resource was not found."
            if error.status_code == 404
            else "The HTTP request could not be handled."
        )

        result = response(
            Problem(
                error.status_code,
                HTTP_CODES.get(error.status_code, "http_error"),
                detail,
            )
        )

        for name, value in (error.headers or {}).items():
            if name.lower() == "allow":
                result.headers["Allow"] = value

        return result

    @app.exception_handler(RequestValidationError)
    async def request_error(request, error):
        return response(
            Problem(
                422,
                "validation_failed",
                "The request contains invalid fields.",
            )
        )
