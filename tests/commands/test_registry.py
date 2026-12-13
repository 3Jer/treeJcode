from concurrent.futures import ThreadPoolExecutor

import pytest

from treejcode import commands
from treejcode.commands import Command, CommandConflictError, InvalidCommandNameError


async def noop(ctx):
    pass


def command(name, *aliases, hidden=False):
    return Command(name, "description", "local", noop, aliases=aliases, hidden=hidden)


def test_atomic_replacement_and_removal():
    registry = commands.CommandRegistry()
    old = registry.register(command(" /Compact ", "/C", "c", "compact"))
    assert old.aliases == ("c",)
    assert registry.find("compact") == registry.find("/C") == registry.find("c") == old
    registry.register(command("help", "h"))
    for item in (command("compact"), command("C"), command("new", "compact"), command("new", "c")):
        with pytest.raises(CommandConflictError):
            registry.register(item)
    for item in (command("compact", "h"), command("compact", "help"), command("h")):
        with pytest.raises(CommandConflictError):
            registry.register(item, replace=True)
        assert registry.find("c") is old
    current = registry.register(command("compact", "shrink"), replace=True)
    assert registry.find("c") is None
    assert registry.unregister("/COMPACT") == current
    assert registry.unregister("compact") is registry.find("shrink") is None


@pytest.mark.parametrize("name", ["", "/", "//name", "a b", "x.y", "中文", "_a"])
def test_bad_names(name):
    registry = commands.CommandRegistry()
    for item in (command(name), command("valid", name)):
        with pytest.raises(InvalidCommandNameError):
            registry.register(item)
    assert registry.find(name) is None


def test_completion_is_sorted_and_hides_internal_commands():
    registry = commands.CommandRegistry()
    registry.register(command("compact", "c"))
    registry.register(command("clear"))
    registry.register(command("help", "h", "?"))
    registry.register(command("config", "cfg", hidden=True))
    assert [c.insert_text for c in registry.complete("")] == ["/clear", "/compact", "/help"]
    assert [(c.insert_text, c.command_name, c.is_alias) for c in registry.complete("/C")] == [
        ("/clear", "clear", False),
        ("/compact", "compact", False),
        ("/c", "compact", True),
    ]
    assert registry.complete("?")[0].command_name == "help"
    assert registry.find("cfg").hidden
    assert len(registry.list_commands(include_hidden=True)) == 4


def test_concurrent_registry_snapshots():
    registry = commands.CommandRegistry()

    def worker(i):
        for _ in range(100):
            cmd = registry.register(command(f"job{i}", f"alias{i}"))
            assert registry.find(f"alias{i}") == cmd
            assert f"/job{i}" in [c.insert_text for c in registry.complete("j")]
            assert registry.unregister(cmd.name) == cmd

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(worker, range(16)))
    assert not registry.list_commands()
