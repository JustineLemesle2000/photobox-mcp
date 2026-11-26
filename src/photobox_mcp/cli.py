"""CLI : `photobox-mcp login | whoami | projects | dump <id> | serve`."""

from __future__ import annotations

import json
import sys


def main() -> None:
    args = sys.argv[1:]
    cmd = args[0] if args else "serve"

    if cmd == "login":
        from .auth import DEFAULT_EDITOR_URL, login_interactive

        print("Une fenêtre Chrome va s'ouvrir : connecte-toi à ton compte Photobox.")
        t = login_interactive(args[1] if len(args) > 1 else DEFAULT_EDITOR_URL)
        print(f"Connecté. account_id={t['account_id']}")
    elif cmd == "whoami":
        from .auth import get_access_token

        print(get_access_token()[1])
    elif cmd == "projects":
        from .client import PhotoboxClient

        print(json.dumps(PhotoboxClient().list_projects(), indent=2, ensure_ascii=False))
    elif cmd == "dump":
        from .client import PhotoboxClient

        c = PhotoboxClient()
        print(json.dumps(c.get_project(args[1]), indent=2, ensure_ascii=False), file=sys.stderr)
        print(c.get_project_albx(args[1]))
    elif cmd == "serve":
        from .server import mcp

        mcp.run()
    else:
        print(__doc__)
        sys.exit(1)
