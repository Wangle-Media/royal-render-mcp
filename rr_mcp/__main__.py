"""Entry point: `python -m rr_mcp` (stdio) or `python -m rr_mcp --selftest`."""

import sys


def main():
    if "--selftest" in sys.argv:
        from .server import selftest

        selftest()
        return
    from .server import mcp

    mcp.run()


if __name__ == "__main__":
    main()
