"""Describe existing authorization; request enforcement stays in api.auth."""

from copy import deepcopy

from url_shortener.identity.tokens import SESSION_COOKIE

SECURITY_SCHEMES = {
    "sessionCookie": {
        "type": "apiKey",
        "in": "cookie",
        "name": SESSION_COOKIE,
        "description": (
            "Opaque browser session set by the GitHub OAuth callback. The cookie is "
            "HttpOnly, Secure and SameSite=Lax. Sign in through the dashboard; "
            "Swagger UI and browser JavaScript cannot set this cookie manually."
        ),
    },
    "csrfHeader": {
        "type": "apiKey",
        "in": "header",
        "name": "X-CSRF-Token",
        "description": (
            "Use csrf_token from GET /api/v1/session. Protected POST, PATCH and DELETE "
            "requests need this token together with its session cookie, not instead of it."
        ),
    },
}
SESSION_READ = [{"sessionCookie": []}]
# Keys in one requirement mean AND; separate requirement objects would mean OR.
SESSION_WRITE = [{"sessionCookie": [], "csrfHeader": []}]
SESSION_OPTIONAL = [{}, {"sessionCookie": []}]
LOGOUT = [{}, {"sessionCookie": [], "csrfHeader": []}]

API_DESCRIPTION = (
    "This API uses GitHub browser sessions. Swagger is an API reference; sign in "
    "through the dashboard to obtain the HttpOnly session cookie. Protected writes "
    "also require a matching CSRF token and the exact configured app Origin. "
    "The local environment has a separate, opt-in fixture mode using gated headers "
    "from direct loopback only, with Origin checks but no session CSRF. It is off "
    "by default and is deliberately not advertised as a public authentication scheme."
)
READ_DESCRIPTION = "Requires an active browser session. Returns only the signed-in owner's links."
OWNED_READ_DESCRIPTION = (
    "Requires an active browser session and ownership of the link. A missing link "
    "and another owner's link both return 404."
)
WRITE_DESCRIPTION = (
    "Requires an active browser session, its X-CSRF-Token, and an Origin header "
    "exactly matching the configured app origin. Origin is checked before sign-in: "
    "a missing or incorrect Origin returns 403 origin_rejected even without a session."
)
OWNED_WRITE_DESCRIPTION = "Owner-only operation. " + WRITE_DESCRIPTION
ADMIN_WRITE_DESCRIPTION = (
    "Administrator-only operation. The session's application role must be admin and "
    "its GitHub user ID must be in the configured admin allowlist. Current database "
    "authority is checked again inside the mutation. " + WRITE_DESCRIPTION
)

PROBLEM_CONTENT = {"application/problem+json": {}}
READ_RESPONSES = {
    401: {
        "description": "authentication_required: sign in to continue.",
        "content": PROBLEM_CONTENT,
    },
    403: {
        "description": "account_suspended: this account is not active.",
        "content": PROBLEM_CONTENT,
    },
}
OWNER_NOT_FOUND = {
    "description": "The link does not exist or belongs to another owner; both return 404.",
    "content": PROBLEM_CONTENT,
}
OWNED_READ_RESPONSES = {**READ_RESPONSES, 404: OWNER_NOT_FOUND}
WRITE_RESPONSES = {
    **READ_RESPONSES,
    403: {
        "description": (
            "origin_rejected, csrf_rejected or account_suspended. Origin is checked "
            "before authentication; CSRF is checked for the authenticated session."
        ),
        "content": PROBLEM_CONTENT,
    },
}
OWNED_WRITE_RESPONSES = {**WRITE_RESPONSES, 404: OWNER_NOT_FOUND}
ADMIN_RESPONSES = {
    **WRITE_RESPONSES,
    403: {
        "description": (
            "origin_rejected, csrf_rejected, account_suspended or forbidden. "
            "A signed-in non-administrator cannot perform this operation."
        ),
        "content": PROBLEM_CONTENT,
    },
    404: {"description": "The requested resource does not exist.", "content": PROBLEM_CONTENT},
}
SESSION_STATUS_RESPONSES = {403: READ_RESPONSES[403]}
LOGOUT_RESPONSES = {
    403: {
        "description": (
            "origin_rejected: exact Origin is always required. csrf_rejected: "
            "a live session requires its matching CSRF token."
        ),
        "content": PROBLEM_CONTENT,
    },
}


def install_openapi_security(app):
    """Keep FastAPI's generator and cache; add documentation without dependencies."""
    original_openapi = app.openapi

    def openapi():
        if app.openapi_schema is None:
            schema = original_openapi()
            schema.setdefault("components", {}).setdefault("securitySchemes", {}).update(
                deepcopy(SECURITY_SCHEMES)
            )
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
