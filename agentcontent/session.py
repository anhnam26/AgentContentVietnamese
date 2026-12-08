"""Wire config, model, tools, workspace and transcript into ready-to-run Agents."""

from dataclasses import dataclass

from agentcontent.config import load_agent_config, load_profile
from agentcontent.harness import Agent, PermissionPolicy, ToolContext, Transcript, Workspace
from agentcontent.harness.permissions import console_approver
from agentcontent.harness.transcript import format_event
from agentcontent.harness.workspace import new_run_id
from agentcontent.llm import create_model


def console_printer(record):
    if record["event"] in {"model_turn", "tool_result", "error", "phase_start", "phase_end", "info"}:
        print(format_event(record), flush=True)


@dataclass
class Session:
    config: object
    profile: object
    model: object
    registry: object
    workspace: Workspace
    transcript: Transcript
    permissions: PermissionPolicy
    on_event: object = None
    services: dict = None  # shared clients (web, archive); each context gets its own copy of the dict

    def log(self, event, **fields):
        record = self.transcript.log(event, **fields)
        if self.on_event:
            self.on_event(record)
        return record

    def context(self, workspace=None):
        return ToolContext(workspace=workspace or self.workspace, profile=self.profile, config=self.config,
                           model=self.model, services=dict(self.services or {}))

    def agent(self, context=None):
        """A fresh agent; pass a context to scope tools to a sub-workspace (one topic)."""
        return Agent(self.model, self.registry, harness_config=self.config.harness,
                     num_ctx=self.config.model.num_ctx, context=context or self.context(),
                     transcript=self.transcript, permissions=self.permissions, on_event=self.on_event)


def open_session(run_id=None, *, interactive=True, verbose=True, model=None, registry=None,
                 config=None, profile=None, prefix="", services=None, approver=None, ensure_model=True):
    """approver(tool, arguments) -> bool overrides the console prompt (the web UI asks in the browser).
    ensure_model=False skips checking/pulling the model, for phases that never call it (produce, publish)."""
    config = config or load_agent_config()
    profile = profile or load_profile()
    if model is None:
        model = create_model(config.model)
        if ensure_model:
            model.ensure_ready()
    if registry is None:
        from agentcontent.tools import build_registry
        registry = build_registry(config.paths.resolve("archive_db"))
    workspace = Workspace(config.paths.resolve("runs"), run_id or (prefix + new_run_id()))
    transcript = Transcript(workspace.path("transcript.jsonl"))
    if approver is None and interactive:
        approver = console_approver
    permissions = PermissionPolicy(allow_external=profile.publish.mode == "auto", approver=approver)
    if services is None:
        from agentcontent.web import Web
        services = {"web": Web()}
    return Session(config, profile, model, registry, workspace, transcript, permissions,
                   console_printer if verbose else None, services)
