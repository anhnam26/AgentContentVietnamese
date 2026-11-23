"""Implementations of the command line subcommands."""


def _todo(name):
    print(f"Lệnh '{name}' chưa được triển khai.")
    return 2


def run(args):
    return _todo("run")


def chat(args):
    return _todo("chat")


def replay(args):
    return _todo("replay")


def index_archive(args):
    return _todo("index-archive")


def evaluate(args):
    return _todo("eval")
