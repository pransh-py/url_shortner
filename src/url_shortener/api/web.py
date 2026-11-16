"""Serve the small dashboard shell and its explicitly named assets."""

import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()
WEB = Path(__file__).resolve().parents[1] / "web"
DETAIL_PATH = re.compile(
    r"/links/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
        "object-src 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
ASSET_HEADERS = {"X-Content-Type-Options": "nosniff"}


def is_web_path(path: str) -> bool:
    return (
        path in {"/", "/assets/app.css", "/assets/app.js"}
        or DETAIL_PATH.fullmatch(path) is not None
    )


@router.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/links/{link_id}", methods=["GET", "HEAD"], include_in_schema=False)
async def dashboard():
    return FileResponse(WEB / "index.html", media_type="text/html", headers=PAGE_HEADERS)


@router.api_route("/assets/app.css", methods=["GET", "HEAD"], include_in_schema=False)
async def stylesheet():
    return FileResponse(WEB / "app.css", media_type="text/css", headers=ASSET_HEADERS)


@router.api_route("/assets/app.js", methods=["GET", "HEAD"], include_in_schema=False)
async def browser_script():
    return FileResponse(WEB / "app.js", media_type="text/javascript", headers=ASSET_HEADERS)
