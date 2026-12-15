"""Linux bubblewrap command wrapping with an optional seccomp filter."""

import asyncio
import os
import platform
import shutil
import struct
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Final

from treejcode.security.models import SandboxMode, SandboxStatus, SecurityConfig
from treejcode.security.path_sandbox import (
    allowed_roots,
    config_roots,
    resolve_sandbox_path,
    sensitive_targets,
)
from treejcode.security.path_sandbox import (
    worktree_common_dir as _resolve_worktree_git_common_dir,
)
from treejcode.tools.base import PreparedCommand

AUDIT_ARCH_X86_64: Final = 0xC000003E
AUDIT_ARCH_AARCH64: Final = 0xC00000B7
SECCOMP_RET_KILL_PROCESS: Final = 0x80000000
SECCOMP_RET_EPERM: Final = 0x00050001
SECCOMP_RET_ALLOW: Final = 0x7FFF0000

# ptrace, mount, umount2, chroot, pivot_root, kexec_load, reboot, swapon,
# swapoff, init_module, finit_module, delete_module, bpf, userfaultfd,
# perf_event_open, acct in Linux's respective syscall tables.
_X86_64_SYSCALLS = (101, 165, 166, 161, 155, 246, 169, 167, 168, 175, 313, 176, 321, 323, 298, 163)
_AARCH64_SYSCALLS = (117, 40, 39, 51, 41, 104, 142, 224, 225, 105, 273, 106, 280, 282, 241, 89)

type ProbeRunner = Callable[[tuple[str, ...]], Awaitable[bool]]


class SandboxUnavailableError(RuntimeError):
    """An explicitly requested sandbox could not be established."""


def build_seccomp_filter(arch: str) -> bytes | None:
    """Build a classic BPF filter for a supported Linux audit architecture."""
    if arch == "x86_64":
        audit_arch, numbers = AUDIT_ARCH_X86_64, _X86_64_SYSCALLS
    elif arch == "aarch64":
        audit_arch, numbers = AUDIT_ARCH_AARCH64, _AARCH64_SYSCALLS
    else:
        return None

    # BPF_LD|BPF_W|BPF_ABS, BPF_JMP|BPF_JEQ|BPF_K, and BPF_RET|BPF_K.
    instructions = [
        (0x20, 0, 0, 4),
        (0x15, 1, 0, audit_arch),
        (0x06, 0, 0, SECCOMP_RET_KILL_PROCESS),
        (0x20, 0, 0, 0),
    ]
    if arch == "x86_64":
        # x32 shares the audit architecture with x86-64 but uses another ABI.
        instructions.extend(((0x45, 0, 1, 0x40000000), (0x06, 0, 0, SECCOMP_RET_EPERM)))
    for number in numbers:
        instructions.extend(((0x15, 0, 1, number), (0x06, 0, 0, SECCOMP_RET_EPERM)))
    instructions.append((0x06, 0, 0, SECCOMP_RET_ALLOW))
    return b"".join(struct.pack("<HBBI", *instruction) for instruction in instructions)


async def _stop_probe(process: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        process.kill()
    await process.wait()


async def _run_probe(argv: tuple[str, ...]) -> bool:
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
    )
    try:
        process = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        with suppress(OSError):
            await _stop_probe(await spawn)
        raise
    try:
        return await process.wait() == 0
    except asyncio.CancelledError:
        await _stop_probe(process)
        raise


async def probe_bwrap(runner: ProbeRunner | None = None) -> tuple[str | None, str | None]:
    """Return the verified bubblewrap executable or the reason it is unavailable."""
    if sys.platform != "linux":
        return None, "requires Linux"
    executable = await asyncio.to_thread(shutil.which, "bwrap")
    if executable is None:
        return None, "bwrap was not found on PATH"
    executable = str(Path(executable).absolute())
    argv = (
        executable,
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
    try:
        async with asyncio.timeout(2):
            if await (runner if runner is not None else _run_probe)(argv):
                return executable, None
    except TimeoutError:
        return None, "probe timed out"
    except OSError as exc:
        return None, str(exc)
    return None, "probe failed; user namespaces may be disabled"


class OsSandbox:
    """Resolve the configured mode and prepare a wrapped Bash invocation."""

    def __init__(self, config: SecurityConfig, *, probe_runner: ProbeRunner | None = None) -> None:
        self.config = config
        self._probe_runner = probe_runner
        self._lock = asyncio.Lock()
        self._status = SandboxStatus(config.sandbox_mode, "off", False, False, True)
        self._initialized = False
        self._unavailable: str | None = None
        self._executable: str | None = None
        self._filter: bytes | None = None

    @property
    def status(self) -> SandboxStatus:
        return self._status

    @property
    def requires_wrapper(self) -> bool:
        """Whether Bash must go through this wrapper, including explicit startup failures."""
        return self._status.effective_mode != "off" or self._unavailable is not None

    @property
    def unavailable_reason(self) -> str | None:
        """Report an explicit startup failure until the user switches modes."""
        return self._unavailable

    async def initialize(self) -> SandboxStatus:
        """Probe once; retain explicit startup errors for Bash execution."""
        async with self._lock:
            if not self._initialized:
                try:
                    await self._configure(self.config.sandbox_mode, self.config.sandbox_explicit)
                except SandboxUnavailableError as exc:
                    self._unavailable = str(exc)
                self._initialized = True
        return self.status

    async def set_mode(self, mode: SandboxMode) -> SandboxStatus:
        """Switch only after the requested mode is available."""
        async with self._lock:
            await self._configure(mode, explicit=True)
            self._initialized = True
        return self.status

    async def _configure(self, mode: SandboxMode, explicit: bool) -> None:
        executable, reason = (
            (None, None) if mode == "off" else await probe_bwrap(self._probe_runner)
        )
        fallback = None
        if reason is not None:
            problem = f"Linux bubblewrap sandbox unavailable ({reason})"
            if explicit or mode != "auto_allow":
                raise SandboxUnavailableError(
                    f"{problem}; install/enable bwrap or run /sandbox off."
                )
            fallback = f"{problem}; fell back to standard permission mode (sandbox off)."
        seccomp = None
        if executable is not None and self.config.sandbox_seccomp:
            # platform.machine() uses uname's machine without a subprocess.
            seccomp = build_seccomp_filter(platform.machine())
        self._executable = executable
        self._filter = seccomp
        self._unavailable = None
        self._status = SandboxStatus(
            configured_mode=mode,
            effective_mode=mode if executable is not None else "off",
            bwrap_available=executable is not None,
            seccomp_active=seccomp is not None,
            network_allowed=executable is None or self.config.sandbox_allow_network,
            fallback_reason=fallback,
        )

    async def prepare(self, command: str, cwd: Path) -> PreparedCommand:
        """Construct the invocation and transfer ownership of its filter descriptor."""
        await self.initialize()
        if self._unavailable is not None:
            raise SandboxUnavailableError(self._unavailable)
        executable = self._executable
        seccomp = self._filter
        if executable is None:
            return PreparedCommand(shell_command=command)
        roots, protected = await asyncio.to_thread(_mount_paths, cwd, self.config)
        resolved = roots[0]
        argv = [executable, "--unshare-user", "--unshare-pid", "--die-with-parent", "--new-session"]
        if not self.config.sandbox_allow_network:
            argv.append("--unshare-net")
        argv.extend(("--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"))
        for root in roots:
            argv.extend(("--bind", str(root), str(root)))
        for path in protected:
            argv.extend(("--ro-bind", str(path), str(path)))
        tail = ("--chdir", str(resolved), "--", "/bin/sh", "-c", command)
        if seccomp is None:
            return PreparedCommand(argv=(*argv, *tail), cwd=resolved)

        fd = _filter_pipe(seccomp)

        def cleanup() -> None:
            os.close(fd)

        return PreparedCommand(
            argv=(*argv, "--seccomp", str(fd), *tail), cwd=resolved, pass_fds=(fd,), cleanup=cleanup
        )


def _mount_paths(cwd: Path, config: SecurityConfig) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    roots = allowed_roots(cwd, config)
    # Resolve existing overlays to protect the underlying targets of symlinks.
    protected = dict.fromkeys(
        resolve_sandbox_path(str(path), cwd)
        for path in (*sensitive_targets(cwd, config), *config_roots(cwd, config))
        if path.exists()
    )
    if common := _resolve_worktree_git_common_dir(roots[0]):
        roots = (*roots, common)
        for target in (common / "hooks", common / "config"):
            if target.exists():
                protected[target.resolve()] = None
    return tuple(root for root in roots if root.is_dir()), tuple(protected)


def _filter_pipe(data: bytes) -> int:
    read_fd, write_fd = os.pipe()
    try:
        if os.write(write_fd, data) != len(data):
            raise OSError("Incomplete seccomp filter write")
    except BaseException:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)
    return read_fd
