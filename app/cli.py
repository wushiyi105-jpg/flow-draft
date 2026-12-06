import argparse
import json

from . import domain
from .adapters.sqlite_store import Store


def main(argv=None):
    parser = argparse.ArgumentParser(description=domain.TITLE)
    parser.add_argument("--db", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run the built-in end-to-end demo")
    sub.add_parser("list", help="list saved flows")
    serve = sub.add_parser("serve", help="start the local workbench")
    serve.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(domain.demo(), ensure_ascii=False, indent=2))
        return
    if args.command == "list":
        store = Store(args.db)
        rows = [
            {
                "id": flow["id"],
                "title": flow["result"]["title"],
                "version": flow["result"]["version"],
                "status": flow["result"]["status"],
                "risk": flow["result"]["risk"],
            }
            for flow in store.list_flows()
        ]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    from .server import main as serve_main
    serve_main(["--port", str(args.port)] + (["--db", args.db] if args.db else []))
