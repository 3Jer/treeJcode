import os
import struct

import pytest

from treejcode.security.models import SecurityConfig


@pytest.fixture
def available_bwrap(monkeypatch):
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bwrap" if name == "bwrap" else None)

    async def probe(argv):
        assert argv == (
            "/usr/bin/bwrap",
            "--unshare-user",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--",
            "/bin/true",
        )
        return True

    return probe


@pytest.mark.parametrize("network", [False, True])
async def test_bwrap_mounts_and_filter_fd(policy, available_bwrap, monkeypatch, network):
    from treejcode.security.os_sandbox import OsSandbox, build_seccomp_filter

    _, ctx, config = policy
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    (ctx.cwd / ".treejcode").mkdir()
    config_path = ctx.cwd / ".treejcode/config.json"
    config_path.touch()
    local = ctx.cwd / ".treejcode/config.local.yaml"
    local.touch()
    config.global_config_dir.mkdir()
    skills = config.global_config_dir / "skills"
    skills.mkdir()
    agents = (ctx.cwd / ".treejcode/agents", config.global_config_dir / "agents")
    for directory in agents:
        directory.mkdir()
    extra = ctx.cwd.parent / "extra"
    extra.mkdir()
    config = config.model_copy(
        update={
            "sandbox_mode": "auto_allow",
            "sandbox_allow_network": network,
            "extra_allowed_roots": ("../extra", "../missing"),
        }
    )
    sandbox = OsSandbox(config, probe_runner=available_bwrap)
    prepared = await sandbox.prepare("printf ok", ctx.cwd)
    argv = prepared.argv

    def contains(*values):
        return any(argv[i : i + len(values)] == values for i in range(len(argv)))

    try:
        assert argv[:5] == (
            "/usr/bin/bwrap",
            "--unshare-user",
            "--unshare-pid",
            "--die-with-parent",
            "--new-session",
        )
        assert ("--unshare-net" in argv) == (not network)
        assert contains("--ro-bind", "/", "/")
        assert contains("--dev", "/dev")
        assert contains("--proc", "/proc")
        for root in (ctx.cwd, ctx.cwd.parent / "scratch", extra):
            assert contains("--bind", str(root), str(root))
        assert str(ctx.cwd.parent / "missing") not in argv
        for path in (config_path, local, skills, *agents):
            assert contains("--ro-bind", str(path), str(path))
            assert argv.index("--bind") < argv.index(str(path))
        assert str(ctx.cwd / ".treejcode/permissions.json") not in argv
        assert argv[-6:] == ("--chdir", str(ctx.cwd), "--", "/bin/sh", "-c", "printf ok")
        (fd,) = prepared.pass_fds
        assert contains("--seccomp", str(fd))
        assert os.read(fd, 4096) == build_seccomp_filter("x86_64")
        assert sandbox.status.seccomp_active and sandbox.status.effective_mode == "auto_allow"
    finally:
        prepared.cleanup()
    with pytest.raises(OSError):
        os.fstat(fd)


@pytest.mark.parametrize(
    "arch,audit,blocked",
    [
        (
            "x86_64",
            0xC000003E,
            [101, 165, 166, 161, 155, 246, 169, 167, 168, 175, 313, 176, 321, 323, 298, 163],
        ),
        (
            "aarch64",
            0xC00000B7,
            [117, 40, 39, 51, 41, 104, 142, 224, 225, 105, 273, 106, 280, 282, 241, 89],
        ),
    ],
)
def test_seccomp_filter_architecture_and_policy(arch, audit, blocked):
    from treejcode.security.os_sandbox import build_seccomp_filter

    program = list(struct.iter_unpack("<HBBI", build_seccomp_filter(arch)))
    assert program[:2] == [(0x20, 0, 0, 4), (0x15, 1, 0, audit)]
    assert program[-1] == (6, 0, 0, 0x7FFF0000)

    def evaluate(arch_value, syscall):
        pc = accumulator = 0
        while True:
            op, yes, no, arg = program[pc]
            pc += 1
            if op == 0x20:
                accumulator = {0: syscall, 4: arch_value}[arg]
            elif op == 0x15:
                pc += yes if accumulator == arg else no
            elif op == 0x45:
                pc += yes if accumulator & arg else no
            else:
                assert op == 6
                return arg

    assert evaluate(audit, 63) == 0x7FFF0000
    assert evaluate(audit ^ 1, 63) == 0x80000000
    assert all(evaluate(audit, number) == 0x50001 for number in blocked)
    if arch == "x86_64":
        assert evaluate(audit, 0x40000000 | 101) == 0x50001


async def test_unknown_arch_keeps_bwrap_without_filter(policy, available_bwrap, monkeypatch):
    from treejcode.security.os_sandbox import OsSandbox, build_seccomp_filter

    _, ctx, config = policy
    monkeypatch.setattr("platform.machine", lambda: "unknown")
    assert build_seccomp_filter("unknown") is None
    sandbox = OsSandbox(
        config.model_copy(update={"sandbox_mode": "enabled"}), probe_runner=available_bwrap
    )
    prepared = await sandbox.prepare("true", ctx.cwd)
    assert prepared.pass_fds == ()
    assert "--seccomp" not in prepared.argv
    assert not sandbox.status.seccomp_active
    assert sandbox.status.effective_mode == "enabled"


@pytest.mark.parametrize(
    "mode,explicit", [("auto_allow", False), ("auto_allow", True), ("enabled", True)]
)
async def test_failed_probe_falls_back_only_for_implicit_auto(
    mode, explicit, monkeypatch, tmp_path
):
    from treejcode.security.os_sandbox import OsSandbox, SandboxUnavailableError

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/bwrap")

    async def fail(argv):
        return False

    sandbox = OsSandbox(
        SecurityConfig(sandbox_mode=mode, sandbox_explicit=explicit), probe_runner=fail
    )
    if explicit:
        with pytest.raises(SandboxUnavailableError, match="/sandbox off"):
            await sandbox.prepare("true", tmp_path)
        assert not sandbox.status.bwrap_available
    else:
        prepared = await sandbox.prepare("true", tmp_path)
        assert prepared.shell_command == "true"
        assert sandbox.status.effective_mode == "off"
        assert "fell back" in sandbox.status.fallback_reason

    with pytest.raises(SandboxUnavailableError):
        await sandbox.set_mode("enabled")
    assert sandbox.status.configured_mode == mode
    assert (await sandbox.set_mode("off")).configured_mode == "off"


async def test_worktree_mounts(available_bwrap, git_repo):
    from treejcode.security.os_sandbox import OsSandbox

    root, git = git_repo
    path = root / ".treejcode/worktrees/demo"
    await git(root, "worktree", "add", "-b", "worktree-demo", str(path))
    sandbox = OsSandbox(
        SecurityConfig(sandbox_mode="enabled", sandbox_seccomp=False), probe_runner=available_bwrap
    )
    argv = (await sandbox.prepare("git commit", path)).argv
    mounts = [argv[i : i + 3] for i, v in enumerate(argv) if v in ("--bind", "--ro-bind")]
    common = str(root / ".git")
    assert ("--bind", common, common) in mounts
    assert ("--bind", str(root), str(root)) not in mounts
    for name in ("config", "hooks"):
        target = common + "/" + name
        assert mounts.index(("--ro-bind", target, target)) > mounts.index(
            ("--bind", common, common)
        )
    writable = [target for flag, _, target in mounts if flag == "--bind"]
    assert not any(str(root).startswith(target + "/") for target in writable)
    (path / ".git").write_text("gitdir: " + str(root))
    argv = (await sandbox.prepare("true", path)).argv
    assert str(root) not in argv
