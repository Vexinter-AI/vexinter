"""`vexinter` command line entry point.

Dispatches subcommands; today only `doctor` exists.
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print("usage: vexinter <command> [options]\n"
              "\n"
              "commands:\n"
              "  doctor [--offline] [-q]   pre-deploy environment checks\n"
              "  server                      run the FastAPI service (uvicorn)\n"
              "  help                        show this message")
        return 0
    if args[0] == "doctor":
        from vexinter.doctor import main as doctor_main

        return doctor_main(args[1:])
    if args[0] == "server":
        import uvicorn

        uvicorn.run("services.app:app", host="0.0.0.0", port=8000)
        return 0
    print(f"vexinter: unknown command {args[0]!r} (try 'vexinter help')", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
