"""Deliver checked-in application components through MCP for native tests."""

from benchmarks.support import call
from tools.build_application import prepare_component, verified_executable


def publish_component(binary, graph, component, *, max_fold_buffer_bytes=None):
    request = prepare_component(component, graph.parent)
    if max_fold_buffer_bytes is not None:
        request["max_fold_buffer_bytes"] = max_fold_buffer_bytes
    reply, evidence = call(binary, graph, "deliver", request)
    if reply["isError"]:
        raise ValueError(evidence)
    verified_executable(graph.parent / request["output"], evidence)
    return evidence
