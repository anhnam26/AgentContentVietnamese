"""Permission gate: read tools run freely, write tools stay in the run folder, external tools need consent."""


class PermissionPolicy:
    def __init__(self, allow_external=False, approver=None):
        """approver(tool, arguments) -> bool asks a human; None means non-interactive (deny external)."""
        self.allow_external = allow_external
        self.approver = approver

    def check(self, tool, arguments):
        if tool.side_effect in {"read", "write"}:
            return True, ""
        if self.allow_external:
            return True, ""
        if self.approver is not None and self.approver(tool, arguments):
            return True, ""
        return False, (f"Công cụ {tool.name} tác động ra bên ngoài và chưa được cho phép. "
                       "Người dùng cần bật chế độ đăng tự động hoặc xác nhận.")


def console_approver(tool, arguments):
    preview = ", ".join(f"{key}={str(value)[:60]}" for key, value in arguments.items())
    try:
        answer = input(f"\nCho phép agent chạy {tool.name}({preview})? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes", "c", "có"}
