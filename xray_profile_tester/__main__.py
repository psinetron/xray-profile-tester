"""Командная строка Xray Profile Tester."""

import argparse
import signal
import sys

from . import bench, install
from .common import Problem


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m xray_profile_tester"
        if sys.platform == "win32"
        else "python3 -m xray_profile_tester",
        description="Проверка VLESS REALITY и установка в 3x-ui. Без аргументов запускается мастер.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, module in [("bench", bench), ("install", install)]:
        cmd = commands.add_parser(
            name,
            help=module.__doc__,
            description=module.__doc__,
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
            allow_abbrev=False,
        )
        module.configure(cmd)
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            from .wizard import run

            return run(parser)
        args = parser.parse_args(argv)
        return args.handler(args, parser)
    except (KeyboardInterrupt, EOFError):
        print("Операция прервана.", file=sys.stderr)
        return 130
    except (Problem, OSError) as exc:
        print("Ошибка —", exc, file=sys.stderr)
        return 2


def entrypoint():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(129))
    sys.exit(main())


if __name__ == "__main__":
    entrypoint()
