class FieldError(Exception):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(field, message)
        self.field = field
        self.message = message


class ValidationFailed(Exception):
    """Every field error found in one request; becomes a stored 422 later."""

    def __init__(self, errors: list[FieldError]) -> None:
        super().__init__("request validation failed")
        self.errors = tuple(errors)
