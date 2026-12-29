"""`vexinter` command line entry point.

Dispatches subcommands: doctor, license install, server.
"""

from __future__ import annotations

import sys


def _pro_licensing():
    try:
        from vexinter_pro import licensing
    except ImportError:
        print("vexinter: license commands require vexinter-pro "
              "(pip install vexinter-pro)", file=sys.stderr)
        return None
    return licensing


def _license_install(args: list[str]) -> int:
    if len(args) < 2:
        print("usage: vexinter license install <doc.json> [--dest PATH]\n"
              "\n"
              "Verifies a signed license document and installs it for\n"
              "offline use (air-gapped deployments). Requires vexinter-pro.",
              file=sys.stderr)
        return 2
    src = args[0]
    dest = None
    if "--dest" in args:
        i = args.index("--dest")
        if i + 1 >= len(args):
            print("vexinter: --dest requires a path", file=sys.stderr)
            return 2
        dest = args[i + 1]
    licensing = _pro_licensing()
    if licensing is None:
        return 2
    try:
        import os
        keyring = os.environ.get("VEXINTER_LICENSE_KEYRING")
        extra = (licensing.load_trust_keyring(keyring)
                 if keyring else None)
        path, payload = licensing.install_license_document(
            src, dest, extra_root_keys_b64=extra)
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


def _license_issue(args: list[str]) -> int:
    """Self-issues a v3 BYOK license document.

    request.json carries only public material::

        {"payload": {...}, "root_block": {...vendor-signed...},
         "signer_not_after": null}

    The private keys come from the environment (never the request
    file): VEXINTER_LICENSE_DOC_KEY and VEXINTER_LICENSE_ROOT_KEY,
    base64 Ed25519 seeds."""
    import json
    import os

    if len(args) < 2:
        print("usage: vexinter license issue <request.json> [--out PATH]\n"
              "\n"
              "Self-issues a v3 BYOK license document. Keys come from\n"
              "VEXINTER_LICENSE_DOC_KEY and VEXINTER_LICENSE_ROOT_KEY.\n"
              "Requires vexinter-pro.", file=sys.stderr)
        return 2
    src = args[0]
    out = "license.json"
    if "--out" in args:
        i = args.index("--out")
        if i + 1 >= len(args):
            print("vexinter: --out requires a path", file=sys.stderr)
            return 2
        out = args[i + 1]
    licensing = _pro_licensing()
    if licensing is None:
        return 2
    doc_key = os.environ.get("VEXINTER_LICENSE_DOC_KEY")
    root_key = os.environ.get("VEXINTER_LICENSE_ROOT_KEY")
    if not (doc_key and root_key):
        print("vexinter: set VEXINTER_LICENSE_DOC_KEY and "
              "VEXINTER_LICENSE_ROOT_KEY (base64 Ed25519 seeds)",
              file=sys.stderr)
        return 2
    try:
        with open(src) as fh:
            req = json.load(fh)
        doc = licensing.issue_license_document(
            payload=req["payload"], root_block=req["root_block"],
            doc_private_key_b64=doc_key,
            customer_root_private_key_b64=root_key,
            signer_not_after=req.get("signer_not_after"))
    except (OSError, ValueError, KeyError) as e:
        print(f"vexinter: {e}", file=sys.stderr)
        return 1
    with open(out, "w") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    print(f"issued v3 license document: {out}")
    print("verify it with 'vexinter license install' before deploying, "
          "then set VEXINTER_LICENSE_DOC to the installed path.")
    return 0


def _license_main(args: list[str]) -> int:
    if not args or args[0] not in ("install", "issue"):
        print("usage: vexinter license <install|issue> ...\n"
              "\n"
              "  install <doc.json> [--dest PATH]   install an offline\n"
              "                                      license document\n"
              "  issue <request.json> [--out PATH]  self-issue a v3 BYOK\n"
              "                                      document (vexinter-pro)",
              file=sys.stderr)
        return 2
    if args[0] == "install":
        return _license_install(args[1:])
    return _license_issue(args[1:])


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print("usage: vexinter <command> [options]\n"
              "\n"
              "commands:\n"
              "  doctor [--offline] [-q]   pre-deploy environment checks\n"
              "  conditions lint             mutation-test conditions\n"
              "                              against a recorded corpus\n"
              "  license install <doc>     install an offline license doc\n"
              "  license issue <req>       self-issue a v3 BYOK document\n"
              "  server                      run the FastAPI service (uvicorn)\n"
              "  help                        show this message")
        return 0
    if args[0] == "doctor":
        from vexinter.doctor import main as doctor_main

        return doctor_main(args[1:])
    if args[0] == "conditions":
        if len(args) > 1 and args[1] == "lint":
            from vexinter.conditionlint import main as lint_main

            return lint_main(args[2:])
        print("usage: vexinter conditions lint --corpus PATH "
              "--templates PATH [options]", file=sys.stderr)
        return 2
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
