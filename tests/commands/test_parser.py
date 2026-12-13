import pytest


@pytest.mark.parametrize(
    ("raw", "name", "args"),
    [
        ("  /  ", "", ""),
        ("/help", "help", ""),
        ("/?", "?", ""),
        (" /COMPACT  保留数据库 ", "compact", "保留数据库"),
        ("/review\n重点看鉴权\n和并发", "review", "重点看鉴权\n和并发"),
        ("/review /etc/hosts", "review", "/etc/hosts"),
    ],
)
def test_parse_command(raw, name, args):
    from treejcode.commands import ParsedCommand, parse_command

    assert parse_command(raw) == ParsedCommand(name, args, raw)


@pytest.mark.parametrize(
    "text", ["", "  ", "hello /help", "/home/yefei/app.py 看看", "/etc/hosts", "// TODO"]
)
def test_pass_through(text):
    from treejcode.commands import parse_command

    assert parse_command(text) is None
