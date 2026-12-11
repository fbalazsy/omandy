#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Minimal Varlink client for the `andy` framework service (`org.andy.*` interfaces).

Used by the `omamobile` adapter scripts that need structured replies in Python.
Shell scripts that only issue a call use `andy call <Interface>.<Method> '<json>'`.

Wire format (https://varlink.org/Method-Call): one JSON object per message,
terminated by a NUL byte, over an AF_UNIX stream socket. The framework socket
is `/run/andy/org.andy.Framework` inside the session.
"""
import json
import socket

FRAMEWORK_SOCKET = "/run/andy/org.andy.Framework"


class VarlinkError(Exception):
    """A Varlink error reply (fully qualified error name plus parameters)."""

    def __init__(self, error, parameters=None):
        self.error = error
        self.parameters = parameters or {}
        super().__init__(f"{error} {json.dumps(self.parameters)}")


class Connection:
    """One connection; several sequential calls may share it."""

    def __init__(self, address=FRAMEWORK_SOCKET, timeout=3.0):
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        self._sock.connect(address)
        self._buf = b""

    def call(self, method, parameters=None):
        msg = {"method": method, "parameters": parameters or {}}
        self._sock.sendall(json.dumps(msg, separators=(",", ":")).encode() + b"\0")
        while b"\0" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("connection closed")
            self._buf += chunk
        raw, self._buf = self._buf.split(b"\0", 1)
        reply = json.loads(raw.decode())
        if reply.get("error"):
            raise VarlinkError(reply["error"], reply.get("parameters"))
        return reply.get("parameters") or {}

    def close(self):
        self._sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def call(method, parameters=None, address=FRAMEWORK_SOCKET, timeout=3.0):
    """Issue a single call and return the reply parameters."""
    with Connection(address, timeout) as conn:
        return conn.call(method, parameters)
