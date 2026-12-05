"""Start one independently configured API process with the established budgets."""

import argparse

import uvicorn

from url_shortener.config import ManagementSettings
from url_shortener.redirector.settings import RedirectSettings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("management", "redirect"))
    args = parser.parse_args(argv)
    try:
        settings = ManagementSettings() if args.service == "management" else RedirectSettings()
    except Exception as error:
        print(f"FAIL configuration: {type(error).__name__} (values withheld)")
        return 1
    factory = (
        "url_shortener.api.app:create_management_app"
        if args.service == "management"
        else "url_shortener.redirector.app:create_redirect_app"
    )
    uvicorn.run(
        factory,
        factory=True,
        workers=1,
        host="0.0.0.0",
        port=8101 if args.service == "management" else 8201,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=settings.uvicorn_concurrency,
        timeout_graceful_shutdown=settings.uvicorn_graceful_seconds,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
