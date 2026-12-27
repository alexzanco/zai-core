import dataclasses
import json
import tempfile
import threading
from pathlib import Path

import pytest

from zai_core.sandbox import client
from zai_core.sandbox.broker import (
    Arg,
    BrokerContext,
    BrokerDenied,
    CapabilityBroker,
    CapabilitySpec,
)
from zai_core.sandbox.broker_results import BrokerResult
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.jail import AgentExecutionPolicy

# Broker URL checks resolve names; answer them without the network.
pytestmark = pytest.mark.usefixtures("fake_dns")


class _Ok(BrokerResult):
    ok: bool


class _Text(BrokerResult):
    text: str


def _slice(text: str) -> dict[str, object]:
    return {"sourceId": "1", "offset": 0, "text": text, "truncated": False}


def _policy(
    tmp_path: Path, names: frozenset[str] | None = None
) -> AgentExecutionPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    return AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=names or frozenset({"source.get-slice"}),
        max_broker_calls=4,
        max_result_bytes=128,
        max_cumulative_result_bytes=256,
        max_wall_time_s=10,
    )


def _broker(
    tmp_path: Path, *, policy: AgentExecutionPolicy | None = None
) -> CapabilityBroker:
    policy = policy or _policy(tmp_path)
    return CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="curate:ext-1",
            external_id="ext-1",
            source_ids=frozenset({"1"}),
            output_path=policy.output_path,
        ),
        policy=policy,
        capabilities={
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "bounded source text"[offset : offset + limit],
                "truncated": False,
            },
            "source.fetch": lambda **_args: {"url": "https://example.test"},
            "gate.run-deterministic": lambda: {"verdict": "green"},
        },
    )


def _request(name: str, **arguments: object) -> dict[str, object]:
    return {
        "name": name,
        "arguments": {"external_id": "ext-1", "run_id": "run-1"} | arguments,
    }


def test_broker_dispatches_injected_capability_after_scoping_and_metering(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []
    policy = _policy(tmp_path, frozenset({"site.inspect"}))
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "discover:run-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        declarations=(
            CapabilitySpec(
                "site.inspect",
                (Arg("url", str, positional=True),),
                command="site-inspect",
                result=_Ok,
            ),
        ),
        capabilities={
            "site.inspect": lambda **args: calls.append(args) or {"ok": True}
        },
    )

    assert broker.dispatch(_request("site.inspect", url="https://example.test")) == {
        "ok": True
    }
    assert calls == [{"url": "https://example.test"}]
    assert broker.dispatch(
        {"name": "site.inspect", "arguments": {"url": "https://example.test"}}
    ) == {"ok": True}
    assert broker.dispatch({"name": "describe", "arguments": {}}) == {
        "capabilities": [
            {
                "name": "site.inspect",
                "command": "site-inspect",
                "arguments": [
                    {
                        "name": "url",
                        "type": "str",
                        "positional": True,
                        "required": False,
                    }
                ],
            }
        ]
    }


def test_broker_allows_only_assigned_bounded_capabilities(tmp_path: Path) -> None:
    result = _broker(tmp_path).dispatch(
        _request("source.get-slice", source_id="1", offset=0, limit=12)
    )

    assert result["text"] == "bounded sour"


@pytest.mark.parametrize(
    "capability_request",
    [
        {"name": "sql.execute", "arguments": {"sql": "SELECT * FROM providers"}},
        {"name": "shell.exec", "arguments": {"command": "cat /etc/passwd"}},
        {"name": "source.get-slice", "arguments": {"path": "/etc/passwd"}},
        _request(
            "source.get-slice", source_id="1", offset=0, limit=1, external_id="other"
        ),
        _request("source.get-slice", source_id="2", offset=0, limit=1),
        _request("source.get-slice", source_id="1", offset=-1, limit=1),
        _request("source.get-slice", source_id="1", offset=0, limit=129),
        _request("source.fetch", url="file:///etc/passwd", kind="page"),
        _request("source.fetch", url="https://example.test", kind=""),
        _request("source.fetch", url="https://example.test", kind="x" * 81),
    ],
)
def test_broker_rejects_foreign_records_and_generic_ambient_authority(
    tmp_path: Path, capability_request: dict[str, object]
) -> None:
    with pytest.raises(BrokerDenied):
        _broker(tmp_path).dispatch(capability_request)


@pytest.mark.parametrize(
    ("url", "kind", "message"),
    [
        ("file:///etc/passwd", "page", "absolute http"),
        ("https://example.test", "", "invalid source kind"),
        ("https://example.test", "x" * 81, "invalid source kind"),
    ],
)
def test_broker_rejects_invalid_url_and_kind_arguments(
    tmp_path: Path, url: str, kind: str, message: str
) -> None:
    policy = _policy(tmp_path, frozenset({"source.fetch"}))
    broker = _broker(tmp_path, policy=policy)

    with pytest.raises(BrokerDenied, match=message):
        broker.dispatch(_request("source.fetch", url=url, kind=kind))


def test_broker_charges_denied_calls_against_the_budget(tmp_path: Path) -> None:
    calls: list[str] = []
    policy = _policy(tmp_path, frozenset({"source.fetch"}))
    policy = AgentExecutionPolicy(
        **{
            **policy.__dict__,
            "max_broker_calls": 3,
            "max_result_bytes": 10,
            "max_cumulative_result_bytes": 30,
        }
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        capabilities={
            "source.fetch": lambda **_args: calls.append("called") or {"url": "x" * 100}
        },
    )
    for _ in range(50):
        with pytest.raises(BrokerDenied):
            broker.dispatch(_request("source.fetch"))
    assert len(calls) <= 3


def test_broker_dynamically_registers_fetched_sources(tmp_path: Path) -> None:
    policy = _policy(tmp_path, frozenset({"source.fetch", "source.get-slice"}))
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        capabilities={
            "source.fetch": lambda url, kind: {
                "id": 99,
                "url": url,
                "kind": kind,
            },
            "source.get-slice": lambda source_id, offset, limit: {
                "sourceId": source_id,
                "offset": offset,
                "text": "fetched text content"[offset : offset + limit],
                "truncated": True,
            },
        },
    )

    with pytest.raises(BrokerDenied, match="does not belong"):
        broker.dispatch(
            _request("source.get-slice", source_id="99", offset=0, limit=10)
        )

    assert (
        broker.dispatch(
            _request("source.fetch", url="https://example.test", kind="official-page")
        )["id"]
        == 99
    )
    assert (
        broker.dispatch(
            _request("source.get-slice", source_id="99", offset=0, limit=10)
        )["text"]
        == "fetched te"
    )


def test_broker_meters_transmitted_json_not_repr(tmp_path: Path) -> None:
    policy = AgentExecutionPolicy(
        **{
            **_policy(tmp_path, frozenset({"source.get-slice"})).__dict__,
            "max_broker_calls": 1,
            "max_result_bytes": 200,
            "max_cumulative_result_bytes": 200,
        }
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset({"1"}), policy.output_path
        ),
        policy=policy,
        capabilities={"source.get-slice": lambda **_args: _slice('"' * 80)},
    )

    with pytest.raises(BrokerDenied, match="single capability result"):
        broker.dispatch(
            _request("source.get-slice", source_id="1", offset=0, limit=200)
        )


def test_broker_exhausts_its_cumulative_byte_budget(tmp_path: Path) -> None:
    policy = AgentExecutionPolicy(
        **{
            **_policy(tmp_path, frozenset({"source.get-slice"})).__dict__,
            "max_broker_calls": 3,
            "max_cumulative_result_bytes": 150,
        }
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset({"1"}), policy.output_path
        ),
        policy=policy,
        capabilities={"source.get-slice": lambda **_args: _slice("x" * 50)},
    )

    broker.dispatch(_request("source.get-slice", source_id="1", offset=0, limit=12))
    with pytest.raises(BrokerDenied, match="cumulative"):
        broker.dispatch(_request("source.get-slice", source_id="1", offset=0, limit=12))


def test_broker_charges_requests_for_ungranted_capabilities(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    denials: list[str] = []

    for _ in range(100):
        with pytest.raises(BrokerDenied) as error:
            broker.dispatch(
                _request("source.fetch", url="https://example.test", kind="page")
            )
        denials.append(str(error.value))

    assert sum(reason != "tool-call budget exhausted" for reason in denials) <= 4


def test_broker_charges_known_but_ungranted_capabilities(tmp_path: Path) -> None:
    policy = AgentExecutionPolicy(
        **{
            **_policy(tmp_path, frozenset({"source.get-slice"})).__dict__,
            "max_broker_calls": 1,
        }
    )
    broker = _broker(tmp_path, policy=policy)
    request = _request("source.fetch", url="https://example.test", kind="page")

    with pytest.raises(BrokerDenied, match="capability not allowed"):
        broker.dispatch(request)
    with pytest.raises(BrokerDenied, match="tool-call budget exhausted"):
        broker.dispatch(request)


def test_broker_rejects_oversized_and_cumulative_results(tmp_path: Path) -> None:
    policy = _policy(tmp_path, frozenset({"site.inspect"}))
    policy = AgentExecutionPolicy(
        **{
            **policy.__dict__,
            "max_broker_calls": 3,
            "max_result_bytes": 32,
            "max_cumulative_result_bytes": 80,
        }
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "stage-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        declarations=(
            CapabilitySpec(
                "site.inspect", (Arg("url", str, positional=True),), result=_Text
            ),
        ),
        capabilities={"site.inspect": lambda url: {"text": "x" * 30}},
    )
    with pytest.raises(BrokerDenied, match="single capability result"):
        broker.dispatch(_request("site.inspect", url="https://example.test"))


def test_broker_refuses_fetches_aimed_at_the_host_itself(tmp_path: Path) -> None:
    """A brokered URL is a request for the trusted host to make a connection.

    The 2026-08-06 rehearsal author enumerated listening ports and then asked the
    broker to fetch `http://127.0.0.1:8000/`. Only an invalid `--kind` stopped it.
    """
    # Denied calls charge budget, so this needs room for every probe below.
    policy = dataclasses.replace(
        _policy(tmp_path, frozenset({"source.fetch"})), max_broker_calls=12
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="curate:ext-1",
            external_id="ext-1",
            source_ids=frozenset(),
            output_path=policy.output_path,
        ),
        policy=policy,
        capabilities={"source.fetch": lambda url, kind: {"url": url}},
    )
    for url in (
        "http://127.0.0.1:8000/",
        "http://localhost:4321/",
        "http://[::1]:9000/",
        "http://192.168.1.5/",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/",
    ):
        with pytest.raises(BrokerDenied, match="public host"):
            broker.dispatch(
                {
                    "name": "source.fetch",
                    "arguments": {
                        "url": url,
                        "kind": "OFFICIAL_PROVIDER_SITE",
                        "external_id": "ext-1",
                        "run_id": "run-1",
                    },
                }
            )


def test_broker_still_allows_a_public_fetch_target(tmp_path: Path) -> None:
    policy = _policy(tmp_path, frozenset({"source.fetch"}))
    broker = CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="curate:ext-1",
            external_id="ext-1",
            source_ids=frozenset(),
            output_path=policy.output_path,
        ),
        policy=policy,
        capabilities={"source.fetch": lambda url, kind: {"url": url}},
    )
    result = broker.dispatch(
        {
            "name": "source.fetch",
            "arguments": {
                "url": "https://www.studio-five.example.de",
                "kind": "OFFICIAL_PROVIDER_SITE",
                "external_id": "ext-1",
                "run_id": "run-1",
            },
        }
    )
    assert result == {"url": "https://www.studio-five.example.de"}


def test_declared_capabilities_are_exactly_the_ones_the_jail_permits() -> None:
    """Two registries named the same capabilities and nothing bound them.

    `prov` granted `assets.candidates` and `socials.candidates`, declared their
    arguments in `CAPABILITY_ARGUMENTS`, documented them for the author — and the
    jail's allowlist had never heard of them, so every curate run died at policy
    validation with SANDBOX_FAIL_CLOSED before the author started.
    """
    from zai_core.sandbox.broker import CAPABILITY_ARGUMENTS, CAPABILITY_COMMANDS
    from zai_core.sandbox.jail import _CAPABILITIES

    assert set(CAPABILITY_ARGUMENTS) == set(_CAPABILITIES)
    assert set(CAPABILITY_COMMANDS) <= set(_CAPABILITIES)


def test_a_flag_argument_is_accepted_as_a_bool_and_refused_as_anything_else(
    tmp_path: Path,
) -> None:
    """`source.fetch --render` is the author's route past a thin static page."""
    calls: list[dict[str, object]] = []
    broker = CapabilityBroker(
        context=BrokerContext(
            run_id="run-1",
            stage_instance_id="curate:ext-1",
            external_id="ext-1",
            source_ids=frozenset(),
            output_path=tmp_path / "output",
        ),
        policy=_policy(tmp_path, frozenset({"source.fetch"})),
        capabilities={
            "source.fetch": lambda **kwargs: (
                calls.append(kwargs) or {"url": kwargs["url"]}
            )
        },
    )
    fetch = dict(url="https://example.test", kind="OFFICIAL_PROVIDER_SITE")

    broker.dispatch(_request("source.fetch", **fetch, render=True))
    assert calls[-1]["render"] is True

    # Omitted entirely: the handler's own default applies.
    broker.dispatch(_request("source.fetch", **fetch))
    assert "render" not in calls[-1]

    with pytest.raises(BrokerDenied):
        broker.dispatch(_request("source.fetch", **fetch, render="yes"))


# Two, three and four bytes per character in UTF-8; six or twelve when escaped.
@pytest.mark.parametrize("character", ["ü", "漢", "🙂"])
def test_result_budget_counts_utf8_bytes(tmp_path: Path, character: str) -> None:
    width = len(character.encode("utf-8"))
    overhead = len(
        json.dumps(_slice(""), separators=(",", ":"), ensure_ascii=False).encode()
    )
    fits = (512 - overhead) // width

    def broker(text: str) -> CapabilityBroker:
        policy = dataclasses.replace(
            _policy(tmp_path), max_result_bytes=512, max_cumulative_result_bytes=1024
        )
        return CapabilityBroker(
            context=BrokerContext(
                "run-1", "s", "ext-1", frozenset({"1"}), policy.output_path
            ),
            policy=policy,
            capabilities={"source.get-slice": lambda **_args: _slice(text)},
        )

    request = _request("source.get-slice", source_id="1", offset=0, limit=512)
    accepted = broker(character * fits)
    # Refused before: every such character was counted as a \uXXXX escape.
    assert len(json.dumps(_slice(character * fits))) > 512
    assert accepted.dispatch(request)["text"] == character * fits
    assert accepted.budget_remaining()["bytes"] == 1024 - overhead - fits * width
    with pytest.raises(BrokerDenied, match="single capability result"):
        broker(character * (fits + 1)).dispatch(request)


@pytest.mark.parametrize("text", ["漢字ü🙂" * 8, "broken \ud800 surrogate"])
def test_broker_socket_sends_utf8_and_the_client_prints_it(
    tmp_path: Path, monkeypatch, capfdbinary, text: str
) -> None:
    policy = dataclasses.replace(
        _policy(tmp_path), max_result_bytes=512, max_cumulative_result_bytes=1024
    )
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "s", "ext-1", frozenset({"1"}), policy.output_path
        ),
        policy=policy,
        capabilities={"source.get-slice": lambda **_args: _slice(text)},
    )
    stop = threading.Event()
    with tempfile.TemporaryDirectory() as folder:
        with BrokerServer(broker, Path(folder) / "s.sock") as server:
            thread = threading.Thread(target=server.serve_until, args=(stop,))
            thread.start()
            try:
                monkeypatch.setenv("ZAI_CORE_BROKER_SOCKET", str(server.socket_path))
                code = client.main(
                    ["get-source-slice", "1", "--offset", "0", "--limit", "99"]
                )
            finally:
                stop.set()
                thread.join()
    out = capfdbinary.readouterr().out
    assert code == 0
    assert json.loads(out)["result"]["text"] == text
    if "surrogate" not in text:
        assert text.encode("utf-8") in out
        assert b"\\u" not in out
