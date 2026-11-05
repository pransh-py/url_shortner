"""The short host returns redirects; it never fetches a destination itself."""

from fastapi import APIRouter, Request
from fastapi.responses import Response

router = APIRouter()


@router.api_route("/{code}", methods=["GET", "HEAD"])
async def redirect_link(code: str, request: Request):
    destination = await request.app.state.resolver.resolve(code)
    return Response(
        status_code=302,
        headers={
            "Location": destination,
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )
