import pytest


@pytest.mark.parametrize(
    "expr,expected",
    [
        (None, True),
        ("", True),
        (True, True),
        ("FALSE", False),
        (False, False),
        ("args.command =~ /a && b/ && tool == bash", True),
        ('args.command == "a && b" || tool != Bash', True),
        ("tool =~ 'BASH' && tool glob b?sh && tool !~ /z/", True),
        ("args.path =~ /file/i && args.path !~ 'file'", True),
        ("args.path == file || tool != bash", False),
        ("mode == plan && event == pre_tool_use && is_error == false", True),
        ("args.nested.flag == true && args.missing == ''", True),
        ("file_path =~ /src\\/a/ && error != x", True),
        ("tool == WriteFile", False),
    ],
)
def test_conditions(tmp_path, expr, expected):
    from treejcode.hooks.conditions import evaluate_condition, parse_condition
    from treejcode.hooks.models import HookContext

    ctx = HookContext(
        "pre_tool_use",
        tmp_path,
        mode="plan",
        tool_name="Bash",
        file_path="src/a",
        tool_args={"command": "a && b", "path": "File", "nested": {"flag": True}},
    )
    assert evaluate_condition(parse_condition(expr), ctx) is expected


@pytest.mark.parametrize(
    "expr",
    [
        "tool == a || tool == b && tool == c",
        "(tool == a)",
        "tool == A &&",
        "tool =~ /oops",
        'tool == "a',
        "tool =~ /[/",
        "bad x",
        "tool == two words",
        'tool == "a" "b"',
        "tool globx",
        "tool =~ /a/g",
        "tool == /regex/",
        3,
    ],
)
def test_invalid(expr):
    from treejcode.hooks.conditions import ConditionParseError, parse_condition

    with pytest.raises(ConditionParseError):
        parse_condition(expr)


@pytest.mark.parametrize(
    "pattern,path,expected",
    [
        ("**/*.py", "a.py", True),
        ("**/*.py", "src/x/a.py", True),
        ("*.py", "src/a.py", False),
        ("src/**", "src", True),
        ("src/**", "src2", False),
        ("src/?", "src\\a", True),
        ("**", "src/x", True),
        ("src/*.py", "src/a.PY", False),
    ],
)
def test_glob(pattern, path, expected):
    from treejcode.hooks.conditions import match_glob

    assert match_glob(pattern, path) is expected
