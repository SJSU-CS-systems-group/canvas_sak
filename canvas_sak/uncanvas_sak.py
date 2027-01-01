"""uncanvas-sak: the commands of canvas-sak for courses on GitHub and Google. it is not finished"""

import sys

import canvas_sak.core
from canvas_sak.commands import *
from canvas_sak.host import use_host
from canvas_sak.uncanvas.setup import check_setup


class Uncanvas:
    """Has a method for every one of host.host_calls"""
    check_setup = staticmethod(check_setup)

    def __getattr__(self, name):
        def not_yet(*args, **kwargs):
            canvas_sak.core.error("uncanvas-sak can't do this yet. only help-me-setup works")
            sys.exit(2)
        return not_yet


def main():
    use_host(Uncanvas())
    canvas_sak.core.canvas_sak(prog_name="uncanvas-sak")


if __name__ == "__main__":
    main()
