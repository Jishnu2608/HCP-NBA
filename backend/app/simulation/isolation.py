"""The isolation boundary of a forward simulation (F10).

While a simulated day runs (`sandboxed`), in the projecting thread only:

- **Clock:** the date and every stored instant are the simulated ones (app/core/simtime.py).
  The value lives in a ContextVar, so web requests and other jobs keep the real date, and it
  is reset on every exit path (success, exception, cancellation).
- **Application database:** any statement on a guarded application engine raises
  `SandboxBreach`. The sandbox has its own engine; the application database is read only
  to take the snapshot and written only to record progress and results, both outside this
  block.
- **Mail:** `get_mailer` returns a counting null mailer (app/mail/transport.py).
- **Network:** a socket connection to any non-loopback address raises `SandboxBreach`.
  The sandbox is an in-memory SQLite database, so a projection needs no network at all.
  AI generation is not part of the cycle (drafting is template-only), so no model is called.
"""

import ipaddress
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.core import simtime


class SandboxBreach(RuntimeError):
    """Something inside a projection tried to leave the sandbox. The run fails."""


def active() -> bool:
    return simtime.current() is not None


# --- Application database guard -------------------------------------------------------------

_guarded: set[int] = set()


def _refuse(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
    if active():
        raise SandboxBreach("A projection tried to use the application database.")


def guard_engine(engine: Engine) -> None:
    """Refuse every statement on this engine while a projection runs in the same thread.
    Idempotent; other threads are unaffected."""
    if id(engine) in _guarded:
        return
    event.listen(engine, "before_cursor_execute", _refuse)
    _guarded.add(id(engine))


# --- Network guard --------------------------------------------------------------------------

_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex


def _loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) else None
    if host is None:
        return True  # a local (Unix) socket path is not network access
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False  # a name is never trusted: it could resolve anywhere


def _check(sock, address) -> None:
    if active() and sock.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address):
        raise SandboxBreach("A projection tried to open a network connection.")


def _connect(self, address):
    _check(self, address)
    return _original_connect(self, address)


def _connect_ex(self, address):
    _check(self, address)
    return _original_connect_ex(self, address)


def install_network_guard() -> None:
    """Once per process. Outside a projection the wrapper only passes the call through."""
    if socket.socket.connect is not _connect:
        socket.socket.connect = _connect
        socket.socket.connect_ex = _connect_ex


@contextmanager
def sandboxed(day: date, seed: int, behaviour: dict | None = None) -> Iterator[simtime.SimClock]:
    """One simulated day's isolation. Every guard is released on exit, however it exits."""
    install_network_guard()
    with simtime.simulate(day, seed, behaviour) as clock:
        yield clock
