"""Command-line entry point for Curloid."""

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="curloid", description="Send GET requests and reuse URL templates."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Send a one-off or saved request")
    commands.add_parser("save", help="Save a named URL template")
    commands.add_parser("list", help="List saved request names")
    commands.add_parser("delete", help="Delete a saved request")
    args = parser.parse_args()
    parser.error(f"{args.command} is not implemented yet")


if __name__ == "__main__":
    main()
