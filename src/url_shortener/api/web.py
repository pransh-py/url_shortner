"""Serve the small dashboard shell and its explicitly named assets."""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter()
WEB = Path(__file__).resolve().parents[1] / "web"
DETAIL_PATH = re.compile(
    r"/links/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
        "object-src 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
ASSET_HEADERS = {"X-Content-Type-Options": "nosniff"}


# The middleware and the file handler share this exact list. A newly added file
# in the package is private until explicitly exposed here.
ASSETS = {
    f"/assets/{name}": (WEB / name, media_type)
    for media_type, names in {
        "text/css": ("app.css", "motion/motion.css"),
        "text/javascript": (
            "app.js",
            "site.js",
            "motion/motion.js",
            "sky.js",
        ),
        "image/svg+xml": (
            "architecture.svg",
            "architecture-mobile.svg",
            "aws.svg",
            "aws-mobile.svg",
        ),
        "image/webp": ("horizon.webp",),
        "font/woff2": ("fonts/epilogue.woff2", "fonts/jetbrains.woff2", "fonts/serif.woff2"),
        "application/octet-stream": ("architecture.excalidraw", "aws.excalidraw"),
    }.items()
    for name in names
}


def is_web_path(path: str) -> bool:
    return path == "/" or path in ASSETS or DETAIL_PATH.fullmatch(path) is not None


@router.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/links/{link_id}", methods=["GET", "HEAD"], include_in_schema=False)
async def dashboard():
    return FileResponse(WEB / "index.html", media_type="text/html", headers=PAGE_HEADERS)


@router.api_route("/assets/{name:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def asset(name: str):
    entry = ASSETS.get(f"/assets/{name}")
    if entry is None:
        raise HTTPException(status_code=404)
    path, media_type = entry
    return FileResponse(path, media_type=media_type, headers=ASSET_HEADERS)
