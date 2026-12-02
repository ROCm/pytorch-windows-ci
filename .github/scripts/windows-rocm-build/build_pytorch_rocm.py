#!/usr/bin/env python
# Copyright Advanced Micro Devices, Inc.
# SPDX-License-Identifier: MIT
"""Builds the PyTorch wheel with ROCm on Windows.

Self-contained: it needs only Python (standard library), git, an activated MSVC
environment, and the `rocm` pip packages (the ROCm SDK) from a package index.

Steps (each prints what it runs):
  1. install the ROCm SDK wheels with pip (skipped without --rocm-version)
  2. ask the installed SDK where it is (python -m rocm_sdk path ...)
  3. hipify the PyTorch sources (tools/amd_build/build_amd.py)
  4. set up the build environment for ROCm on Windows
  5. write torch/_rocm_init.py and copy the OpenMP and libuv DLLs into torch/lib
  6. pip install the build requirements
  7. python -m build --wheel --no-isolation
  8. copy the wheel to --output-dir, install it, and import-check it

Use --dry-run to print the environment and the commands without running anything
that changes files.

Example (from a Visual Studio x64 environment):

    python build_pytorch_rocm.py ^
        --source-dir C:/pytorch ^
        --rocm-arch "gfx1200;gfx1201" ^
        --rocm-version 10.1.0 ^
        --index-url https://stable.repo.amd.com/rocm/whl-next/ ^
        --output-dir C:/out --max-jobs 8 --clean
"""

import argparse
import ctypes
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

# PyTorch's requirements-build.txt only says cmake>=3.27, so every fresh environment gets the newest
# CMake. CMake 4.5 (4.5.1 in our builds from 2026-12-01) stops the HIP configure step with "The current configuration
# uses the Clang compiler tool with mixed frontend variants (GNU and MSVC CL like)" because the HIP
# compiler is clang (GNU-like) while the C and C++ compilers are clang-cl (MSVC-like). Four builds
# failed that way; the last good build used CMake 4.4.5. Stay below 4.5 until PyTorch or CMake fixes it.
CMAKE_REQUIREMENT = "cmake>=3.27,<4.5"

# ROCm libraries that torch/_rocm_init.py preloads on Windows. The names are the
# "shortnames" understood by rocm_sdk.initialize_process().
WINDOWS_PRELOADS = [
    "amd_comgr",
    "amdhip64",
    "hiprtc",
    "hipblas",
    "hipfft",
    "hiprand",
    "hipsparse",
    "hipsparselt",
    "hipsolver",
    "hipblaslt",
    "miopen",
    "hipdnn",
    "rocm-openblas",
]

DRY_RUN = False


def run(args, cwd, env=None, check=True):
    """Runs a command, printing it (and the environment overrides) first."""
    args = [str(a) for a in args]
    print(f"++ Exec [{cwd}]$ {shlex.join(args)}", flush=True)
    if env:
        print(":: Env overrides:")
        for key, value in env.items():
            print(f"  {key}={value}")
    if DRY_RUN:
        return ""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(args, cwd=str(cwd), env=full_env, check=check)


def capture(args, cwd=None):
    """Runs a command and returns its stripped output. Fails loudly."""
    args = [str(a) for a in args]
    print(f"++ Capture $ {shlex.join(args)}", flush=True)
    result = subprocess.run(
        args, cwd=str(cwd) if cwd else None, capture_output=True, text=True
    )
    if result.returncode != 0:
        # Show what the command said before failing.
        print(result.stdout + result.stderr)
        raise subprocess.CalledProcessError(result.returncode, args)
    # Only standard output is the answer; warnings on standard error must not leak into it.
    return result.stdout.strip()


def rocm_sdk(*args):
    return capture([sys.executable, "-m", "rocm_sdk", *args])


def parse_args():
    p = argparse.ArgumentParser(description="Build PyTorch with ROCm on Windows.")
    p.add_argument("--source-dir", type=Path, required=True, help="PyTorch checkout")
    p.add_argument(
        "--output-dir", type=Path, required=True, help="where the wheel is copied"
    )
    p.add_argument(
        "--rocm-arch", required=True, help="GPU targets, e.g. 'gfx1200;gfx1201'"
    )
    p.add_argument(
        "--rocm-version",
        default="",
        help="rocm SDK version to install (omit to use the installed one)",
    )
    p.add_argument(
        "--index-url", default="", help="pip index that serves the rocm packages"
    )
    p.add_argument(
        "--max-jobs", default="", help="limit parallel compile jobs (MAX_JOBS)"
    )
    p.add_argument("--build-number", default="1")
    p.add_argument("--clean", action="store_true", help="remove build/ and dist/ first")
    p.add_argument("--skip-hipify", action="store_true")
    p.add_argument(
        "--heartbeat-seconds",
        type=int,
        default=60,
        help="print memory and disk use into the log this often during the build (0 = off)",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="print, do not change anything"
    )
    return p.parse_args()


def install_rocm(args):
    if not args.rocm_version:
        print(
            "--- Not installing the ROCm SDK (no --rocm-version); using the installed one"
        )
        return
    cmd = [sys.executable, "-m", "pip", "install", "--force-reinstall", "--pre"]
    if args.index_url:
        cmd += ["--index-url", args.index_url]
    cmd.append(f"rocm[libraries,devel]=={args.rocm_version}")
    run(cmd, cwd=Path.cwd())


def git_short_sha(source_dir):
    try:
        return capture(
            [
                "git",
                "-c",
                f"safe.directory={source_dir}",
                "rev-parse",
                "--short=8",
                "HEAD",
            ],
            cwd=source_dir,
        )
    except Exception as exc:  # not a git checkout (for example in a dry run)
        print(f"WARNING: could not read the git commit in {source_dir}: {exc}")
        return ""


def compute_version(source_dir, sdk_version):
    base = (source_dir / "version.txt").read_text().strip()
    sha = git_short_sha(source_dir)
    name = "devrocm" if "dev" in sdk_version else "rocm"
    local = f"{name}{sdk_version.replace('+', '-')}"
    if sha:
        local = f"git{sha}.{local}"
    return f"{base}+{local}"


def build_env(args, rocm_root, rocm_bin, rocm_cmake, version, sdk_version):
    arch = args.rocm_arch.replace(",", ";")
    llvm_bin = rocm_root / "lib" / "llvm" / "bin"
    env = {
        "PYTHONUTF8": "1",
        # --- where ROCm is
        "CMAKE_PREFIX_PATH": str(rocm_cmake),
        "ROCM_HOME": str(rocm_root),
        "ROCM_PATH": str(rocm_root),
        "PATH": str(rocm_bin) + os.pathsep + os.environ.get("PATH", ""),
        # --- what to build
        "PYTORCH_ROCM_ARCH": arch,
        "USE_ROCM": "ON",
        "USE_CUDA": "OFF",
        "USE_MPI": "OFF",
        "USE_NUMA": "OFF",
        "USE_GLOO": "ON",
        "USE_KINETO": os.environ.get("USE_KINETO", "OFF"),
        # Flash attention (aotriton) is assumed on: this workflow builds only gfx1200 and
        # gfx1201. Turn it off here if a target that cannot build it is ever added.
        "USE_FLASH_ATTENTION": "ON",
        "USE_MEM_EFF_ATTENTION": "ON",
        "BUILD_TEST": "0",
        # --- compiler: ROCm's clang in MSVC-compatible mode, MSVC environment already active
        "DISTUTILS_USE_SDK": "1",
        "HIP_CLANG_PATH": llvm_bin.resolve().as_posix(),
        "CC": str((llvm_bin / "clang-cl.exe").resolve()),
        "CXX": str((llvm_bin / "clang-cl.exe").resolve()),
        # --- wheel metadata
        "PYTORCH_BUILD_VERSION": version,
        "PYTORCH_BUILD_NUMBER": args.build_number,
        "PYTORCH_EXTRA_INSTALL_REQUIREMENTS": f"rocm[libraries]=={sdk_version}",
    }
    if args.max_jobs:
        env["MAX_JOBS"] = str(args.max_jobs)
    # clang must look for the device libraries in the SDK, not guess.
    bitcode = rocm_root / "lib" / "llvm" / "amdgcn" / "bitcode"
    if bitcode.exists():
        env["HIP_DEVICE_LIB_PATH"] = str(bitcode)
    else:
        print(f"WARNING: {bitcode} not found; relying on clang's search")
    # OpenBLAS shipped with the SDK.
    host_math = rocm_root / "lib" / "host-math"
    if host_math.exists():
        env.update(
            {
                "BLAS": "OpenBLAS",
                "OpenBLAS_HOME": str(host_math),
                "OpenBLAS_LIB_NAME": "rocm-openblas",
            }
        )
    else:
        print(f"WARNING: {host_math} not found; building without OpenBLAS")
    return env


def write_rocm_init(source_dir, sdk_version):
    """torch/__init__.py imports torch._rocm_init if it exists (see upstream torch/__init__.py)."""
    names = ", ".join(f"'{n}'" for n in WINDOWS_PRELOADS)
    text = textwrap.dedent(
        f"""
        def initialize():
            import rocm_sdk
            rocm_sdk.initialize_process(
                preload_shortnames=[{names}],
                check_version='{sdk_version}')
        """
    )
    target = source_dir / "torch" / "_rocm_init.py"
    print(f"--- Writing {target}")
    if not DRY_RUN:
        target.write_text(text)


def copy_dll(src, dest_dir, what):
    print(f"--- Copying {what}: {src} -> {dest_dir}")
    if not DRY_RUN:
        shutil.copy2(src, dest_dir)


def find_libomp(redist):
    """Returns (path, is_release) for the x64 LLVM OpenMP runtime in the Visual Studio
    redistributable tree: <redist>/x64/Microsoft.VC<toolset>.OpenMP.LLVM/libomp140.x86_64.dll

    The release copy is preferred. The onecore variant is never used. The copy under
    debug_nonredist is the fallback: Visual Studio Build Tools may ship no other one (the
    runners used here have only that), and Microsoft does not allow redistributing it.
    """
    found = sorted(redist.rglob("libomp140.x86_64.dll"))
    release, debug = [], []
    for path in found:
        parts = {part.lower() for part in path.relative_to(redist).parts}
        in_openmp_dir = path.parent.name.lower().endswith(".openmp.llvm") and (
            path.parent.parent.name.lower() == "x64"
        )
        if not in_openmp_dir or "onecore" in parts:
            continue
        (debug if "debug_nonredist" in parts else release).append(path)
    if release:
        return release[0], True
    if debug:
        return debug[0], False
    listing = "\n  ".join(str(path) for path in found) or "(none)"
    raise RuntimeError(
        f"no x64 libomp140.x86_64.dll (release or debug_nonredist) under {redist}. "
        f"Found:\n  {listing}"
    )


def copy_runtime_dlls(source_dir):
    lib = source_dir / "torch" / "lib"
    # OpenMP: torch_cpu.dll needs it. MSVC's copy is used because MSVC is active.
    redist = os.environ.get("VCToolsRedistDir", "")
    if not redist:
        raise RuntimeError(
            "VCToolsRedistDir is not set: run from an activated Visual Studio environment"
        )
    omp, is_release = find_libomp(Path(redist))
    if not is_release:
        # GitHub shows ::warning:: lines as an annotation on the run.
        print(
            "::warning::libomp140.x86_64.dll comes from debug_nonredist: this Visual Studio "
            "has no release copy. Microsoft does not allow redistributing it, so the wheel is "
            "for CI testing only and must not be published."
        )
    copy_dll(omp, lib, "libomp")
    # libuv: needed at run time by torch.distributed (Gloo). Optional.
    libuv_root = os.environ.get("libuv_ROOT", "")
    if libuv_root:
        uv = Path(libuv_root) / "bin" / "uv.dll"
        if not uv.exists():
            raise RuntimeError(f"libuv_ROOT is set but {uv} does not exist")
        copy_dll(uv, lib, "libuv")


class _MemoryStatus(ctypes.Structure):
    """Windows MEMORYSTATUSEX, filled by GlobalMemoryStatusEx."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_status_gb():
    """Returns (ram_used, ram_total, commit_used, commit_limit) in GB."""
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    gb = 1024**3
    return (
        (status.ullTotalPhys - status.ullAvailPhys) / gb,
        status.ullTotalPhys / gb,
        (status.ullTotalPageFile - status.ullAvailPageFile) / gb,
        status.ullTotalPageFile / gb,
    )


class _FileTime(ctypes.Structure):
    """Windows FILETIME: a 64-bit count of 100 ns units in two halves."""

    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

    def value(self):
        return (self.dwHighDateTime << 32) | self.dwLowDateTime


def cpu_times():
    """Returns (idle, busy) CPU time of the whole machine since boot, in 100 ns units."""
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        raise OSError("GetSystemTimes failed")
    # the kernel time includes the idle time
    return idle.value(), kernel.value() + user.value() - idle.value()


def uptime_minutes():
    """Minutes since the machine was booted."""
    get_tick_count = ctypes.windll.kernel32.GetTickCount64
    get_tick_count.restype = ctypes.c_ulonglong
    return get_tick_count() / 60000


def github_reachable(timeout=3):
    """Whether a TCP connection to api.github.com:443 works (the runner needs it to report)."""
    try:
        with socket.create_connection(("api.github.com", 443), timeout=timeout):
            return "ok"
    except OSError as exc:
        return f"FAILED ({type(exc).__name__}: {exc})"


# Warnings, errors, Windows Update events and shutdown/restart reasons (event 1074) of the System log.
SYSTEM_EVENTS_QUERY = (
    "*[System[(Level=1 or Level=2 or Level=3 or EventID=1074 or "
    "Provider[@Name='Microsoft-Windows-WindowsUpdateClient']) and "
    "TimeCreated[timediff(@SystemTime) <= {milliseconds}]]]"
)


def recent_system_events(seconds, limit=8):
    """Returns one line per recent System log event of interest, newest first."""
    result = subprocess.run(
        [
            "wevtutil",
            "qe",
            "System",
            "/q:" + SYSTEM_EVENTS_QUERY.format(milliseconds=int(seconds * 1000)),
            f"/c:{limit}",
            "/rd:true",
            "/f:text",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise OSError(
            f"wevtutil failed: {result.stdout.strip()} {result.stderr.strip()}"
        )
    lines = []
    for block in result.stdout.split("Event[")[1:]:
        fields = {}
        description = ""
        text = block.splitlines()
        for i, line in enumerate(text):
            key, _, value = line.strip().partition(":")
            if key in ("Source", "Event ID", "Date", "Level"):
                fields[key] = value.strip()
            elif key == "Description":
                description = next((t.strip() for t in text[i + 1 :] if t.strip()), "")
                break
        lines.append(
            f"{fields.get('Date', '?')[11:19]}Z {fields.get('Level', '?')} "
            f"{fields.get('Source', '?')} id={fields.get('Event ID', '?')}: {description[:200]}"
        )
    return lines


def machine_details_lines():
    """What identifies the machine and its state, printed once when the heartbeat starts."""
    uptime = uptime_minutes()
    booted = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(time.time() - uptime * 60))
    lines = [
        f"machine {platform.node()} | {platform.platform()} | {os.cpu_count()} logical CPUs | "
        f"booted {booted} ({uptime:.1f} min ago)"
    ]
    # the license state, because an expired license has shut runner VMs down before
    try:
        slmgr = Path(os.environ.get("windir", r"C:\Windows")) / "System32" / "slmgr.vbs"
        result = subprocess.run(
            ["cscript", "//nologo", str(slmgr), "/xpr"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        text = [t.strip() for t in result.stdout.splitlines() if t.strip()]
        lines.append(f"license: {text[-1] if text else 'no output'}")
    except Exception as exc:  # never let monitoring break the build
        lines.append(f"license: could not be read ({exc})")
    return lines


def cpu_use(state):
    """CPU use since the previous heartbeat (the first heartbeat has nothing to compare with)."""
    idle, busy = cpu_times()
    previous = state.get("cpu")
    state["cpu"] = (idle, busy)
    if previous and (idle - previous[0]) + (busy - previous[1]) > 0:
        return f"{100 * (busy - previous[1]) / ((idle - previous[0]) + (busy - previous[1])):.0f}%"
    return "n/a"


def diagnostic_fields(state):
    """The CPU, uptime and network fields of a heartbeat line. Each one falls back to n/a when it
    cannot be read, so a failing diagnostic never drops the memory and disk numbers of the line.
    """
    fields = []
    for label, read in (
        ("CPU", lambda: cpu_use(state)),
        ("uptime", lambda: f"{uptime_minutes():.1f} min"),
        ("github.com:443", github_reachable),
    ):
        try:
            value = read()
        except Exception as exc:  # never let monitoring break the build
            value = f"n/a ({type(exc).__name__})"
        fields.append(f"{label} {value}")
    return " | ".join(fields)


def heartbeat_line(started, disk_path, peak, state=None):
    state = {} if state is None else state
    ram_used, ram_total, commit_used, commit_limit = memory_status_gb()
    free_disk = shutil.disk_usage(disk_path).free / 1024**3
    peak["ram_used"] = max(peak.get("ram_used", 0.0), ram_used)
    peak["commit_used"] = max(peak.get("commit_used", 0.0), commit_used)
    peak["min_free_disk"] = min(peak.get("min_free_disk", free_disk), free_disk)
    minutes = (time.time() - started) / 60
    return (
        f"[heartbeat {time.strftime('%H:%M:%SZ', time.gmtime())}] build {minutes:.1f} min | "
        f"RAM used {ram_used:.1f}/{ram_total:.1f} GB | "
        f"commit {commit_used:.1f}/{commit_limit:.1f} GB | "
        f"{os.path.splitdrive(str(disk_path))[0] or 'disk'} free {free_disk:.1f} GB | "
        f"{diagnostic_fields(state)}"
    )


def start_heartbeat(interval, disk_path):
    """Prints the state of the machine into the build output every `interval` seconds.

    A line has the memory, commit charge, free disk, CPU use, uptime and whether github.com
    can be reached. At the start it also prints the machine and license details, and every
    EVENTS_INTERVAL seconds the new warnings, errors, Windows Update and restart events of the
    System log. Because the lines are part of the build's own log, they reach the CI log live, so
    the last numbers are available even if the machine dies during the build (for example when
    Windows Update restarts it).
    Returns (stop_event, thread, peak) where peak collects the maximum values seen."""
    stop = threading.Event()
    peak = {}
    state = {}
    started = time.time()
    events_interval = 300

    def guarded(what, function):
        try:
            return function()
        except Exception as exc:  # never let monitoring break the build
            print(f"[heartbeat] could not read {what}: {exc}", flush=True)
            return []

    def emit():
        lines = guarded(
            "memory and disk", lambda: [heartbeat_line(started, disk_path, peak, state)]
        )
        for line in lines:
            print(line, flush=True)
        if time.time() - state.get("events_at", 0) >= events_interval:
            since = events_interval if "events_at" in state else 3600
            state["events_at"] = time.time()
            for line in guarded(
                "the System event log", lambda: recent_system_events(since)
            ):
                print(f"[heartbeat]   event {line}", flush=True)

    def loop():
        for line in guarded("the machine details", machine_details_lines):
            print(f"[heartbeat] {line}", flush=True)
        emit()
        while not stop.wait(interval):
            emit()

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return stop, thread, peak


def find_wheel(dist_dir):
    wheels = sorted(dist_dir.glob("torch-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(
            f"expected exactly one torch wheel in {dist_dir}, found {len(wheels)}"
        )
    return wheels[0]


def main():
    global DRY_RUN
    args = parse_args()
    DRY_RUN = args.dry_run
    if platform.system() != "Windows":
        sys.exit("This script is for Windows.")
    source_dir = args.source_dir.resolve()
    if not (source_dir / "version.txt").exists():
        sys.exit(f"{source_dir} does not look like a PyTorch checkout (no version.txt)")
    print(f"Python {sys.version.split()[0]}  source={source_dir}  dry_run={DRY_RUN}")

    install_rocm(args)

    sdk_version = rocm_sdk("version")
    rocm_cmake = Path(rocm_sdk("path", "--cmake"))
    rocm_bin = Path(rocm_sdk("path", "--bin"))
    rocm_root = Path(rocm_sdk("path", "--root"))
    print(
        f"rocm_sdk {sdk_version}\n  root  {rocm_root}\n  bin   {rocm_bin}\n  cmake {rocm_cmake}"
    )

    if not args.skip_hipify:
        run(
            [sys.executable, source_dir / "tools" / "amd_build" / "build_amd.py"],
            cwd=source_dir,
        )

    version = compute_version(source_dir, sdk_version)
    print(f"PYTORCH_BUILD_VERSION = {version}")
    env = build_env(args, rocm_root, rocm_bin, rocm_cmake, version, sdk_version)

    write_rocm_init(source_dir, sdk_version)
    if DRY_RUN and not os.environ.get("VCToolsRedistDir"):
        print("--- (dry run) VCToolsRedistDir not set; skipping the DLL copy check")
    else:
        copy_runtime_dlls(source_dir)

    py = sys.executable
    run([py, "-m", "pip", "uninstall", "torch", "-y"], cwd=tempfile.gettempdir())
    run(
        [py, "-m", "pip", "install", "-r", source_dir / "requirements.txt"],
        cwd=source_dir,
    )
    # CMAKE_REQUIREMENT goes in the same command as requirements-build.txt, so that pip picks one CMake
    # that satisfies both, and downgrades a newer one that is already installed.
    backend = [py, "-m", "pip", "install", "build", CMAKE_REQUIREMENT]
    if (source_dir / "requirements-build.txt").exists():
        backend += ["-r", source_dir / "requirements-build.txt"]
    run(backend, cwd=source_dir)
    # ninja 1.13.0 has a link.exe response-file bug on Windows (ninja-build/ninja#2616).
    run([py, "-m", "pip", "install", "ninja>=1.13.2"], cwd=source_dir)

    dist = source_dir / "dist"
    if not DRY_RUN:
        shutil.rmtree(dist, ignore_errors=True)
        if args.clean:
            shutil.rmtree(source_dir / "build", ignore_errors=True)
    print("+++ Building PyTorch")
    stop = thread = peak = None
    if not DRY_RUN and args.heartbeat_seconds > 0:
        stop, thread, peak = start_heartbeat(args.heartbeat_seconds, source_dir)
    try:
        run([py, "-m", "build", "--wheel", "--no-isolation"], cwd=source_dir, env=env)
    finally:
        if stop is not None:
            stop.set()
            thread.join(timeout=5)
            print(
                f"[heartbeat] peak RAM used {peak.get('ram_used', 0):.1f} GB, "
                f"peak commit {peak.get('commit_used', 0):.1f} GB, "
                f"minimum free disk {peak.get('min_free_disk', 0):.1f} GB",
                flush=True,
            )
    if DRY_RUN:
        print("--- dry run finished: nothing was built")
        return

    wheel = find_wheel(dist)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(wheel, args.output_dir)
    print(f"Wheel: {wheel.name} ({wheel.stat().st_size} bytes) -> {args.output_dir}")

    run([py, "-m", "pip", "install", wheel], cwd=tempfile.gettempdir())
    # Import check. torch.cuda.is_available() is False on a machine without a GPU,
    # which is fine; the import itself must work.
    check = "import torch; print(torch.__version__); print('hip', torch.version.hip); print('available', torch.cuda.is_available())"
    result = subprocess.run(
        [py, "-c", check], cwd=tempfile.gettempdir(), capture_output=True, text=True
    )
    print(result.stdout + result.stderr)
    if result.returncode != 0:
        sys.exit("import check of the built torch failed")


if __name__ == "__main__":
    main()
