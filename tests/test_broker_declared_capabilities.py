"""Consumer declarations extend the broker while the jail still fails closed."""

import json
import socket
import struct
import subprocess
import threading
from pathlib import Path

import pytest

from zai_core.sandbox import Arg, BrokerResult, BrokerServer, CapabilitySpec, client
from zai_core.sandbox.broker import BrokerContext, BrokerDenied, CapabilityBroker
from zai_core.sandbox.jail import AgentExecutionPolicy, PolicyError
from zai_core.sandbox.supervisor import SupervisorPolicy, run_supervised

# Broker URL checks resolve names; answer them without the network.
pytestmark = pytest.mark.usefixtures("fake_dns")


class SearchResult(BrokerResult):
    results: list[str]


SOURCE_SEARCH = CapabilitySpec(
    "source.search",
    (Arg("query", str, positional=True), Arg("limit", int, required=True)),
    command="source-search",
    result=SearchResult,
)


def _policy(tmp_path: Path) -> AgentExecutionPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text(
        json.dumps({"packet": "test.v1", "runId": "run-1", "externalId": "ext-1"})
    )
    return AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=tmp_path / "output",
        network_class="none",
        capability_names=frozenset({"source.search"}),
        max_broker_calls=3,
        max_result_bytes=256,
        max_cumulative_result_bytes=512,
        max_wall_time_s=10,
    )


def _broker(tmp_path: Path, **kwargs: object) -> CapabilityBroker:
    policy = _policy(tmp_path)
    return CapabilityBroker(
        context=BrokerContext(
            "run-1", "search:slot-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        capabilities={
            "source.search": lambda query, limit: {"results": [query] * limit}
        },
        **kwargs,
    )


def test_declaration_is_described_and_dispatch_validates_types(tmp_path: Path) -> None:
    broker = _broker(tmp_path, declarations=(SOURCE_SEARCH,))
    description = broker.dispatch({"name": "describe", "arguments": {}})
    assert description == {
        "capabilities": [
            {
                "name": "source.search",
                "command": "source-search",
                "arguments": [
                    {
                        "name": "query",
                        "type": "str",
                        "positional": True,
                        "required": False,
                    },
                    {
                        "name": "limit",
                        "type": "int",
                        "positional": False,
                        "required": True,
                    },
                ],
            }
        ]
    }
    with pytest.raises(BrokerDenied, match="unsupported capability argument"):
        broker.dispatch(
            {"name": "source.search", "arguments": {"query": "music", "limit": "5"}}
        )
    assert broker.dispatch(
        {"name": "source.search", "arguments": {"query": "music", "limit": 2}}
    ) == {"results": ["music", "music"]}


def test_policy_refuses_undeclared_capability(tmp_path: Path) -> None:
    with pytest.raises(
        PolicyError, match="unsupported capability names: source.search"
    ):
        _policy(tmp_path).validate()


@pytest.mark.parametrize(
    "name",
    [
        "assets.candidates",
        "socials.candidates",
        "page.facts",
        "site.inspect",
        "site.discover",
    ],
)
def test_provider_capability_is_no_longer_a_builtin(tmp_path: Path, name: str) -> None:
    """Issue 067: provider names fail closed unless the consumer declares them."""
    policy = AgentExecutionPolicy(
        **{**_policy(tmp_path).__dict__, "capability_names": frozenset({name})}
    )
    with pytest.raises(PolicyError, match=f"unsupported capability names: {name}"):
        policy.validate()
    AgentExecutionPolicy(
        **{**policy.__dict__, "declared_capability_names": frozenset({name})}
    ).validate()


def test_declaration_cannot_shadow_a_builtin(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="shadows a built-in"):
        _broker(
            tmp_path,
            declarations=(CapabilitySpec("source.fetch", result=SearchResult),),
        )


def test_duplicate_declarations_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate capability declaration"):
        _broker(tmp_path, declarations=(SOURCE_SEARCH, SOURCE_SEARCH))


def test_undeclared_handler_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="undeclared capability handler"):
        _broker(tmp_path)


@pytest.mark.parametrize("name", ["site.inspect", "site.discover"])
def test_declared_url_capability_refuses_non_public_host(
    tmp_path: Path, name: str
) -> None:
    policy = _policy(tmp_path)
    policy = AgentExecutionPolicy(
        **{**policy.__dict__, "capability_names": frozenset({name})}
    )
    arguments = (Arg("url", str, positional=True),)
    request_arguments: dict[str, object] = {"url": "http://127.0.0.1:8000"}
    if name == "site.discover":
        arguments += (Arg("limit", int, required=True),)
        request_arguments["limit"] = 5
    broker = CapabilityBroker(
        context=BrokerContext(
            "run-1", "discover:run-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        capabilities={name: lambda **kwargs: dict(kwargs)},
        declarations=(CapabilitySpec(name, arguments, result=SearchResult),),
    )
    with pytest.raises(BrokerDenied, match="public host"):
        broker.dispatch({"name": name, "arguments": request_arguments})


def test_supervisor_passes_effective_policy_to_jail(tmp_path: Path) -> None:
    execution = _policy(tmp_path)
    policy = SupervisorPolicy(
        run_id="run-1",
        stage="search",
        item_key="slot-1",
        external_id="ext-1",
        packet_type="test.v1",
        fail_closed=True,
        execution_policy=execution,
    )

    class CapturingRunner:
        received_policy: AgentExecutionPolicy | None = None

        def run(
            self, *_args: object, policy: AgentExecutionPolicy, **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            self.received_policy = policy
            policy.validate()
            return subprocess.CompletedProcess("agent", 0, "", "")

    runner = CapturingRunner()

    def broker_factory(
        _policy: SupervisorPolicy, effective_policy: AgentExecutionPolicy
    ) -> CapabilityBroker:
        return CapabilityBroker(
            context=BrokerContext(
                "run-1",
                "search:slot-1",
                "ext-1",
                frozenset(),
                effective_policy.output_path,
            ),
            policy=effective_policy,
            capabilities={"source.search": lambda query, limit: {"results": []}},
            declarations=(SOURCE_SEARCH,),
        )

    result = run_supervised(
        policy,
        ["/bin/true"],
        broker_factory=broker_factory,
        runner=runner,  # type: ignore[arg-type]
    )
    assert result.status == "ok"
    assert runner.received_policy is not None
    assert "source.search" in runner.received_policy.declared_capability_names


def test_client_parser_renders_declared_command(tmp_path: Path) -> None:
    broker = _broker(tmp_path, declarations=(SOURCE_SEARCH,))
    capabilities = broker.dispatch({"name": "describe", "arguments": {}})[
        "capabilities"
    ]
    assert isinstance(capabilities, list)
    parser = client._parser("stage", capabilities)
    parsed = parser.parse_args(["source-search", "music", "--limit", "5"])
    assert parsed.command == "source-search"
    assert parsed.query == "music"
    assert parsed.limit == 5
    help_text = parser.format_help()
    assert "source-search" in help_text
    with pytest.raises(SystemExit):
        parser.parse_args(["source-search", "music"])


def test_spec_and_policy_reject_invalid_names(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid capability name"):
        CapabilitySpec("source_search", result=SearchResult)
    with pytest.raises(ValueError, match="invalid capability command"):
        CapabilitySpec("source.search", command="SourceSearch", result=SearchResult)
    policy = _policy(tmp_path)
    policy = AgentExecutionPolicy(
        **{**policy.__dict__, "declared_capability_names": frozenset({"source.fetch"})}
    )
    with pytest.raises(PolicyError, match="declared capability shadows a built-in"):
        policy.validate()


def _search_broker(tmp_path: Path, handler, entries: list) -> CapabilityBroker:
    policy = _policy(tmp_path)
    return CapabilityBroker(
        context=BrokerContext(
            "run-1", "search:slot-1", "ext-1", frozenset(), policy.output_path
        ),
        policy=policy,
        declarations=(SOURCE_SEARCH,),
        capabilities={"source.search": handler},
        call_log=entries.append,
    )


SEARCH = {"name": "source.search", "arguments": {"query": "music", "limit": 1}}


def _buggy_search(query: str, limit: int):
    raise TypeError("host-only-detail /srv/secret")


def test_a_type_error_inside_a_handler_is_not_the_authors_argument(
    tmp_path: Path,
) -> None:
    entries: list = []
    broker = _search_broker(tmp_path, _buggy_search, entries)
    with pytest.raises(TypeError, match="host-only-detail"):
        broker.dispatch(SEARCH)
    # The host's call log keeps the cause.
    assert entries[0]["error"] == "TypeError: host-only-detail /srv/secret"


def test_the_author_sees_no_detail_of_a_host_error(tmp_path: Path) -> None:
    broker = _search_broker(tmp_path, _buggy_search, [])
    socket_path = tmp_path / "broker.sock"
    with BrokerServer(broker, socket_path) as server:
        thread = threading.Thread(target=server.serve_once)
        thread.start()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.connect(str(socket_path))
            body = json.dumps(SEARCH).encode()
            peer.sendall(struct.pack("!I", len(body)) + body)
            with peer.makefile("rb") as reply:
                size = struct.unpack("!I", reply.read(4))[0]
                response = json.loads(reply.read(size))
        thread.join(5)
    assert response["ok"] is False
    assert response["error"] == "internal broker error"
    assert "host-only-detail" not in json.dumps(response)


def test_an_argument_the_handler_does_not_take_is_still_the_authors(
    tmp_path: Path,
) -> None:
    broker = _search_broker(tmp_path, lambda query: {"results": [query]}, [])
    with pytest.raises(BrokerDenied, match="unsupported capability argument"):
        broker.dispatch(SEARCH)
