import sys


def main():
    if sys.argv[1:2] == ['replay']:
        from .replay import cli
        return cli(sys.argv[2:])
    from .cli import cli
    return cli(sys.argv[1:])


if __name__ == '__main__':
    raise SystemExit(main())
