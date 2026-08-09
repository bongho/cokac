"""Frontend router — dispatches to the configured frontend adapter.

Selects the frontend via the `COKAC_FRONTEND` environment variable
(default: `telegram` for backward compatibility with the existing launchd
plist and .env). Discord support will be added under `frontends.discord`
in phase 2.
"""
from __future__ import annotations

import os
import sys


def main() -> None:
    frontend = os.environ.get("COKAC_FRONTEND", "telegram").strip().lower()

    if frontend == "telegram":
        from frontends.telegram.entry import main as run
    elif frontend == "discord":
        try:
            from frontends.discord.entry import main as run  # type: ignore[import-not-found]
        except ImportError as exc:
            print(
                f"COKAC_FRONTEND=discord requested but frontends.discord is not "
                f"installed yet ({exc}).",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        print(
            f"Unknown COKAC_FRONTEND={frontend!r}. "
            f"Supported: telegram, discord.",
            file=sys.stderr,
        )
        sys.exit(2)

    run()


if __name__ == "__main__":
    main()
