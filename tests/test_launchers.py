"""Tests for run.ps1 and run.sh launcher scripts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_PS1 = REPO_ROOT / "run.ps1"
RUN_SH = REPO_ROOT / "run.sh"

_STUB_STREAMLIT_MAIN = """
import json
import os
import sys
from pathlib import Path

log_file = Path(__file__).resolve().parents[4] / "launched.json"
log_file.write_text(
    json.dumps({
        "argv": sys.argv,
        "virtual_env": os.environ.get("VIRTUAL_ENV", ""),
        "executable": sys.executable,
    }),
    encoding="utf-8",
)
"""

_STUB_PIP_MAIN = """
import json
import sys
from pathlib import Path

site_packages = Path(__file__).resolve().parent.parent
log_file = site_packages.parents[2] / "pip_log.json"
log_file.write_text(json.dumps({"argv": sys.argv}), encoding="utf-8")

(site_packages / "pandas").mkdir(exist_ok=True)
(site_packages / "pandas" / "__init__.py").write_text("", encoding="utf-8")

st_dir = site_packages / "streamlit"
st_dir.mkdir(exist_ok=True)
(st_dir / "__init__.py").write_text("", encoding="utf-8")
(st_dir / "__main__.py").write_text(__STREAMLIT_MAIN__, encoding="utf-8")
""".replace("__STREAMLIT_MAIN__", repr(_STUB_STREAMLIT_MAIN))


def _setup_workspace(tmp_path: Path) -> Path:
    shutil.copy2(RUN_PS1, tmp_path / "run.ps1")
    shutil.copy2(RUN_SH, tmp_path / "run.sh")
    (tmp_path / "requirements.txt").write_text("streamlit\npandas\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("# dummy streamlit app\n", encoding="utf-8")
    return tmp_path


def _install_stub_packages(site_packages: Path) -> None:
    (site_packages / "pandas").mkdir(parents=True, exist_ok=True)
    (site_packages / "pandas" / "__init__.py").write_text("", encoding="utf-8")
    st_dir = site_packages / "streamlit"
    st_dir.mkdir(parents=True, exist_ok=True)
    (st_dir / "__init__.py").write_text("", encoding="utf-8")
    (st_dir / "__main__.py").write_text(_STUB_STREAMLIT_MAIN, encoding="utf-8")


def _install_stub_pip(site_packages: Path) -> None:
    pip_dir = site_packages / "pip"
    pip_dir.mkdir(parents=True, exist_ok=True)
    (pip_dir / "__init__.py").write_text("", encoding="utf-8")
    (pip_dir / "__main__.py").write_text(_STUB_PIP_MAIN, encoding="utf-8")


def _find_usable_bash() -> str | None:
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        shutil.which("bash"),
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            proc = subprocess.run(
                [candidate, "-c", "echo ok"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip() == "ok":
                return candidate
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------
# Static checks
# ---------------------------------------------------------------------------


def test_run_sh_has_lf_line_endings_and_bash_shebang() -> None:
    raw = RUN_SH.read_bytes()
    assert b"\r\n" not in raw, "run.sh must use LF line endings, not CRLF"
    assert raw.startswith(b"#!/usr/bin/env bash\n")


def test_run_ps1_parses_cleanly_in_powershell() -> None:
    ps = shutil.which("powershell") or shutil.which("pwsh")
    assert ps is not None, "PowerShell executable not found"
    cmd = (
        "$errs = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{RUN_PS1}', [ref]$null, [ref]$errs); "
        "if ($errs.Count -gt 0) { $errs | ForEach-Object { $_.Message }; exit 1 }"
    )
    proc = subprocess.run([ps, "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# run.ps1 end-to-end tests
# ---------------------------------------------------------------------------


def test_run_ps1_uses_existing_venv_when_dependencies_installed(tmp_path: Path) -> None:
    ps = shutil.which("powershell") or shutil.which("pwsh")
    assert ps is not None

    work = _setup_workspace(tmp_path)
    venv_dir = work / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv_dir)], check=True)
    site_packages = venv_dir / "Lib" / "site-packages"
    _install_stub_packages(site_packages)
    _install_stub_pip(site_packages)

    proc = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(work / "run.ps1"),
            "--server.port",
            "8599",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert not (work / "pip_log.json").exists(), "pip should not run when deps are already installed"

    launched = json.loads((work / "launched.json").read_text(encoding="utf-8"))
    assert Path(launched["virtual_env"]).resolve() == venv_dir.resolve()
    assert launched["argv"][1] == "run"
    assert Path(launched["argv"][2]).resolve() == (work / "app.py").resolve()
    assert launched["argv"][3:] == ["--server.port", "8599"]


def test_run_ps1_creates_venv_and_installs_deps_when_missing(tmp_path: Path) -> None:
    ps = shutil.which("powershell") or shutil.which("pwsh")
    assert ps is not None

    work = _setup_workspace(tmp_path)

    # Shim python.cmd on PATH so `-m venv .venv` creates a real venv without PyPI access
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    driver = shim_dir / "shim_driver.py"
    driver.write_text(
        f"""
import subprocess, sys
from pathlib import Path

if len(sys.argv) >= 4 and sys.argv[1] == "-m" and sys.argv[2] == "venv":
    target = Path(sys.argv[3])
    subprocess.run([{sys.executable!r}, "-m", "venv", "--without-pip", str(target)], check=True)
    sp = target / "Lib" / "site-packages"
    pip_dir = sp / "pip"
    pip_dir.mkdir(parents=True, exist_ok=True)
    (pip_dir / "__init__.py").write_text("", encoding="utf-8")
    (pip_dir / "__main__.py").write_text({ _STUB_PIP_MAIN!r }, encoding="utf-8")
else:
    raise SystemExit(subprocess.call([{sys.executable!r}, *sys.argv[1:]]))
""",
        encoding="utf-8",
    )
    (shim_dir / "python.cmd").write_text(
        f'@echo off\r\n"{sys.executable}" "{driver}" %*\r\n',
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"

    proc = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(work / "run.ps1"),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert (work / ".venv" / "Scripts" / "python.exe").exists()
    assert (work / "pip_log.json").exists(), "pip should run to install missing dependencies"
    pip_log = json.loads((work / "pip_log.json").read_text(encoding="utf-8"))
    assert "install" in pip_log["argv"]
    assert "-r" in pip_log["argv"]

    launched = json.loads((work / "launched.json").read_text(encoding="utf-8"))
    assert Path(launched["virtual_env"]).resolve() == (work / ".venv").resolve()
    assert launched["argv"][1] == "run"
    assert Path(launched["argv"][2]).resolve() == (work / "app.py").resolve()


# ---------------------------------------------------------------------------
# run.sh end-to-end tests
# ---------------------------------------------------------------------------


def test_run_sh_uses_existing_venv_when_dependencies_installed(tmp_path: Path) -> None:
    bash = _find_usable_bash()
    if bash is None:
        pytest.skip("No usable Bash runtime available in this environment/sandbox")

    work = _setup_workspace(tmp_path)
    venv_dir = work / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv_dir)], check=True)
    site_packages = (
        venv_dir / "Lib" / "site-packages"
        if os.name == "nt"
        else next((venv_dir / "lib").glob("python*/site-packages"))
    )
    _install_stub_packages(site_packages)
    _install_stub_pip(site_packages)

    proc = subprocess.run(
        [bash, str(work / "run.sh"), "--server.port", "8599"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert not (work / "pip_log.json").exists()

    launched = json.loads((work / "launched.json").read_text(encoding="utf-8"))
    assert launched["argv"][1] == "run"
    assert launched["argv"][2] == "app.py"
    assert launched["argv"][3:] == ["--server.port", "8599"]


def test_run_sh_creates_venv_and_installs_deps_when_missing(tmp_path: Path) -> None:
    bash = _find_usable_bash()
    if bash is None:
        pytest.skip("No usable Bash runtime available in this environment/sandbox")

    work = _setup_workspace(tmp_path)
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    driver = shim_dir / "shim_driver.py"
    driver.write_text(
        f"""
import os, subprocess, sys
from pathlib import Path

if len(sys.argv) >= 4 and sys.argv[1] == "-m" and sys.argv[2] == "venv":
    target = Path(sys.argv[3])
    subprocess.run([{sys.executable!r}, "-m", "venv", "--without-pip", str(target)], check=True)
    sp = target / "Lib" / "site-packages" if os.name == "nt" else next((target / "lib").glob("python*/site-packages"))
    pip_dir = sp / "pip"
    pip_dir.mkdir(parents=True, exist_ok=True)
    (pip_dir / "__init__.py").write_text("", encoding="utf-8")
    (pip_dir / "__main__.py").write_text({ _STUB_PIP_MAIN!r }, encoding="utf-8")
else:
    raise SystemExit(subprocess.call([{sys.executable!r}, *sys.argv[1:]]))
""",
        encoding="utf-8",
    )
    shim_py = shim_dir / "python"
    shim_py.write_text(
        f'#!/usr/bin/env bash\n"{sys.executable.replace(chr(92), "/")}" "{driver.as_posix()}" "$@"\n',
        encoding="utf-8",
    )
    shim_py.chmod(0o755)
    shim_py3 = shim_dir / "python3"
    shim_py3.write_text(shim_py.read_text(encoding="utf-8"), encoding="utf-8")
    shim_py3.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{shim_dir.as_posix()}:{env.get('PATH', '')}"

    proc = subprocess.run(
        [bash, str(work / "run.sh")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert (work / "pip_log.json").exists()
    launched = json.loads((work / "launched.json").read_text(encoding="utf-8"))
    assert launched["argv"][1] == "run"
    assert launched["argv"][2] == "app.py"
