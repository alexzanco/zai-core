from __future__ import annotations

import ipaddress
import os
import socket

import pytest

# A public address the fake resolver hands out; tests never connect to it.
PUBLIC_ADDRESS = "93.184.215.14"


@pytest.fixture
def fake_dns(monkeypatch) -> dict[str, list[str]]:
    """Answer name lookups from a table; unknown names do not resolve.

    Every name ending in a public test domain resolves to `PUBLIC_ADDRESS`
    unless the table says otherwise. Tests add hostile answers to the table.
    """
    table: dict[str, list[str]] = {}

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        answers = table.get(host)
        try:
            # A literal is its own answer, as for the real resolver.
            answers = [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        if answers is None and host.endswith((".test", ".de", ".com", ".org")):
            answers = [PUBLIC_ADDRESS]
        if not answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port or 0)
                if ":" not in address
                else (address, port or 0, 0, 0),
            )
            for address in answers
        ]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return table


@pytest.fixture(autouse=True)
def _isolated_zai_core_config(monkeypatch, tmp_path_factory) -> None:
    """Never read the developer's real ~/.config/zai-core (relayed credentials).

    Also drops deprecated ZANCO_* variables from the developer's shell, which
    the readers would otherwise fall back to.
    """
    for name in [n for n in os.environ if n.startswith("ZANCO_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv(
        "ZAI_CORE_CONFIG_DIR", str(tmp_path_factory.mktemp("zai-core-config") / "none")
    )


@pytest.fixture(autouse=True)
def keep_real_judge_folders(monkeypatch) -> None:
    """No test run removes the developer's own old judge folders."""
    monkeypatch.setattr("zai_core.judge.JUDGE_WORKDIR_RETENTION_S", 10**10)
