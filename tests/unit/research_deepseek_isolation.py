"""Offline guard for DeepSeek tests and their independently started interpreters."""
import os
import socket


def block_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError('network blocked')
    for name in ('connect', 'connect_ex', 'sendto', 'sendmsg'):
        if hasattr(socket.socket, name):
            monkeypatch.setattr(socket.socket, name, blocked)
    for name in ('create_connection', 'getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
        monkeypatch.setattr(socket, name, blocked)


def clean_environment():
    return {'PATH': os.defpath, 'PYTHONPATH': os.getcwd(), 'PYTHONNOUSERSITE': '1'}


# Executed before importing application modules in every child interpreter.
CHILD_NETWORK_GUARD = '''\nimport socket\ndef blocked(*args, **kwargs): raise AssertionError("network blocked")\nfor name in ("connect", "connect_ex", "sendto", "sendmsg"):\n    if hasattr(socket.socket, name): setattr(socket.socket, name, blocked)\nfor name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):\n    setattr(socket, name, blocked)\n'''
