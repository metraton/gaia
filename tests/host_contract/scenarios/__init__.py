"""Importing this package registers every scenario in ``contract.SCENARIOS``."""

from tests.host_contract.scenarios import (  # noqa: F401
    compact,
    consent,
    dispatch,
    gate_paths,
    install,
    load_and_gate,
    session,
)
