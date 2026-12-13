"""Read a closed OpenGothic log whose individual lines may use UTF-8 or CP1251.

Encoding detection is heuristic: a CP1251 line that is also valid UTF-8 is
ambiguous, as is a line containing fragments in both encodings.
"""
import argparse
from collections import deque
import sys


def decode_line(line: bytes) -> str:
    try:
        return line.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return line.decode("cp1251", errors="replace")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="log.txt after the game has exited")
    parser.add_argument("-n", "--lines", type=int, default=100, help="last N lines (default: 100)")
    args = parser.parse_args(argv)
    if args.lines < 0:
        parser.error("--lines must be non-negative")
    try:
        with open(args.path, "rb") as source:
            lines = deque(source, maxlen=args.lines)
        # The relay reads child process output as UTF-8, regardless of Windows ACP.
        if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        for line in lines:
            sys.stdout.write(decode_line(line))
    except OSError as exc:
        print(f"Cannot read log: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
