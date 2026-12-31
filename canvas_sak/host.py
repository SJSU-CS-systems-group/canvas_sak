"""What hosts the courses: canvas, unless use_host() says otherwise.

The commands work on the objects of canvasapi that get_canvas_object() returns. Another host
returns its own objects with the same methods and attributes. The few things that canvasapi's
objects cannot do are functions decorated with @host_call: the function does it on canvas, and
another host has a method with the same name.
"""

import functools

_host = None
host_calls = set()


def host_call(function):
    name = function.__name__
    host_calls.add(name)

    @functools.wraps(function)
    def call(*args, **kwargs):
        return (function if _host is None else getattr(_host, name))(*args, **kwargs)

    return call


def use_host(host):
    """host has a method for every one of host_calls. None is canvas"""
    global _host
    _host = host
