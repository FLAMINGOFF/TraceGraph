"""Packaged Python entry point. The desktop invokes it using the ipc command."""
from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from tracegraph.__main__ import main
    raise SystemExit(main())
