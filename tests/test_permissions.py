import unittest
from unittest import mock

from agentcontent.harness.permissions import PermissionPolicy, console_approver
from agentcontent.harness.registry import Tool


def tool(side_effect):
    return Tool(name=f"{side_effect}_tool", description="", parameters={}, handler=lambda: None,
                side_effect=side_effect)


class PermissionPolicyTests(unittest.TestCase):
    def test_read_and_write_tools_need_no_consent(self):
        policy = PermissionPolicy()
        for side_effect in ("read", "write"):
            self.assertEqual(policy.check(tool(side_effect), {}), (True, ""))

    def test_external_tool_is_denied_without_approver(self):
        allowed, reason = PermissionPolicy().check(tool("external"), {"mode": "draft"})
        self.assertFalse(allowed)
        self.assertIn("external_tool", reason)

    def test_auto_mode_allows_external_tool_without_asking(self):
        approver = mock.Mock(return_value=False)
        policy = PermissionPolicy(allow_external=True, approver=approver)
        self.assertEqual(policy.check(tool("external"), {}), (True, ""))
        approver.assert_not_called()

    def test_approver_decides_and_sees_the_arguments(self):
        arguments = {"mode": "draft", "title": "Giá vàng hôm nay"}
        yes = mock.Mock(return_value=True)
        self.assertTrue(PermissionPolicy(approver=yes).check(tool("external"), arguments)[0])
        yes.assert_called_once_with(mock.ANY, arguments)
        self.assertFalse(PermissionPolicy(approver=lambda t, a: False).check(tool("external"), arguments)[0])


class ConsoleApproverTests(unittest.TestCase):
    def ask(self, answer):
        with mock.patch("builtins.input", side_effect=[answer]) as prompt, mock.patch("builtins.print"):
            result = console_approver(tool("external"), {"title": "dòng 1\ndòng 2"})
        return result, prompt.call_args[0][0]

    def test_yes_answers_allow(self):
        for answer in ("y", "Yes", " c ", "có"):
            self.assertTrue(self.ask(answer)[0], answer)

    def test_anything_else_denies(self):
        for answer in ("", "n", "ok"):
            self.assertFalse(self.ask(answer)[0], answer)

    def test_arguments_are_shown_escaped(self):
        _, shown = self.ask("n")
        self.assertIn("dòng 1\\ndòng 2", shown)

    def test_non_interactive_run_denies(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertFalse(console_approver(tool("external"), {}))


if __name__ == "__main__":
    unittest.main()
