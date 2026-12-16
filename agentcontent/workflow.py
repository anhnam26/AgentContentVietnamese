"""Phase workflow: inside a phase the agent picks its own tools; code decides when a phase is done.

discover → research → write → verify → produce → publish

Each phase writes its output file. Re-running skips phases whose output exists (resume), and
`start` forces re-running from that phase on. Topic phases run per topic in topic-<n>/ folders.
"""

import time

from agentcontent import playbooks
from agentcontent.harness import Workspace
from agentcontent.text import tokens

PHASES = ["discover", "research", "write", "verify", "produce", "publish"]
TOPIC_PHASES = PHASES[1:]


class PhaseFailed(RuntimeError):
    pass


MIN_VERIFIED_SHARE = 0.5  # a verified video may run to half the target length; shorter is not worth posting


SCRIPT_TYPES = """
Kiểu dữ liệu bắt buộc: hook là một object có text và sources. body là mảng object.
Mỗi phần tử body cũng có text và sources. text là chuỗi, sources là mảng chuỗi.
Dùng dạng {"text":"…","sources":["S1-P2"]} với các mã đúng theo ghi chú.
Không được trả hook hay phần tử body dưới dạng chuỗi đơn. hashtags là mảng chuỗi."""


def banned_hits(text, banned):
    words = set(tokens(text))
    return [item for item in banned if (terms := set(tokens(item))) and terms <= words]


def tidy_script(script, min_body=3, keep_tags=()):
    """Deterministic clean-up of a drafted script: drop body lines that only repeat the hook (small models
    often open the body with the hook verbatim) and normalise hashtags. A hashtag that is not spelled from
    words of the script (the 4B model wrote "#giahong" for giá vàng) is dropped, except the channel's own."""
    script = dict(script)
    hook = set(tokens(script["hook"]["text"]))
    body = list(script["body"])
    for line in list(body):
        words = set(tokens(line["text"]))
        if len(body) > min_body and hook and words and len(hook & words) / len(hook | words) >= 0.8:
            body.remove(line)
    script["body"] = body
    words = "".join(tokens(" ".join([script.get("title", ""), script["hook"]["text"], script.get("caption", "")]
                                    + [line["text"] for line in body])))
    keep = {"".join(tokens(tag)) for tag in keep_tags}
    tags = []
    for tag in list(keep_tags) + list(script.get("hashtags", [])):
        tag = "#" + "".join(str(tag).split()).lstrip("#")
        folded = "".join(tokens(tag))
        if not folded or folded in {"".join(tokens(t)) for t in tags}:
            continue
        if folded in keep or folded in words:
            tags.append(tag)
    script["hashtags"] = tags
    return script


class Workflow:
    OUTPUTS = {"discover": "topics.json", "research": "research.json", "write": "script.json",
               "verify": "verified.json", "produce": "produce.json", "publish": "publish.json"}

    def __init__(self, session, topic=None):
        self.session = session
        self.profile = session.profile
        self.workspace = session.workspace
        self.topic = topic
        self.phases = {"discover": self.discover, "research": self.research, "write": self.write,
                       "verify": self.verify, "produce": self.produce, "publish": self.publish}

    # -- driver --------------------------------------------------------------------------------
    def run(self, start=None, until=None):
        for name in (start, until):
            if name and name not in PHASES:
                raise ValueError(f"Phase không hợp lệ: {name}. Chọn một trong {PHASES}")
        last = PHASES.index(until) if until else len(PHASES) - 1
        forced = set(PHASES[PHASES.index(start):]) if start else set()
        topics = self._phase("discover", self.workspace, forced, lambda: self.discover())["topics"]
        results = []
        for index, topic in enumerate(topics, 1):
            topic_ws = Workspace(self.workspace.dir, f"topic-{index}")
            topic_ws.write_json("topic.json", topic)
            try:
                for name in TOPIC_PHASES:
                    if PHASES.index(name) > last:
                        break
                    self._phase(name, topic_ws, forced, lambda n=name: self.phases[n](topic_ws, topic))
                results.append({"topic": topic["query"], "status": "ok", "dir": str(topic_ws.dir)})
            except PhaseFailed as exc:
                self.session.log("error", message=f"{topic['query']}: {exc}")
                results.append({"topic": topic["query"], "status": "failed", "error": str(exc)})
        self.workspace.write_json("summary.json", results)
        return results

    def run_topic_phase(self, index, name):
        """Run one topic phase again for topic-<index> alone (the web UI's publish button)."""
        if name not in TOPIC_PHASES:
            raise ValueError(f"Phase không hợp lệ cho một chủ đề: {name}")
        topic_ws = Workspace(self.workspace.dir, f"topic-{index}")
        topic = topic_ws.read_json("topic.json")
        if topic is None:
            raise PhaseFailed(f"Không có topic-{index} trong run {self.workspace.run_id}")
        return self._phase(name, topic_ws, {name}, lambda: self.phases[name](topic_ws, topic))

    def _phase(self, name, workspace, forced, action):
        output = self.OUTPUTS[name]
        if name not in forced and workspace.exists(output):
            self.session.log("info", message=f"Bỏ qua {name}: đã có {output}")
            return workspace.read_json(output)
        self.session.log("phase_start", phase=name, workspace=str(workspace.dir))
        started = time.monotonic()
        try:
            result = action()
        except PhaseFailed as exc:
            self.session.log("phase_end", phase=name, status="failed", error=str(exc),
                             seconds=round(time.monotonic() - started, 1))
            raise
        workspace.write_json(output, result)
        self.session.log("phase_end", phase=name, status="ok", seconds=round(time.monotonic() - started, 1))
        return result

    @staticmethod
    def _require(result, phase):
        if not result.ok:
            raise PhaseFailed(f"{phase} không hoàn thành ({result.status}{': ' + result.error if result.error else ''})")
        return result.output

    # -- phase 1: discover ------------------------------------------------------------------------
    def discover(self):
        count = self.profile.content.topics_per_run
        if self.topic:
            return {"topics": [{"query": self.topic, "angle": self.topic, "why": "Người dùng chỉ định",
                                "seed_urls": []}]}
        schema = {"type": "object", "required": ["topics"], "properties": {"topics": {
            "type": "array", "minItems": count, "maxItems": count, "items": {
                "type": "object", "required": ["query", "angle"], "properties": {
                    "query": {"type": "string", "minLength": 2}, "angle": {"type": "string", "minLength": 5},
                    "why": {"type": "string", "default": ""},
                    "seed_urls": {"type": "array", "items": {"type": "string"}, "default": []}}}}}}
        banned = self.profile.content.banned_topics

        def validator(output):
            errors = []
            for topic in output["topics"]:
                hits = banned_hits(topic["query"] + " " + topic["angle"], banned)
                if hits:
                    errors.append(f"Chủ đề '{topic['query']}' thuộc nhóm cần tránh: {hits}")
            queries = [t["query"].casefold() for t in output["topics"]]
            if len(set(queries)) != len(queries):
                errors.append("Các chủ đề bị trùng nhau")
            return errors

        agent = self.session.agent()
        system = playbooks.load("discover", self.profile, count=count)
        result = agent.run(system, f"Hãy chọn {count} chủ đề cho video hôm nay.",
                           tools=["google_trends", "web_search"], finish_schema=schema, validator=validator,
                           finish_description="Nộp danh sách chủ đề đã chọn.", max_steps=10)
        output = self._require(result, "discover")
        return {**output, "stats": result.stats()}

    # -- phase 2: research ------------------------------------------------------------------------
    def research(self, workspace, topic):
        content = self.profile.content
        ctx = self.session.context(workspace)
        agent = self.session.agent(ctx)
        schema = {"type": "object", "required": ["summary", "key_points"], "properties": {
            "summary": {"type": "string", "minLength": 20},
            "key_points": {"type": "array", "items": {"type": "string"}, "minItems": 2}}}

        def validator(output):
            from agentcontent.tools.notes import load_notes
            from agentcontent.tools.research import source_store
            notes = load_notes(ctx)
            store = source_store(ctx)
            cited = {pid.split("-", 1)[0] for note in notes for pid in note["passage_ids"]}
            domains = {store.sources[s]["domain"] for s in cited if s in store.sources}
            errors = []
            if len(notes) < 4:
                errors.append(f"Mới có {len(notes)} ghi chú, cần ít nhất 4 (dùng save_note)")
            if len(cited) < content.min_sources:
                errors.append(f"Ghi chú mới dẫn {len(cited)} nguồn, cần {content.min_sources}")
            if len(domains) < content.min_domains:
                errors.append(f"Ghi chú mới đến từ {len(domains)} trang, cần {content.min_domains} trang khác nhau")
            if len(cited) < content.min_sources or len(domains) < content.min_domains:
                errors.append("Gợi ý: web_search với từ khóa ngắn hơn hoặc khác đi, đọc bài từ trang báo chưa dùng, "
                              "hoặc search_archive để lấy bối cảnh")
            return errors

        system = playbooks.load("research", self.profile, query=topic["query"], angle=topic["angle"])
        seeds = "\n".join(f"- {url}" for url in topic.get("seed_urls", [])[:3]) or "(không có)"
        tools = ["web_search", "fetch_url", "save_note", "read_notes"]
        if "search_archive" in self.session.registry:
            tools.append("search_archive")
        result = agent.run(system, f"Bắt đầu nghiên cứu. Bài gợi ý:\n{seeds}", tools=tools, finish_schema=schema,
                           validator=validator, finish_description="Nộp tóm tắt khi đã đủ ghi chú.",
                           max_steps=max(self.session.config.harness.max_steps, 32))
        if not result.ok and result.status in {"max_steps", "timeout"} and not validator({}):
            # The evidence gate is what matters; if the notes already pass it, the summary can be built
            # from them instead of failing the topic because the model ran out of steps before `finish`.
            from agentcontent.tools.notes import load_notes
            claims = [note["claim"] for note in load_notes(ctx) if note["kind"] == "fact"] or \
                     [note["claim"] for note in load_notes(ctx)]
            self.session.log("info", message="Hết lượt nhưng ghi chú đã đạt yêu cầu: tự tổng hợp tóm tắt từ ghi chú")
            return {"summary": " ".join(claims[:2]), "key_points": claims[:8], "auto_summary": True,
                    "stats": result.stats()}
        output = self._require(result, "research")
        return {**output, "stats": result.stats()}

    # -- phase 3: write ---------------------------------------------------------------------------
    def _length_bounds(self):
        from agentcontent.tools.verify import SYLLABLES_PER_SECOND
        content = self.profile.content
        try:
            factor = 1 + int(self.profile.voice.rate.strip().rstrip("%")) / 100
        except ValueError:
            factor = 1.0
        per_second = SYLLABLES_PER_SECOND * factor
        return int(content.min_seconds * per_second), int(content.max_seconds * per_second)

    def _write_agent_run(self, workspace, topic, feedback=None, previous=None):
        from agentcontent.tools.notes import load_notes
        from agentcontent.tools.research import source_store
        from agentcontent.tools.verify import SCRIPT_SCHEMA, spoken_text, static_check
        ctx = self.session.context(workspace)
        notes = load_notes(ctx)
        research = workspace.read_json("research.json", {})
        min_words, max_words = self._length_bounds()
        store = source_store(ctx)

        def validator(script):
            errors = [f"{p['part']}: {p['reason']}" for p in static_check(store, script)]
            words = len(spoken_text(script).split())
            # A first draft must use the notes (60% of the target). A rewrite only fixes or drops flagged
            # lines: demanding length there made the model pad with invented details. Verify checks the floor.
            if not feedback and words < min_words * 0.6:
                errors.append(f"Lời đọc có {words} chữ, cần ít nhất {int(min_words * 0.6)} chữ: dùng thêm ghi chú "
                              "chưa dùng, không thêm dữ kiện ngoài ghi chú")
            elif words > max_words * 1.1:
                errors.append(f"Lời đọc có {words} chữ, dài quá; tối đa khoảng {max_words} chữ")
            return errors

        lines = [f"Chủ đề: {topic['query']}", f"Góc khai thác: {topic['angle']}",
                 f"Tóm tắt nghiên cứu: {research.get('summary', '')}",
                 "Các ý chính: " + "; ".join(research.get("key_points", [])), "", "Ghi chú (mã đoạn nguồn trong ngoặc):"]
        lines += [f"- {n['claim']} ({', '.join(n['passage_ids'])})" + (f" [{n['kind']}]" if n["kind"] != "fact" else "")
                  for n in notes]
        if previous and feedback:
            import json
            lines += ["", "Bản trước:", json.dumps(previous, ensure_ascii=False),
                      "", "Các câu bị đánh giá chưa đúng với nguồn. Sửa cho đúng ghi chú hoặc bỏ câu đó; giữ nguyên "
                      "các câu khác; không thêm dữ kiện mới để bù độ dài:"] + [f"- {f}" for f in feedback]
        system = playbooks.load("write", self.profile, min_words=min_words, max_words=max_words)

        if self.session.config.harness.explicit_script_types:
            system += SCRIPT_TYPES

        def line_problem(error):  # Verify rewrites or drops such lines
            return error.startswith(("hook:", "body["))
        script, stats = self._structured(system, "\n".join(lines), SCRIPT_SCHEMA, validator, "write",
                                         soft=line_problem)
        return tidy_script(script, keep_tags=self.profile.publish.hashtags), stats

    def _structured(self, system, user, schema, validator, phase, attempts=3, soft=None):
        """One-shot JSON generation constrained by `schema` (Ollama `format`), retried with the validator's
        errors. Used where the evidence is already in the prompt, so no tool loop is needed: small models
        follow a decoding constraint far more reliably than an instruction to call `finish`.
        soft(error) -> bool marks errors a later phase can repair: after the last attempt, an output whose
        only errors are soft is accepted instead of failing the phase."""
        from agentcontent.harness.loop import text_json
        from agentcontent.harness.registry import validate
        from agentcontent.llm import ModelError
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        stats = {"status": "error", "steps": 0, "tool_calls": 0, "invalid_tool_calls": 0, "prompt_tokens": 0,
                 "completion_tokens": 0, "seconds": 0.0, "error": ""}
        started = time.monotonic()
        errors, fallback = [], None
        for attempt in range(1, attempts + 1):
            stats["steps"] = attempt
            try:
                turn = self.session.model.chat(messages, schema=schema)
            except ModelError as exc:
                stats["error"] = str(exc)
                break
            stats["prompt_tokens"] += turn.prompt_tokens
            stats["completion_tokens"] += turn.completion_tokens
            raw = text_json(turn.content)
            output, errors = validate(schema, raw) if raw is not None else (None, ["Không phải JSON hợp lệ"])
            if not errors:
                errors = list(validator(output) or [])
            self.session.log("structured_output", phase=phase, attempt=attempt, ok=not errors, errors=errors,
                             content=(turn.content or "")[:2000], prompt_tokens=turn.prompt_tokens,
                             completion_tokens=turn.completion_tokens, latency=round(turn.latency, 2))
            if not errors:
                stats.update(status="finished", seconds=round(time.monotonic() - started, 2))
                return output, stats
            if output is not None and soft is not None and all(soft(error) for error in errors):
                fallback = (output, errors)
            stats["invalid_tool_calls"] += 1
            messages += [{"role": "assistant", "content": turn.content or ""},
                         {"role": "user", "content": "Kết quả chưa đạt, sửa và trả lại toàn bộ JSON:\n- "
                                                     + "\n- ".join(errors)}]
        stats["seconds"] = round(time.monotonic() - started, 2)
        if fallback is not None:
            stats.update(status="finished_with_issues", error="; ".join(fallback[1])[:300])
            self.session.log("info", message=f"{phase}: chuyển bản cuối sang bước kiểm chứng để sửa/bỏ câu lỗi")
            return fallback[0], stats
        raise PhaseFailed(f"{phase} không hoàn thành ({stats['error'] or '; '.join(errors)[:300]})")

    def write(self, workspace, topic):
        script, stats = self._write_agent_run(workspace, topic)
        result = {**script, "stats": stats}
        workspace.write_json("draft.json", result)
        return result

    # -- phase 4: verify --------------------------------------------------------------------------
    def verify(self, workspace, topic, rounds=2):
        from agentcontent.tools.verify import estimate_seconds, spoken_text, verify_claims
        ctx = self.session.context(workspace)
        script = {k: v for k, v in workspace.read_json("script.json").items() if k != "stats"}
        history, best, chosen_round = [], None, None
        judgments = []
        for attempt in range(rounds + 1):
            stripped = []
            if self.session.config.harness.strip_citation_echo:
                from agentcontent.tools.research import source_store
                from agentcontent.tools.verify import strip_citation_echo
                script, stripped = strip_citation_echo(source_store(ctx), script)
            report = verify_claims(ctx, script).data
            judgments.append({"round": attempt, "judge_attempted": report["judge_attempted"],
                              "verdicts": report["verdicts"]})
            workspace.write_json("judge_trace.json", judgments)
            history.append({"attempt": attempt, "problems": report["problems"]})
            if stripped:
                history[-1]["stripped_markers"] = stripped
            workspace.write_json("verify_attempts.json", history)
            workspace.write_json(f"verify_round_{attempt}.json", script)
            self.session.log("info", message=f"Kiểm chứng lần {attempt + 1}: {len(report['problems'])} câu cần sửa")
            if report["ok"]:
                chosen_round = attempt
                break
            if all(p["part"] == "judge" for p in report["problems"]):
                chosen_round = attempt
                # the static check passed but the judge itself failed: rewriting the script cannot fix that
                self.session.log("info", message="Bước kiểm chứng bằng model lỗi; giữ kết quả kiểm tra tĩnh")
                break
            # A rewrite can break lines that were fine, so keep the round that leaves the most verified speech.
            kept = self._drop_unsupported(script, report["problems"])
            if kept and (best is None or len(spoken_text(kept).split()) > len(spoken_text(best).split())):
                best = kept
                chosen_round = attempt
            if attempt == rounds:
                if best is None:
                    raise PhaseFailed("Không còn câu có nguồn sau kiểm chứng")
                script = best
                break
            feedback = [f"{p['part']}: {p['reason']}" for p in report["problems"] if p["part"] != "judge"]
            stats = (workspace.read_json("script.json", {}) or {}).get("stats", {})
            script, extra = self._write_agent_run(workspace, topic, feedback, script)
            for key in ("steps", "invalid_tool_calls", "prompt_tokens", "completion_tokens", "seconds"):
                stats[key] = round(stats.get(key, 0) + extra.get(key, 0), 2)  # rewrites count towards Write
            workspace.write_json("script.json", {**script, "stats": stats})
        seconds = estimate_seconds(spoken_text(script), self.profile.voice.rate)
        if seconds < self.profile.content.min_seconds * MIN_VERIFIED_SHARE:
            raise PhaseFailed(f"Sau kiểm tra tự động, kịch bản còn khoảng {seconds:.0f}s, quá ngắn")
        # Static errors short-circuit the model. A fallback may therefore have unchecked lines.
        from agentcontent.tools.verify import script_lines
        verdicts = judgments[chosen_round]["verdicts"]
        # Preserve positional identity across dropped lines and hook promotion, even for repeated text.
        original = workspace.read_json(f"verify_round_{chosen_round}.json")
        excluded = {p["part"] for p in history[chosen_round]["problems"]}
        retained = [line for line in script_lines(original) if line["part"] not in excluded]
        approved = {v["part"] for v in verdicts if v["supported"] and v["quote_found"] is not False}
        unchecked = [line["part"] for old, line in zip(retained, script_lines(script), strict=True)
                     if line["sources"] and old["part"] not in approved]
        return {"script": script, "checks": history, "estimated_seconds": round(seconds, 1),
                "selected_round": chosen_round, "unchecked_sourced_lines": unchecked,
                "judge_incomplete": bool(unchecked) or any(p["part"] == "judge" for c in history for p in c["problems"])}

    @staticmethod
    def _drop_unsupported(script, problems):
        bad = {p["part"] for p in problems}
        script = dict(script)
        script["body"] = [line for i, line in enumerate(script["body"]) if f"body[{i}]" not in bad]
        if "cta" in bad:
            script["cta"] = ""
        if "hook" in bad and not script["body"]:
            return None
        if "hook" in bad:
            script["hook"] = script["body"].pop(0)
        if not script["body"] and not script["hook"].get("sources"):
            return None
        return script

    # -- phase 5: produce -------------------------------------------------------------------------
    def produce(self, workspace, topic):
        from agentcontent.harness import ToolError
        from agentcontent.tools.produce import produce_media
        script = workspace.read_json("verified.json")["script"]
        try:
            result = produce_media(self.session.context(workspace), script)
        except ToolError as exc:
            raise PhaseFailed(str(exc)) from exc
        content = self.profile.content
        if not content.min_seconds * 0.7 <= result["seconds"] <= content.max_seconds * 1.25:
            self.session.log("info", message=f"Video dài {result['seconds']}s, lệch khỏi mục tiêu "
                                             f"{content.min_seconds}–{content.max_seconds}s")
        return result

    # -- phase 6: publish -------------------------------------------------------------------------
    def publish(self, workspace, topic):
        from agentcontent.tools.publish import build_package, publish_package, tiktok_token
        from agentcontent.tools.research import source_store
        mode = self.profile.publish.mode
        ctx = self.session.context(workspace)
        package = build_package(workspace, workspace.read_json("verified.json")["script"], source_store(ctx).all())
        if mode in {"draft", "auto"}:
            tool = self.session.registry.get("publish_tiktok")
            allowed, reason = self.session.permissions.check(tool, {"mode": mode, "title": package["title"]})
            if not allowed:
                self.session.log("info", message=reason + " Chỉ xuất file local.")
                mode = "export"
        package["seconds"] = (workspace.read_json("produce.json") or {}).get("seconds")
        # Local export, including a denied upload, must not refresh a TikTok token.
        token = tiktok_token() if mode in {"draft", "auto"} else None
        return publish_package(workspace, package, mode, token, self.profile.publish)
