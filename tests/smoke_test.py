#!/usr/bin/env python3
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile


ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_PY = ROOT / "install.py"
INSTALL_SH = ROOT / "install.sh"
INSTALL_PS1 = ROOT / "install.ps1"
STATUSLINE_PY = ROOT / "statusline.py"
STATUSLINE_SH = ROOT / "statusline.sh"
STATUSLINE_CMD = ROOT / "statusline.cmd"


def _load_install():
    # Reuse install.py's own path normalisation so the mirrored probe below
    # cannot drift from the real gate.
    import importlib.util

    spec = importlib.util.spec_from_file_location("_install_under_test", INSTALL_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bash_launcher_expected(install_dir) -> bool:
    # Ask install.py itself which launcher form it will write for this host, so
    # the end-to-end assertions cannot drift from the real gate. Whether that
    # gate is correct is pinned separately, by
    # test_bash_probe_consults_the_installed_script.
    return _load_install()._use_bash_launcher(pathlib.Path(install_dir))


def run(command, stdin_text="", extra_env=None):
    env = os.environ.copy()
    # Strip inherited CQB_* config so the suite is hermetic regardless of the
    # developer's shell. A personal CQB_REMAINING=0 / CQB_CONTEXT_SIZE=1 must
    # not change what the default-mode assertions see. Tests opt back into
    # specific settings via the explicit defaults below and extra_env.
    for key in [k for k in env if k.startswith("CQB_")]:
        del env[key]
    # COLUMNS feeds MAX_WIDTH the same way CQB_MAX_WIDTH does, so a developer
    # shell that exports it would otherwise re-render every default-mode
    # assertion at the terminal's width. Tests that care pass it explicitly.
    env.pop("COLUMNS", None)
    env["CQB_TOKENS"] = "0"
    env["CQB_RESET"] = "0"
    env["CQB_DURATION"] = "0"
    env["CQB_BRANCH"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        command,
        input=stdin_text,
        text=True,
        capture_output=True,
        cwd=ROOT,
        env=env,
        timeout=20,
        encoding="utf-8",
    )
    return proc


def assert_ok(proc, label):
    if proc.returncode != 0:
        raise AssertionError(
            f"{label} failed\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )


def assert_contains(text, expected, label):
    if expected not in text:
        raise AssertionError(f"{label} missing {expected!r}\noutput:\n{text}")


def smoke_statusline_py():
    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
        "workspace": {"project_dir": str(ROOT)},
    }
    proc = run([sys.executable, str(STATUSLINE_PY)], json.dumps(payload))
    assert_ok(proc, "statusline.py")
    assert_contains(proc.stdout, "Opus", "statusline.py")
    assert_contains(proc.stdout, "75%", "statusline.py")


def smoke_max_width_invalid():
    import time

    # A non-numeric, empty, or non-positive CQB_MAX_WIDTH must fall back to the
    # default width of 80 and still render, not crash (ValueError) or blank the
    # line (a width <= 0 drops every segment in the overflow loop). "foo"/""
    # exercise the except branch; "0" and "-5" exercise the non-positive clamp --
    # a distinct path because int("0") and int("-5") succeed without raising.
    #
    # Asserting only that the output renders would not pin the fallback: it would
    # pass for any width at or above the natural line length. So the oracle is
    # differential -- the payload and env below make line 2 overflow 80 columns,
    # so width 80 drops the token and cost segments while width 200 keeps them.
    # Each invalid value must then match the explicit-80 run byte for byte AND
    # differ from the explicit-200 run.
    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 1234567,
            "total_output_tokens": 987654,
        },
        "cost": {"total_cost_usd": 123.45, "total_duration_ms": 300000},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "max-width-cache.json")
        pathlib.Path(cache_file).write_text(
            json.dumps({
                "five_hour_used": 85,
                "seven_day_used": 40,
                "five_hour_reset_min": 120,
                "seven_day_reset_min": 4320,
                "fetched_at": time.time(),
            }),
            encoding="utf-8",
        )
        # Every optional segment on, so line 2 is long enough for the width to matter.
        wide_env = {
            "CQB_CACHE_PATH": cache_file,
            "CQB_TOKENS": "1",
            "CQB_RESET": "1",
            "CQB_DURATION": "1",
            "CQB_CONTEXT_SIZE": "1",
            "CQB_COST": "1",
            "CQB_PACE": "1",
        }

        def render(width):
            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                stdin,
                extra_env={**wide_env, "CQB_MAX_WIDTH": width},
            )
            assert_ok(proc, f"statusline.py CQB_MAX_WIDTH={width!r}")
            return proc.stdout

        at_80 = render("80")
        at_200 = render("200")
        # Guard the oracle itself: if these ever stop differing, the comparisons
        # below become vacuous and would silently stop testing anything.
        if at_80 == at_200:
            raise AssertionError(
                "max-width oracle is vacuous: width 80 and width 200 render "
                f"identically, so the fallback cannot be pinned\noutput:\n{at_80}"
            )

        for bad in ("foo", "", "0", "-5"):
            out = render(bad)
            label = f"statusline.py CQB_MAX_WIDTH={bad!r}"
            assert_contains(out, "Opus", label)
            assert_contains(out, "75%", label)
            if out != at_80:
                raise AssertionError(
                    f"{label} did not fall back to width 80\n"
                    f"got:\n{out}\nexpected (CQB_MAX_WIDTH=80):\n{at_80}"
                )
            if out == at_200:
                raise AssertionError(
                    f"{label} fell back to an unbounded width, not 80\noutput:\n{out}"
                )


def smoke_empty_stdin():
    proc = run([sys.executable, str(STATUSLINE_PY)], "")
    assert_ok(proc, "statusline.py empty stdin")
    if proc.stdout.strip() != "Claude":
        raise AssertionError(f"unexpected empty-stdin output:\n{proc.stdout}")


def smoke_unix_launcher():
    if os.name == "nt":
        return
    bash = shutil_which("bash")
    if not bash:
        raise AssertionError("bash not found")
    proc = run([bash, str(STATUSLINE_SH)], "")
    assert_ok(proc, "statusline.sh")
    if proc.stdout.strip() != "Claude":
        raise AssertionError(f"unexpected statusline.sh output:\n{proc.stdout}")


def smoke_windows_launcher():
    if os.name != "nt":
        return
    proc = run(["cmd", "/c", str(STATUSLINE_CMD)], "")
    assert_ok(proc, "statusline.cmd")
    if proc.stdout.strip() != "Claude":
        raise AssertionError(f"unexpected statusline.cmd output:\n{proc.stdout}")


def shutil_which(name):
    import shutil
    return shutil.which(name)


def smoke_installer():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        install_dir = tmp_path / "install-target"
        settings_path = tmp_path / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps({"theme": "dark", "statusLine": {"command": "old-command"}}, indent=2)
            + "\n",
            encoding="utf-8",
        )

        proc = subprocess.run(
            [
                sys.executable,
                str(INSTALL_PY),
                "--source-dir",
                str(ROOT),
                "--install-dir",
                str(install_dir),
                "--settings-path",
                str(settings_path),
            ],
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=30,
        )
        assert_ok(proc, "install.py")

        for filename in ("statusline.py", "statusline.sh", "statusline.cmd"):
            if not (install_dir / filename).exists():
                raise AssertionError(f"install.py did not copy {filename}")

        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        if settings.get("theme") != "dark":
            raise AssertionError("install.py did not preserve existing settings")

        command = settings.get("statusLine", {}).get("command", "")
        # On Windows the installer prefers the bash-form launcher when a
        # working bash is present (probed at install time) and falls back to
        # a direct `python.exe statusline.py` command otherwise. Use the
        # same helper install.py uses so CI runners where `bash` on PATH is
        # a broken WSL stub expect the python fallback.
        expected_fragment = "statusline.sh" if _bash_launcher_expected(install_dir) else "statusline.py"
        if expected_fragment not in command:
            raise AssertionError(f"unexpected installed command: {command}")
        if os.name == "nt" and "\\" in command:
            raise AssertionError(
                f"Windows command must use forward slashes (Claude Code "
                f"parses statusLine bash-style and eats backslashes): {command}"
            )

        backup_path = settings_path.with_suffix(".json.bak")
        if not backup_path.exists():
            raise AssertionError("install.py did not create a settings backup")


def smoke_unix_install_wrapper():
    if os.name == "nt":
        return

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        install_dir = tmp_path / "install-target"
        settings_path = tmp_path / "settings.json"
        proc = subprocess.run(
            [
                "bash",
                str(INSTALL_SH),
                "--skip-verify",
                "--install-dir",
                str(install_dir),
                "--settings-path",
                str(settings_path),
            ],
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=30,
        )
        assert_ok(proc, "install.sh")

        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        command = settings.get("statusLine", {}).get("command", "")
        if "statusline.sh" not in command:
            raise AssertionError(f"unexpected install.sh command: {command}")


def smoke_windows_install_wrapper():
    if os.name != "nt":
        return

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        install_dir = tmp_path / "install-target"
        settings_path = tmp_path / "settings.json"
        proc = subprocess.run(
            [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(INSTALL_PS1),
                "-SkipVerify",
                "-InstallDir",
                str(install_dir),
                "-SettingsPath",
                str(settings_path),
            ],
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=30,
        )
        assert_ok(proc, "install.ps1")

        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        command = settings.get("statusLine", {}).get("command", "")
        expected_fragment = "statusline.sh" if _bash_launcher_expected(install_dir) else "statusline.py"
        if expected_fragment not in command:
            raise AssertionError(f"unexpected install.ps1 command: {command}")


def smoke_windows_install_pipe():
    # Regression: piped `irm install.ps1 | iex` invocation.
    # When the installer is piped through Invoke-Expression it has no associated
    # script file, so $MyInvocation.MyCommand.Path is unset. Splitting that path
    # used to throw "Cannot bind argument to parameter 'Path' ..." before any
    # work could happen. We pipe a Get-Content-loaded copy through
    # Invoke-Expression to reproduce that context, stub Invoke-WebRequest so the
    # check stays offline, and assert the null-path error never reappears.
    if os.name != "nt":
        return

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".ps1", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(INSTALL_PS1.read_text(encoding="utf-8"))
        script_copy = tmp.name

    try:
        # Escape single quotes for embedding in a PS single-quoted literal.
        script_copy_ps = script_copy.replace("'", "''")
        # install.ps1 sets $ErrorActionPreference = 'Stop' at the top, so the
        # stub throw (and any other terminating error inside the script) is a
        # terminating error from PowerShell's perspective. Wrap the iex in
        # try/catch so we can capture the failure mode for assertion.
        ps_command = (
            "function Invoke-WebRequest { throw 'stubbed for tests' }; "
            f"$s = Get-Content -Raw -LiteralPath '{script_copy_ps}'; "
            "try { $s | Invoke-Expression } "
            "catch { [Console]::Error.WriteLine($_.Exception.Message) }"
        )
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                ps_command,
            ],
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=60,
        )

        combined = (proc.stdout or "") + (proc.stderr or "")
        if "Cannot bind argument to parameter 'Path'" in combined:
            raise AssertionError(
                "piped install.ps1 regressed to null-path error\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
    finally:
        try:
            os.unlink(script_copy)
        except OSError:
            pass


def _run_piped_installer(shell, download_stub, after):
    # A sandboxed USERPROFILE keeps the default install away from the real ~/.claude.
    with tempfile.TemporaryDirectory() as tmp:
        script = str(INSTALL_PS1).replace("'", "''")
        env = {**os.environ, "USERPROFILE": tmp, "HOME": tmp}
        return subprocess.run(
            [
                shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"function Invoke-WebRequest {{ param($Uri, $OutFile) {download_stub} }}; "
                f"$s = Get-Content -Raw -LiteralPath '{script}'; {after}",
            ],
            text=True,
            capture_output=True,
            cwd=tmp,
            env=env,
            timeout=60,
        )


def test_piped_install_keeps_the_window_open():
    if os.name != "nt":
        return

    root = str(ROOT).replace("'", "''")
    stub = f"Copy-Item -LiteralPath (Join-Path '{root}' ($Uri -split '/')[-1]) $OutFile"
    for shell in filter(shutil.which, ("powershell", "pwsh")):
        proc = _run_piped_installer(
            shell, stub, "$s | Invoke-Expression; \"still open, EAP=$ErrorActionPreference\""
        )
        assert_ok(proc, f"piped install.ps1 on {shell}")
        assert_contains(proc.stdout, "Next step: restart Claude Code.", f"{shell} success message")
        assert_contains(proc.stdout, "still open, EAP=Continue", f"{shell} session after install")


def test_piped_install_reports_failure():
    if os.name != "nt":
        return

    stubs = {
        "installer exits 1": "Set-Content -LiteralPath $OutFile 'raise SystemExit(1)'",
        "download fails": "throw 'simulated 404'",
    }
    for shell in filter(shutil.which, ("powershell", "pwsh")):
        for label, stub in stubs.items():
            proc = _run_piped_installer(
                shell, stub, "try { $s | Invoke-Expression } catch { \"still open: $_\" }"
            )
            assert_contains(proc.stdout, "still open: Install failed", f"{shell}, {label}")

            proc = _run_piped_installer(shell, stub, "$s | Invoke-Expression")
            if proc.returncode == 0:
                raise AssertionError(f"{shell}, {label}: failed install exited 0")


def smoke_build_status_command():
    # build_status_command picks the form written into settings.json:
    #   - posix: always `bash <shell-quoted-path-to-statusline.sh>`
    #   - nt + working bash on PATH: `bash "<install_dir-with-forward-slashes>/statusline.sh"`
    #     (works under cmd, PowerShell, and bash; needed for hosts where
    #     Claude Code spawns statusLine through a bash shell that does not
    #     recognise `.cmd`)
    #   - nt + no usable bash: `<sys.executable> <install_dir>/statusline.py`
    #     with both paths forced to forward slashes. The bare `.cmd` form is
    #     never written on Windows because Claude Code's statusLine spawn
    #     can't execute `.cmd` files (its tokeniser parses the command
    #     bash-style: backslashes are eaten as escapes and `.cmd` is not a
    #     PE binary).
    import importlib.util
    from types import SimpleNamespace
    from unittest import mock

    spec = importlib.util.spec_from_file_location("_install_under_test", INSTALL_PY)
    install_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install_mod)

    # PureWindowsPath str() produces backslashes, so the nt branch genuinely
    # exercises (and the assertion can detect) the forward-slash normalization.
    nt_install_dir = pathlib.PureWindowsPath(
        r"C:\Users\test\.claude\plugins\claude-usage-monitor"
    )
    posix_install_dir = pathlib.PurePosixPath(
        "/home/test/.claude/plugins/claude-usage-monitor"
    )

    bash_present = lambda name: r"C:\Program Files\Git\bin\bash.exe" if name == "bash" else None
    bash_absent = lambda name: None
    probe_ok = lambda *a, **k: SimpleNamespace(returncode=0)
    probe_fail = lambda *a, **k: SimpleNamespace(returncode=1)
    probe_raises_oserror = lambda *a, **k: (_ for _ in ()).throw(OSError("simulated spawn failure"))
    # Per-user Python install path with no spaces — matches the layout
    # install.py picks up via sys.executable on a typical Windows host.
    fake_python = r"C:\Users\test\AppData\Local\Programs\Python\Python313\python.exe"

    # nt + working bash -> bash form, forward slashes, double-quoted.
    with mock.patch.object(install_mod, "os", SimpleNamespace(name="nt")), \
         mock.patch.object(install_mod.shutil, "which", bash_present), \
         mock.patch.object(install_mod.subprocess, "run", probe_ok):
        cmd = install_mod.build_status_command(nt_install_dir)
        if not cmd.startswith('bash "') or not cmd.endswith('/statusline.sh"'):
            raise AssertionError(f"nt+bash should produce bash-form, got: {cmd}")
        if "\\" in cmd:
            raise AssertionError(f"nt+bash command should use forward slashes, got: {cmd}")

    # nt + bash on PATH but probe fails (e.g. WSL stub without a distro)
    # -> treat as no usable bash and fall back to direct python invocation.
    with mock.patch.object(install_mod, "os", SimpleNamespace(name="nt")), \
         mock.patch.object(install_mod.shutil, "which", bash_present), \
         mock.patch.object(install_mod.subprocess, "run", probe_fail), \
         mock.patch.object(install_mod.sys, "executable", fake_python):
        cmd = install_mod.build_status_command(nt_install_dir)
        if "statusline.py" not in cmd:
            raise AssertionError(f"nt+broken-bash should fall back to python form, got: {cmd}")
        if "python.exe" not in cmd:
            raise AssertionError(f"nt fallback should invoke python.exe directly, got: {cmd}")
        if "-X utf8" not in cmd:
            raise AssertionError(f"nt fallback should enable Python UTF-8 mode, got: {cmd}")
        if "\\" in cmd:
            raise AssertionError(f"nt fallback should use forward slashes, got: {cmd}")
        if "statusline.cmd" in cmd:
            raise AssertionError(f"nt fallback must not reference statusline.cmd, got: {cmd}")

        # build_verify_command shares _windows_python_command, so the verify
        # form must carry the same py / forward-slash / -X utf8 / no-.cmd shape.
        vcmd = install_mod.build_verify_command(nt_install_dir)
        if "statusline.py" not in vcmd or "-X utf8" not in vcmd:
            raise AssertionError(f"nt verify command should use the python+utf8 form, got: {vcmd}")
        if "type nul" not in vcmd:
            raise AssertionError(f"nt verify command should pipe empty stdin via type nul, got: {vcmd}")
        if "\\" in vcmd or "statusline.cmd" in vcmd:
            raise AssertionError(f"nt verify command should be forward-slash python form, got: {vcmd}")

    # nt + probe raises OSError -> treat as no usable bash, python fallback.
    with mock.patch.object(install_mod, "os", SimpleNamespace(name="nt")), \
         mock.patch.object(install_mod.shutil, "which", bash_present), \
         mock.patch.object(install_mod.subprocess, "run", probe_raises_oserror), \
         mock.patch.object(install_mod.sys, "executable", fake_python):
        cmd = install_mod.build_status_command(nt_install_dir)
        if "statusline.py" not in cmd:
            raise AssertionError(f"nt+probe-raises should fall back to python form, got: {cmd}")
        if "\\" in cmd:
            raise AssertionError(f"nt+probe-raises should use forward slashes, got: {cmd}")

    # nt without bash -> python fallback (probe not reached).
    with mock.patch.object(install_mod, "os", SimpleNamespace(name="nt")), \
         mock.patch.object(install_mod.shutil, "which", bash_absent), \
         mock.patch.object(install_mod.sys, "executable", fake_python):
        cmd = install_mod.build_status_command(nt_install_dir)
        if "statusline.py" not in cmd:
            raise AssertionError(f"nt without bash should use python fallback, got: {cmd}")
        if cmd.startswith("bash"):
            raise AssertionError(f"nt without bash should not invoke bash, got: {cmd}")
        if "\\" in cmd:
            raise AssertionError(f"nt without bash should use forward slashes, got: {cmd}")

    # posix -> always bash form (shlex.quote, never depends on which() or probe).
    with mock.patch.object(install_mod, "os", SimpleNamespace(name="posix")), \
         mock.patch.object(install_mod.shutil, "which", bash_absent):
        cmd = install_mod.build_status_command(posix_install_dir)
        if not cmd.startswith("bash "):
            raise AssertionError(f"posix should always use bash form, got: {cmd}")
        if "statusline.sh" not in cmd:
            raise AssertionError(f"posix command should reference statusline.sh, got: {cmd}")


def smoke_windows_python_command_unsafe_path_guard():
    # _windows_python_command must refuse to emit a command when sys.executable
    # or the install dir contains a space or any other shell metacharacter.
    # Claude Code's bash-style statusLine tokeniser would not parse the
    # unquoted path literally and would leave the statusline blank -- the exact
    # failure mode this fallback exists to fix.
    import importlib.util
    from unittest import mock

    spec = importlib.util.spec_from_file_location("_install_under_test", INSTALL_PY)
    install_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install_mod)

    fine_install_dir = pathlib.PureWindowsPath(
        r"C:\Users\test\.claude\plugins\claude-usage-monitor"
    )
    fine_python = r"C:\Users\test\AppData\Local\Programs\Python\Python313\python.exe"

    # All-users Python (space), an apostrophe profile name, and a control
    # character like `&` in a custom install dir are realistic ways the guard
    # trips. The allowlist rejects any ASCII char outside letters, digits, and
    # / : . _ - so it cannot silently pass a new metacharacter.
    spaced_install_dir = pathlib.PureWindowsPath(
        r"C:\Users\Test User\.claude\plugins\claude-usage-monitor"
    )
    quoted_install_dir = pathlib.PureWindowsPath(
        r"C:\Users\O'Connor\.claude\plugins\claude-usage-monitor"
    )
    ampersand_install_dir = pathlib.PureWindowsPath(
        r"C:\Tools\R&D\claude-usage-monitor"
    )
    spaced_python = r"C:\Program Files\Python313\python.exe"

    # (label, python path, install dir, which input carries the bad char) ->
    # each must raise SystemExit and name the offending path so the user can
    # see what to fix.
    unsafe_cases = [
        ("spaced sys.executable", spaced_python, fine_install_dir, "py"),
        ("spaced install dir", fine_python, spaced_install_dir, "dir"),
        ("apostrophe in install dir", fine_python, quoted_install_dir, "dir"),
        ("ampersand in install dir", fine_python, ampersand_install_dir, "dir"),
    ]
    for label, py_path, inst_dir, offender in unsafe_cases:
        with mock.patch.object(install_mod.sys, "executable", py_path):
            try:
                install_mod._windows_python_command(inst_dir)
            except SystemExit as exc:
                message = str(exc)
                # Assert the specific offending path is named, not just either
                # path: the message always prints both python and script, so a
                # weaker "either appears" check could miss a dropped offender.
                expected = (py_path if offender == "py" else str(inst_dir)).replace("\\", "/")
                if expected not in message:
                    raise AssertionError(
                        f"{label}: guard message should name the offending path "
                        f"{expected!r}, got: {message}"
                    )
            else:
                raise AssertionError(f"{label}: should raise SystemExit")

    # Sanity: clean paths still produce a usable forward-slash command.
    with mock.patch.object(install_mod.sys, "executable", fine_python):
        cmd = install_mod._windows_python_command(fine_install_dir)
        if "python.exe" not in cmd or "statusline.py" not in cmd:
            raise AssertionError(
                f"clean paths should produce python command, got: {cmd}"
            )
        if "\\" in cmd:
            raise AssertionError(
                f"clean command should use forward slashes, got: {cmd}"
            )

    # Non-ASCII paths are allowed: the bash-style tokeniser treats them
    # literally and -X utf8 decodes them, so the guard must not reject them.
    accented_install_dir = pathlib.PureWindowsPath(
        "C:\\Users\\José\\.claude\\plugins\\claude-usage-monitor"
    )
    with mock.patch.object(install_mod.sys, "executable", fine_python):
        cmd = install_mod._windows_python_command(accented_install_dir)
        if "statusline.py" not in cmd or "-X utf8" not in cmd:
            raise AssertionError(
                f"non-ASCII path should still emit the python command, got: {cmd}"
            )


def smoke_bar_toggle():
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        cache_data = json.dumps({
            "five_hour_used": 30,
            "seven_day_used": 50,
            "five_hour_reset_min": 120,
            "seven_day_reset_min": 4320,
            "extra_enabled": False,
            "extra_used": 0,
            "extra_limit": 0,
            "fetched_at": _time.time(),
        })
        pathlib.Path(cache_file).write_text(cache_data, encoding="utf-8")

        cache_env = {"CQB_CACHE_PATH": cache_file}

        # Bar on by default: should have bar chars for context + 5h + 7d
        proc = run([sys.executable, str(STATUSLINE_PY)], stdin, extra_env=cache_env)
        assert_ok(proc, "bar on (default)")
        clean = ansi_re.sub("", proc.stdout)
        bar_on_count = clean.count("\u25b0") + clean.count("\u25b1")

        # Bar off: should have fewer bar chars (only context gauge)
        proc = run([sys.executable, str(STATUSLINE_PY)], stdin, extra_env={**cache_env, "CQB_BAR": "0"})
        assert_ok(proc, "bar off")
        clean = ansi_re.sub("", proc.stdout)
        bar_off_count = clean.count("\u25b0") + clean.count("\u25b1")

        if bar_on_count <= bar_off_count:
            raise AssertionError(
                f"default bar should have more chars: on={bar_on_count}, off={bar_off_count}"
            )


def smoke_remaining_toggle():
    # CQB_REMAINING must flip every gauge -- including the context gauge --
    # between remaining % (default fuel gauge) and used %. Two invariants:
    #   1. Displayed value: each gauge shows remaining % by default and used %
    #      when CQB_REMAINING=0. Regression: the context gauge used to ignore
    #      the toggle and always count down while the 5h/7d quotas switched.
    #   2. Color: each gauge is colored by how much is USED (green <70, yellow
    #      70-89, red >=90), regardless of which number is displayed. Flipping
    #      the toggle changes the number and the bar fill direction but must not
    #      change a gauge's color. A gauge colored off its displayed value would
    #      flip color with the toggle, and is caught here.
    import re
    import time as _time

    # ANSI codes emitted by statusline.py's color_pct().
    GREEN, YELLOW, RED = "\033[32m", "\033[33m", "\033[31m"
    NAME = {GREEN: "green", YELLOW: "yellow", RED: "red"}

    # Used % chosen so the gauges span all three color bands AND each gauge's
    # used band differs from its remaining band -- so a color keyed off the
    # displayed (remaining) value would land in the wrong band and trip a check.
    CTX_USED = 25  # green;  remaining 75 would read yellow if mis-keyed
    H5_USED = 75   # yellow; remaining 25 would read green if mis-keyed
    D7_USED = 95   # red;    remaining 5  would read green if mis-keyed

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": CTX_USED,
            "context_window_size": 200000,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    def segments(stdout):
        # Line 2 is "context │ 5h │ 7d"; run() disables tokens/reset/duration/
        # branch, so these are the only three segments. ANSI is kept so each
        # segment's color can be read.
        line2 = stdout.splitlines()[1]
        return line2.split("│")

    def assert_value(raw_segment, expected, label):
        assert_contains(ansi_re.sub("", raw_segment), expected, label)

    def assert_color(raw_segment, expected, label):
        # color_pct() wraps each gauge, so the first ANSI code in the segment is
        # the gauge's color.
        match = ansi_re.search(raw_segment)
        actual = match.group(0) if match else None
        if actual != expected:
            raise AssertionError(
                f"{label}: expected {NAME[expected]} gauge, got "
                f"{NAME.get(actual, repr(actual))}\nsegment:\n{raw_segment}"
            )

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        cache_data = json.dumps({
            "five_hour_used": H5_USED,
            "seven_day_used": D7_USED,
            "five_hour_reset_min": 120,
            "seven_day_reset_min": 4320,
            "extra_enabled": False,
            "extra_used": 0,
            "extra_limit": 0,
            "fetched_at": _time.time(),
        })
        pathlib.Path(cache_file).write_text(cache_data, encoding="utf-8")
        cache_env = {"CQB_CACHE_PATH": cache_file}

        # Remaining mode (default): every gauge counts down to its remaining %.
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            stdin,
            extra_env={**cache_env, "CQB_REMAINING": "1"},
        )
        assert_ok(proc, "remaining mode")
        ctx, h5, d7 = segments(proc.stdout)
        assert_value(ctx, "75%", "remaining mode (context shows remaining)")
        assert_value(h5, "25%", "remaining mode (5h shows remaining)")
        assert_value(d7, "5%", "remaining mode (7d shows remaining)")
        # Colors track USED %, not the displayed remaining %.
        assert_color(ctx, GREEN, "remaining mode (context color tracks used)")
        assert_color(h5, YELLOW, "remaining mode (5h color tracks used)")
        assert_color(d7, RED, "remaining mode (7d color tracks used)")

        # Used mode: every gauge -- including context -- flips to used %.
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            stdin,
            extra_env={**cache_env, "CQB_REMAINING": "0"},
        )
        assert_ok(proc, "used mode")
        ctx, h5, d7 = segments(proc.stdout)
        assert_value(ctx, "25%", "used mode (context shows used)")
        if "75%" in ansi_re.sub("", ctx):
            raise AssertionError(
                f"used mode: context gauge should show used %, not remaining\nsegment:\n{ctx}"
            )
        assert_value(h5, "75%", "used mode (5h shows used)")
        assert_value(d7, "95%", "used mode (7d shows used)")
        # Colors are unchanged by the toggle: still keyed off used %.
        assert_color(ctx, GREEN, "used mode (context color tracks used)")
        assert_color(h5, YELLOW, "used mode (5h color tracks used)")
        assert_color(d7, RED, "used mode (7d color tracks used)")


def smoke_overflow():
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 5000,
            "total_output_tokens": 3000,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 300000},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        cache_data = json.dumps({
            "five_hour_used": 85,
            "seven_day_used": 40,
            "five_hour_reset_min": 120,
            "seven_day_reset_min": 4320,
            "extra_enabled": True,
            "extra_used": 6382,
            "extra_limit": 10500,
            "fetched_at": _time.time(),
        })
        pathlib.Path(cache_file).write_text(cache_data, encoding="utf-8")

        cache_env = {"CQB_CACHE_PATH": cache_file}

        # With a tight max width, 5h and 7d must survive, lower-priority segments get dropped
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            stdin,
            extra_env={**cache_env, "CQB_MAX_WIDTH": "40", "CQB_DURATION": "1"},
        )
        assert_ok(proc, "overflow")
        clean = ansi_re.sub("", proc.stdout)
        assert_contains(clean, "5h:", "overflow (5h present)")
        assert_contains(clean, "7d:", "overflow (7d present)")

        # Duration should be dropped to fit at tight width
        if "5m" in clean:
            raise AssertionError(
                f"overflow: duration should be dropped at width 40\noutput:\n{clean}"
            )

        # With unlimited width, all segments should appear
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            stdin,
            extra_env={**cache_env, "CQB_MAX_WIDTH": "200", "CQB_DURATION": "1"},
        )
        assert_ok(proc, "no overflow")
        clean = ansi_re.sub("", proc.stdout)
        assert_contains(clean, "5m", "no overflow (duration present)")


def smoke_clamp_percent():
    # Out-of-range utilization (an API spike or a stale/hand-edited cache) must
    # not make the bar fill and the displayed number disagree. The bar fill is
    # clamped to [0,100]; the number must be too. In default remaining mode,
    # five_hour_used=150 -> remaining -50% (empty bar) and seven_day_used=-5 ->
    # remaining 105% (full bar) would otherwise leak past the bar's range.
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        cache_data = json.dumps({
            "five_hour_used": 150,
            "seven_day_used": -5,
            "five_hour_reset_min": 120,
            "seven_day_reset_min": 4320,
            "extra_enabled": False,
            "extra_used": 0,
            "extra_limit": 0,
            "fetched_at": _time.time(),
        })
        pathlib.Path(cache_file).write_text(cache_data, encoding="utf-8")
        cache_env = {"CQB_CACHE_PATH": cache_file}

        # Default remaining mode: 5h would read -50%, 7d would read 105% unclamped.
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            stdin,
            extra_env={**cache_env, "CQB_REMAINING": "1"},
        )
        assert_ok(proc, "clamp percent")
        # Line 2 is "context │ 5h │ 7d" (run() disables tokens/reset/duration/branch).
        line2 = proc.stdout.splitlines()[1]
        ctx, h5, d7 = line2.split("│")
        h5_clean = ansi_re.sub("", h5)
        d7_clean = ansi_re.sub("", d7)
        # The raw -50% / 105% must never render; both clamp inside [0,100]...
        if "-50%" in h5_clean:
            raise AssertionError(
                f"5h must clamp out-of-range remaining, not show -50%\nsegment:\n{h5_clean}"
            )
        if "105%" in d7_clean:
            raise AssertionError(
                f"7d must clamp out-of-range remaining, not show 105%\nsegment:\n{d7_clean}"
            )
        # ...and land on the clamped value the bar already shows.
        assert_contains(h5_clean, "0%", "clamp percent (5h clamps to 0)")
        assert_contains(d7_clean, "100%", "clamp percent (7d clamps to 100)")


def test_context_gauge_floor_from_ten_percent():
    # statusline.py's context gauge maps a 0-100 % value to 5 blocks. It used
    # Python round() (banker's rounding): round(0.5) -> 0 made 10% remaining
    # render as a fully-depleted bar - "nothing left" with a tenth still
    # there. Per review, banker's rounding itself stays (the .5 ties at
    # 30/50/70/90 may land on either neighbour); the single rule added is a
    # floor: from 10% upward the bar never renders fully depleted.
    #
    # CQB_BAR=0 disables the 5h/7d bars, leaving the context gauge as the ONLY
    # source of ▰/▱ in the output, so the filled-block count isolates the
    # context gauge (statusline.py module-level `gauge`) exactly.
    import re
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    def ctx_filled(used_percentage):
        payload = {
            "model": {"display_name": "Opus"},
            "context_window": {
                "used_percentage": used_percentage,
                "context_window_size": 200000,
                "total_input_tokens": 0,
                "total_output_tokens": 0,
            },
            "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
            "workspace": {"project_dir": str(ROOT)},
        }
        proc = run(
            [sys.executable, str(STATUSLINE_PY)],
            json.dumps(payload),
            extra_env={"CQB_BAR": "0"},
        )
        assert_ok(proc, f"context gauge used_percentage={used_percentage}")
        return ansi_re.sub("", proc.stdout).count("▰")

    # Default remaining-mode gauge: banker's rounding kept, floor from 10%.
    # (remaining % -> filled blocks)
    expected = {
        0: 0, 10: 1, 20: 1, 30: 2, 40: 2, 50: 2,
        60: 3, 70: 4, 80: 4, 90: 4, 100: 5,
    }
    for remaining, blocks in expected.items():
        got = ctx_filled(100 - remaining)
        if got != blocks:
            raise AssertionError(
                f"context gauge remaining={remaining}%: expected {blocks} "
                f"filled block(s), got {got}"
            )


def test_quota_bar_floor_from_ten_percent():
    # The 5h/7d bars (statusline.py used_pct_str) share the gauge_blocks
    # helper with the context gauge, so they get the same floor rule.
    # Isolate the 5h bar by holding the context gauge and the 7d bar at a
    # stable fill: used=20 -> remaining 80 -> 4 blocks (4.0 has no .5 tie).
    # Vary only five_hour_used; the change in total filled blocks is the 5h bar.
    import re
    import time as _time
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    def total_filled(five_hour_used):
        payload = {
            "model": {"display_name": "Opus"},
            "context_window": {
                "used_percentage": 20,  # remaining 80 -> stable 4 blocks
                "context_window_size": 200000,
                "total_input_tokens": 0,
                "total_output_tokens": 0,
            },
            "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
            "workspace": {"project_dir": str(ROOT)},
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "test-cache.json")
            pathlib.Path(cache_file).write_text(json.dumps({
                "five_hour_used": five_hour_used,
                "seven_day_used": 20,  # remaining 80 -> stable 4 blocks
                "five_hour_reset_min": 120,
                "seven_day_reset_min": 4320,
                "extra_enabled": False,
                "extra_used": 0,
                "extra_limit": 0,
                "fetched_at": _time.time(),
            }), encoding="utf-8")
            # SHOW_BAR defaults ON; cache supplies 5h/7d without a token.
            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                json.dumps(payload),
                extra_env={"CQB_CACHE_PATH": cache_file},
            )
            assert_ok(proc, f"quota bar five_hour_used={five_hour_used}")
            return ansi_re.sub("", proc.stdout).count("▰")

    # remaining = 100 - five_hour_used. Banker's rounding keeps the exact .5
    # ties (30% and 50% both land on 2 blocks; 70% and 90% both on 4), which
    # review accepted; the load-bearing part is the floor: at 10% remaining
    # the 5h bar shows 1 block, not 0. Baseline: context 4 + 7d 4 = 8 blocks.
    expected_five_hour = {10: 1, 30: 2, 50: 2, 70: 4, 90: 4}
    for remaining, blocks in expected_five_hour.items():
        got = total_filled(100 - remaining) - 8
        if got != blocks:
            raise AssertionError(
                f"5h bar at {remaining}% remaining: expected {blocks} filled "
                f"block(s), got {got}"
            )


def test_reset_countdown_shows_two_units():
    # format_reset() floored to a single unit, so a 7d window resetting in
    # 40h25m rendered as "(1d)" - read as "one day left" with nearly two still
    # there. Same shape as the bar/percent mismatches: the number shown didn't
    # match the truth. The countdown now carries a second unit, and drops it
    # when it is zero so exact boundaries stay "(2h)" / "(2d)".
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 25,
            "context_window_size": 200000,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 0},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    # min5, min7, expected 5h countdown, expected 7d countdown
    cases = [
        (115, 2425, "(1h55m)", "(1d16h)"),   # the reported case: 1h55m / 40h25m
        (120, 2880, "(2h)", "(2d)"),         # exact boundaries keep one unit
        (45, 1499, "(45m)", "(1d)"),         # minutes branch unchanged; days branch still hides sub-hour (59m here)
        (299, 10079, "(4h59m)", "(6d23h)"),  # widest render each window allows
    ]

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        for min5, min7, want5, want7 in cases:
            # fetched_at is set ahead so read_cached_usage()'s elapsed-since-fetch
            # adjustment (int(r - elapsed_min)) cannot shave a minute off between
            # write and spawn and make the boundary cases flaky. A future
            # fetched_at also reads as fresh, so no network fetch is attempted.
            pathlib.Path(cache_file).write_text(json.dumps({
                "five_hour_used": 20,
                "seven_day_used": 40,
                "five_hour_reset_min": min5,
                "seven_day_reset_min": min7,
                "extra_enabled": False,
                "extra_used": 0,
                "extra_limit": 0,
                "fetched_at": _time.time() + 30,
            }), encoding="utf-8")

            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                stdin,
                extra_env={"CQB_CACHE_PATH": cache_file, "CQB_RESET": "1"},
            )
            assert_ok(proc, f"reset countdown ({min5}m/{min7}m)")
            # Line 2 is "context | 5h | 7d" (run() disables tokens/duration/branch).
            ctx, h5, d7 = proc.stdout.splitlines()[1].split("│")
            assert_contains(ansi_re.sub("", h5), want5, f"5h reset {min5}m -> {want5}")
            assert_contains(ansi_re.sub("", d7), want7, f"7d reset {min7}m -> {want7}")


def test_bash_probe_consults_the_installed_script():
    # The Windows gate used to probe `bash -c "exit 0"`, which only rejects the
    # distro-less WSL stub. With a distro installed WSL runs `exit 0` fine but
    # still cannot resolve a C:/... path, so the gate passed and the emitted
    # `bash "C:/..."` command failed with "No such file or directory". The
    # probe now asks whether the installed script is readable, so a bash that
    # cannot see the install dir is rejected no matter why.
    install = _load_install()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        target = tmp_path / "install-target"
        target.mkdir()

        if os.name != "nt":
            if install._use_bash_launcher(target) is not True:
                raise AssertionError("posix must always use the bash launcher")
            return

        # Whether the bash that will run the command can read a Windows path at
        # all, measured on an unrelated file so it is not the gate's own answer
        # fed back in. Git Bash can; WSL cannot, and that is the split this PR
        # exists for, so the expected verdict below follows from it.
        canary = tmp_path / "canary.txt"
        canary.write_text("x", encoding="utf-8")
        try:
            bash_reads_windows_paths = subprocess.run(
                ["bash", "-c", install.PROBE_SCRIPT],
                input=(str(canary).replace(os.sep, "/") + "\n").encode(),
                capture_output=True,
                timeout=5,
            ).returncode == 0
        except (OSError, subprocess.SubprocessError):
            bash_reads_windows_paths = False

        # No statusline.sh yet: unreadable for every bash, so always declined.
        if install._use_bash_launcher(target) is not False:
            raise AssertionError(
                "bash gate must reject an install dir with no statusline.sh"
            )

        # Script present: accepted exactly when that bash can actually read it.
        # The old exit-0 probe answered True here even on WSL, which is the bug.
        shutil.copy2(STATUSLINE_SH, target / "statusline.sh")
        if install._use_bash_launcher(target) is not bash_reads_windows_paths:
            raise AssertionError(
                f"bash gate must track whether bash can read the script "
                f"(bash reads Windows paths: {bash_reads_windows_paths})"
            )

        # A directory name carrying bash metacharacters must be tested
        # literally. The verdict tracks readability like any other path; what
        # must never happen is the path being expanded or executed.
        tricky = tmp_path / "$(touch pwned)`x`"
        tricky.mkdir()
        shutil.copy2(STATUSLINE_SH, tricky / "statusline.sh")
        if install._use_bash_launcher(tricky) is not bash_reads_windows_paths:
            raise AssertionError(f"metacharacters in {tricky} changed the verdict")
        if (tmp_path / "pwned").exists() or (tricky / "pwned").exists():
            raise AssertionError("probe executed a command substitution from the path")
def test_width_follows_the_real_terminal():
    # MAX_WIDTH was hardcoded to 80, so a 98-column terminal lost 18 columns
    # and the overflow loop deleted priority-4 segments (tokens, cost) that
    # would have fitted. Claude Code sets COLUMNS to the real terminal width
    # before running the script (tput/get_terminal_size cannot see it, because
    # our stdout is captured rather than attached to the tty), so read that.
    # CQB_MAX_WIDTH still wins when set, and 80 remains the fallback for
    # Claude Code older than v2.1.153, which does not set COLUMNS.
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 18,
            "context_window_size": 1000000,
            "total_input_tokens": 217731,
            "total_output_tokens": 12400,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 2148000},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        pathlib.Path(cache_file).write_text(json.dumps({
            "five_hour_used": 16,
            "seven_day_used": 44,
            "five_hour_reset_min": 79,
            "seven_day_reset_min": 2355,
            "extra_enabled": False,
            "extra_used": 0,
            "extra_limit": 0,
            "fetched_at": _time.time() + 30,
        }), encoding="utf-8")

        def line2(extra):
            env = {"CQB_CACHE_PATH": cache_file, "CQB_RESET": "1",
                   "CQB_TOKENS": "1", "CQB_DURATION": "1"}
            env.update(extra)
            proc = run([sys.executable, str(STATUSLINE_PY)], stdin, extra_env=env)
            assert_ok(proc, "terminal width")
            return ansi_re.sub("", proc.stdout.splitlines()[1])

        # A 98-column terminal fits the whole line; nothing may be dropped.
        wide = line2({"COLUMNS": "98"})
        if "↑" not in wide:
            raise AssertionError(
                f"COLUMNS=98 has room for the token counts\nline2:\n{wide}")
        if len(wide) > 98:
            raise AssertionError(f"line2 must fit COLUMNS: {len(wide)}\n{wide}")

        # A narrow terminal must still shed segments rather than overflow.
        narrow = line2({"COLUMNS": "60"})
        if len(narrow) > 60:
            raise AssertionError(f"line2 must fit COLUMNS=60: {len(narrow)}\n{narrow}")

        # CQB_MAX_WIDTH stays authoritative over COLUMNS.
        pinned = line2({"COLUMNS": "200", "CQB_MAX_WIDTH": "60"})
        if len(pinned) > 60:
            raise AssertionError(
                f"CQB_MAX_WIDTH must win over COLUMNS: {len(pinned)}\n{pinned}")

        # No COLUMNS (Claude Code < 2.1.153) keeps the historical 80.
        fallback = line2({"COLUMNS": ""})
        if len(fallback) > 80:
            raise AssertionError(
                f"missing COLUMNS must fall back to 80: {len(fallback)}\n{fallback}")

        # An unusable CQB_MAX_WIDTH falls through to COLUMNS, not straight to 80.
        for junk in ("foo", "", "0", "-5"):
            fell_through = line2({"COLUMNS": "60", "CQB_MAX_WIDTH": junk})
            if len(fell_through) > 60:
                raise AssertionError(
                    f"CQB_MAX_WIDTH={junk!r} must fall through to COLUMNS=60: "
                    f"{len(fell_through)}\n{fell_through}")
            if fell_through != narrow:
                raise AssertionError(
                    f"CQB_MAX_WIDTH={junk!r} must render as plain COLUMNS=60"
                    f"\ngot:  {fell_through}\nwant: {narrow}")


def test_countdown_sheds_before_a_quota_gauge():
    # The overflow loop drops whole segments, so a narrow terminal paid an
    # entire quota window to keep eight characters of countdown: at 40 columns
    # only "7d: ... (1d16h)" survived and the 5h gauge was gone. The gauge is
    # the number you act on; the countdown only matters once you are nearly
    # empty, and the percentage still tells you that. So the countdown now
    # sheds first, in two steps (second unit, then the whole thing), before
    # any segment is dropped.
    import re
    import time as _time

    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "used_percentage": 18,
            "context_window_size": 1000000,
            "total_input_tokens": 217731,
            "total_output_tokens": 12400,
        },
        "cost": {"total_cost_usd": 0, "total_duration_ms": 2148000},
        "workspace": {"project_dir": str(ROOT)},
    }
    stdin = json.dumps(payload)
    ansi_re = re.compile(r"\033\[[0-9;]*m")

    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        pathlib.Path(cache_file).write_text(json.dumps({
            "five_hour_used": 16,
            "seven_day_used": 44,
            "five_hour_reset_min": 115,
            "seven_day_reset_min": 2425,
            "extra_enabled": False,
            "extra_used": 0,
            "extra_limit": 0,
            "fetched_at": _time.time() + 30,
        }), encoding="utf-8")

        def line2(width):
            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                stdin,
                extra_env={
                    "CQB_CACHE_PATH": cache_file,
                    "CQB_MAX_WIDTH": str(width),
                    "CQB_RESET": "1",
                    "CQB_TOKENS": "1",
                    "CQB_DURATION": "1",
                },
            )
            assert_ok(proc, f"shed countdown at {width}")
            out = ansi_re.sub("", proc.stdout.splitlines()[1])
            if len(out) > width:
                raise AssertionError(f"line2 must fit {width}: {len(out)}\n{out}")
            return out

        # Roomy: both countdowns render in full.
        wide = line2(98)
        assert_contains(wide, "(1h55m)", "wide keeps the full 5h countdown")
        assert_contains(wide, "(1d16h)", "wide keeps the full 7d countdown")

        # Tight: the second unit goes before the token counts do.
        at80 = line2(80)
        if "↑" not in at80:
            raise AssertionError(
                f"tokens outrank the countdown's second unit\nline2:\n{at80}")
        assert_contains(at80, "(1h)", "80 falls back to one unit for 5h")
        assert_contains(at80, "(1d)", "80 falls back to one unit for 7d")

        # Narrow: both gauges survive, the countdowns do not.
        at40 = line2(40)
        for want in ("5h:", "7d:"):
            if want not in at40:
                raise AssertionError(
                    f"both quota gauges must outlive the countdown, missing "
                    f"{want}\nline2:\n{at40}")
        if "(" in at40:
            raise AssertionError(
                f"no countdown should survive at 40 columns\nline2:\n{at40}")


def test_missing_5h_window_hides_its_gauge():
    # Plans without a 5h window get "five_hour": null; the old .get() chain
    # raised on it, so the cache never refreshed and the gauges froze.
    payload = {
        "model": {"display_name": "Opus"},
        "context_window": {"used_percentage": 18, "context_window_size": 1000000},
        "cost": {"total_cost_usd": 0, "total_duration_ms": 1000},
    }
    api_body = {
        "five_hour": None,
        "seven_day": {"utilization": 41, "resets_at": "2099-01-01T00:00:00Z"},
    }
    # Runs the real fetch against a stubbed urlopen, so no network is touched.
    driver = (
        "import json, runpy, sys, urllib.request\n"
        "class Resp:\n"
        "    def __enter__(self): return self\n"
        "    def __exit__(self, *a): return False\n"
        "    def read(self): return sys.argv[2].encode()\n"
        "urllib.request.urlopen = lambda *a, **k: Resp()\n"
        "runpy.run_path(sys.argv[1], run_name='__main__')\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        env = {"CQB_CACHE_PATH": cache_file, "CQB_RESET": "1",
               "CQB_REMAINING": "1", "CLAUDE_CODE_OAUTH_TOKEN": "stub"}
        proc = run(
            [sys.executable, "-c", driver, str(STATUSLINE_PY), json.dumps(api_body)],
            json.dumps(payload),
            extra_env=env,
        )
        assert_ok(proc, "fetch with no 5h window")
        if not os.path.exists(cache_file):
            raise AssertionError("fetch with null five_hour wrote no cache")
        cache = json.loads(pathlib.Path(cache_file).read_text(encoding="utf-8"))
        if cache["five_hour_used"] is not None or cache["seven_day_used"] != 41:
            raise AssertionError(f"null five_hour must cache as None\n{cache}")

        def line2(width):
            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                json.dumps(payload),
                extra_env={**env, "CQB_MAX_WIDTH": str(width)},
            )
            assert_ok(proc, f"no 5h window at {width}")
            return proc.stdout.splitlines()[1]

        for width in (120, 40):
            out = line2(width)
            if "5h:" in out:
                raise AssertionError(f"plan without a 5h window must hide it\n{out!r}")
            assert_contains(out, "59%", f"7d gauge survives at {width}")


def test_failed_fetch_backs_off():
    # Every render used to retry a failing fetch, which kept a 429 going.
    import time as _time

    payload = {"model": {"display_name": "Opus"}, "context_window": {}}
    with tempfile.TemporaryDirectory() as tmp:
        cache_file = os.path.join(tmp, "test-cache.json")
        pathlib.Path(cache_file).write_text(json.dumps({
            "five_hour_used": 10,
            "seven_day_used": 41,
            "fetched_at": _time.time() - 3600,
        }), encoding="utf-8")
        err_file = pathlib.Path(cache_file + ".err")

        def render():
            # Dead proxy: any fetch fails fast and offline, and records why.
            proc = run(
                [sys.executable, str(STATUSLINE_PY)],
                json.dumps(payload),
                extra_env={"CQB_CACHE_PATH": cache_file,
                           "CLAUDE_CODE_OAUTH_TOKEN": "invalid",
                           "HTTPS_PROXY": "http://127.0.0.1:9",
                           "https_proxy": "http://127.0.0.1:9",
                           "NO_PROXY": "",
                           "no_proxy": ""},
            )
            assert_ok(proc, "backoff")
            return err_file.read_text(encoding="utf-8") if err_file.exists() else ""

        err_file.write_text("marker\n", encoding="utf-8")
        if render() != "marker\n":
            raise AssertionError("a fresh failure must hold off the next fetch")

        old = _time.time() - 3600
        os.utime(err_file, (old, old))
        if render() in ("", "marker\n"):
            raise AssertionError("an old failure must allow a retry, and record it")


def test_site_install_tag_matches_release():
    # A release that bumps install.sh and the README must rerun python site/render.py.
    import re

    pin = re.compile(r"raw\.githubusercontent\.com/[^/\s]+/[^/\s]+/([^/\s]+)/install\.(?:ps1|sh)")
    ref = re.search(
        r'REF="\$\{CLAUDE_USAGE_MONITOR_REF:-([^}]+)\}"', INSTALL_SH.read_text(encoding="utf-8")
    ).group(1)
    readme = pin.findall((ROOT / "README.md").read_text(encoding="utf-8"))
    page = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    site = pin.findall(re.sub(r"<[^>]+>", "", page))
    if len(site) != 2 or len(readme) != 2:
        raise AssertionError(f"expected both one-liners pinned\nREADME: {readme}\nsite: {site}")
    if set(readme) != {ref} or set(site) != {ref}:
        raise AssertionError(
            f"install tag drift: install.sh REF={ref}, README={readme}, site/index.html={site}"
        )


def main():
    smoke_statusline_py()
    smoke_max_width_invalid()
    smoke_empty_stdin()
    smoke_unix_launcher()
    smoke_windows_launcher()
    smoke_installer()
    smoke_unix_install_wrapper()
    smoke_windows_install_wrapper()
    smoke_windows_install_pipe()
    test_piped_install_keeps_the_window_open()
    test_piped_install_reports_failure()
    smoke_build_status_command()
    smoke_windows_python_command_unsafe_path_guard()
    test_bash_probe_consults_the_installed_script()
    smoke_bar_toggle()
    smoke_remaining_toggle()
    smoke_overflow()
    smoke_clamp_percent()
    test_context_gauge_floor_from_ten_percent()
    test_quota_bar_floor_from_ten_percent()
    test_reset_countdown_shows_two_units()
    test_countdown_sheds_before_a_quota_gauge()
    test_width_follows_the_real_terminal()
    test_missing_5h_window_hides_its_gauge()
    test_failed_fetch_backs_off()
    test_site_install_tag_matches_release()
    print("smoke tests passed")


if __name__ == "__main__":
    main()
