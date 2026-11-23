"""Keep the conversation inside a small model's context window.

Three mechanisms, cheapest first:
1. truncate each tool observation to max_observation_chars (full text saved as a workspace blob);
2. compact older tool results to a one-line stub, keeping the most recent ones verbatim;
3. if still over budget, shrink the number of verbatim results down to one.
"""

COMPACT_MARK = "[đã rút gọn để tiết kiệm context] "
CHARS_PER_TOKEN = 3.0  # rough figure for Vietnamese with Qwen's tokenizer


def estimate_tokens(messages):
    total = 0
    for message in messages:
        total += len(message.get("content") or "") + 16
        for call in message.get("tool_calls", []):
            total += len(str(call.get("arguments", ""))) + len(call.get("name", "")) + 16
    return int(total / CHARS_PER_TOKEN)


class ContextManager:
    def __init__(self, num_ctx, max_observation_chars=4000, keep_recent=6, workspace=None, reserve_tokens=2500):
        self.num_ctx = num_ctx
        self.max_observation_chars = max_observation_chars
        self.keep_recent = keep_recent
        self.workspace = workspace
        self.reserve_tokens = reserve_tokens  # room for tool schemas and the model's answer

    def observation(self, text):
        if len(text) <= self.max_observation_chars:
            return text
        note = ""
        if self.workspace is not None:
            blob = self.workspace.save_blob(text)
            note = f" Bản đầy đủ lưu tại blobs/{blob}.txt."
        head = text[: self.max_observation_chars]
        return f"{head}\n…[cắt bớt {len(text) - len(head)} ký tự.{note}]"

    @staticmethod
    def _stub(message):
        content = message.get("content") or ""
        if content.startswith(COMPACT_MARK):
            return message
        first = " ".join(content.split())[:160]
        return {**message, "content": f"{COMPACT_MARK}{first}…"}

    def compact(self, messages):
        budget = self.num_ctx - self.reserve_tokens
        keep = self.keep_recent
        while True:
            tool_indexes = [i for i, m in enumerate(messages) if m["role"] == "tool"]
            old = set(tool_indexes[:-keep]) if keep else set(tool_indexes)
            compacted = [self._stub(m) if i in old else m for i, m in enumerate(messages)]
            if estimate_tokens(compacted) <= budget or keep <= 1:
                return compacted
            keep -= 1
