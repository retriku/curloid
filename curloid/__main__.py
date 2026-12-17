"""Command-line entry point for Curloid."""

import argparse

from .models import ValidationError
from .templates import resolve


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="curloid", description="Send GET requests and reuse URL templates."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Preview a request URL")
    run.add_argument("url", metavar="URL")
    run.add_argument("--var", action="append", default=[], metavar="NAME=VALUE")
    run.add_argument("--dry-run", action="store_true", help="Print the URL without sending")
    commands.add_parser("save", help="Save a named URL template")
    commands.add_parser("list", help="List saved request names")
    commands.add_parser("delete", help="Delete a saved request")
    args = parser.parse_args()
    if args.command == "run" and args.dry_run:
        values = {}
        for assignment in args.var:
            name, sep, value = assignment.partition("=")
            if not name or not sep:
                run.error("Expected --var NAME=VALUE")
            if name in values:
                run.error(f"Duplicate variable: {name}")
            values[name] = value
        try:
            print(resolve(args.url, values))
        except ValidationError as error:
            run.error(str(error))
        return
    parser.error(f"{args.command} is not implemented yet")


if __name__ == "__main__":
    main()
