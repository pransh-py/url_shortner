"""Safe, consistent HTTP failures; never serialize driver errors or submitted input."""

from http import HTTPStatus

from fastapi.responses import JSONResponse

from url_shortener.domain.errors import ValidationFailed


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str, *, errors=None, retry_after=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.errors = errors
        self.retry_after = retry_after

    def body(self) -> dict[str, object]:
        body = {
            "type": "about:blank",
            "title": HTTPStatus(self.status).phrase,
            "status": self.status,
            "detail": self.detail,
            "code": self.code,
        }
        if self.errors is not None:
            body["errors"] = self.errors
        return body


def validation_problem(error: ValidationFailed) -> Problem:
    return Problem(
        422,
        "validation_failed",
        "The request contains invalid fields.",
        errors=[{"field": item.field, "message": item.message} for item in error.errors],
    )


def response(problem: Problem) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if problem.retry_after is not None:
        headers["Retry-After"] = str(problem.retry_after)
    return JSONResponse(
        problem.body(),
        status_code=problem.status,
        media_type="application/problem+json",
        headers=headers,
    )


def unavailable() -> Problem:
    return Problem(
        503, "dependency_unavailable", "The service is temporarily unavailable.", retry_after=1
    )


def not_found() -> Problem:
    return Problem(404, "not_found", "The requested resource was not found.")
