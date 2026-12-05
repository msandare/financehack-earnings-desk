"""CLI: python -m desk.providers.events {build,check,moves}."""
import sys


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "check"
    if cmd == "build":
        from .calendar import write_calendar

        ev = write_calendar()
        print("events.parquet rows", len(ev), ev.groupby("partition").size().to_dict())
        return 0
    if cmd == "moves":
        from .moves import write_moves

        return write_moves()
    if cmd == "check":
        from .check import main as check_main

        return check_main()
    print("usage: python -m desk.providers.events {build,check,moves}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
