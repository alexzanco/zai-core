"""Constrained execution primitives for untrusted author sessions."""

from zai_core.sandbox.broker import (
    CAPABILITY_ARGUMENTS,
    CAPABILITY_COMMANDS,
    Arg,
    BrokerContext,
    BrokerDenied,
    CapabilityBroker,
    CapabilitySpec,
)
from zai_core.sandbox.broker_results import (
    BrokerResult,
    FailingCheck,
    GateFeedback,
    GateReason,
    GateReportFeedback,
    LineageEntry,
    SourceFetchResult,
    SourceSlice,
    gate_feedback,
    report_feedback,
)
from zai_core.sandbox.broker_server import BrokerServer
from zai_core.sandbox.client import BROKER_CLIENT_TIMEOUT_S
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner, PolicyError
from zai_core.sandbox.relay import CredentialSpec
from zai_core.sandbox.supervisor import (
    SupervisorError,
    SupervisorPolicy,
    SupervisorResult,
    run_supervised,
    supervisor_exit_code,
    supervisor_main,
)

__all__ = [
    "BROKER_CLIENT_TIMEOUT_S",
    "CAPABILITY_ARGUMENTS",
    "CAPABILITY_COMMANDS",
    "AgentExecutionPolicy",
    "Arg",
    "BrokerContext",
    "BrokerDenied",
    "BrokerResult",
    "BrokerServer",
    "CapabilityBroker",
    "CapabilitySpec",
    "CredentialSpec",
    "FailingCheck",
    "GateFeedback",
    "GateReason",
    "GateReportFeedback",
    "JailRunner",
    "LineageEntry",
    "PolicyError",
    "SourceFetchResult",
    "SourceSlice",
    "SupervisorError",
    "SupervisorPolicy",
    "SupervisorResult",
    "gate_feedback",
    "report_feedback",
    "run_supervised",
    "supervisor_exit_code",
    "supervisor_main",
]
