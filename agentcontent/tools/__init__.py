"""Built-in tools. build_registry() returns a registry with every tool registered."""

from pathlib import Path

from agentcontent.harness import ToolRegistry


def build_registry(archive_db=None):
    """archive_db: path of the local archive index; search_archive is offered only when it exists."""
    from agentcontent.tools import archive, notes, produce, publish, research, verify
    registry = ToolRegistry()
    research.register(registry)
    notes.register(registry)
    verify.register(registry)
    produce.register(registry)
    publish.register(registry)
    if archive_db is not None and Path(archive_db).exists():
        archive.register(registry)
    return registry
