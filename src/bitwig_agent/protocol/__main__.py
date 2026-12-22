import argparse
from pathlib import Path

from bitwig_agent.protocol.bundle import write_bundle
from bitwig_agent.protocol.stubs import DEFAULT_OUT, write_stubs


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m bitwig_agent.protocol")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="write the protocol bundle consumed by the extension build")
    export.add_argument("--out", type=Path, required=True)
    stubs = commands.add_parser("stubs", help="write typed Python namespace stubs for exposed methods")
    stubs.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    if args.command == "export":
        write_bundle(args.out)
    else:
        write_stubs(args.out)


if __name__ == "__main__":
    main()
