"""`vexinter` command line entry point.

Dispatches subcommands: doctor, license install, server.
"""

from __future__ import annotations

import sys


def _license_main(args: list[str]) -> int:
    if len(args) < 2 or args[0] != "install":
        print("usage: vexinter license install <doc.json> [--dest PATH]\n"
              "\n"
              "Verifies a signed license document and installs it for\n"
              "offline use (air-gapped deployments). Requires vexinter-pro.",
              file=sys.stderr)
        return 2
    src = args[1]
    dest = None
    if "--dest" in args:
        i = args.index("--dest")
        if i + 1 >= len(args):
            print("vexinter: --dest requires a path", file=sys.stderr)
            return 2
        dest = args[i + 1]
    try:
        from vexinter_pro import licensing
    except ImportError:
        print("vexinter: license commands require vexinter-pro "
              "(pip install vexinter-pro)", file=sys.stderr)
        return 2
    try:
        path, payload = licensing.install_license_document(src, dest)
    except (OSError, ValueError) as e:
        print(f"vexinter: {e}", file=sys.stderr)
        return 1
    print(f"installed license for customer {payload.get('customer_id')} "
          f"({payload.get('plan')}, valid_until "
          f"{payload.get('valid_until') or 'none'})")
    print(f"document: {path}")
    print("set VEXINTER_LICENSE_DOC to that path (or install where the "
          "variable already points) and restart the service; no license "
          "endpoint, customer id or token is needed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print("usage: vexinter <command> [options]\n"
              "\n"
              "commands:\n"
              "  doctor [--offline] [-q]   pre-deploy environment checks\n"
              "  license install <doc>     install an offline license doc\n"
              "  server                      run the FastAPI service (uvicorn)\n"
              "  help                        show this message")
        return 0
    if args[0] == "doctor":
        from vexinter.doctor import main as doctor_main

        return doctor_main(args[1:])
    if args[0] == "license":
        return _license_main(args[1:])
    if args[0] == "server":
        import uvicorn

        uvicorn.run("services.app:app", host="0.0.0.0", port=8000)
        return 0
    print(f"vexinter: unknown command {args[0]!r} (try 'vexinter help')", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
