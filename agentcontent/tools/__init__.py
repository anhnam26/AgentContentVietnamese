"""Built-in tools. build_registry() returns a registry with every tool registered."""

from agentcontent.harness import ToolRegistry


def build_registry():
    from agentcontent.tools import notes, produce, publish, research, verify
    registry = ToolRegistry()
    research.register(registry)
    notes.register(registry)
    verify.register(registry)
    produce.register(registry)
    publish.register(registry)
    return registry
