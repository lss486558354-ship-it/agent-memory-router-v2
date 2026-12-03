"""只读环境探测。

约束：
- 只运行静态白名单里的版本命令，`shell=False`，有超时；
- 不执行 skill 脚本、不启动 MCP server、不安装依赖；
- 不读取 `.env`、凭证配置或 MCP 的 env 值；
- 不把命令输出、skill 正文或 MCP 配置原样写进清单；
- 默认不联网、不查认证，显式开启才做。
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Protocol

from .model import SCHEMA_VERSION, now_iso

_VERSION_RE = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+){0,2}(?:[-+][A-Za-z0-9._-]+)?)")


@dataclass
class CommandResult:
    found: bool
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    error_type: str | None = None


class Runner(Protocol):
    def which(self, command: str) -> str | None: ...

    def run(
        self, command: str, args: Iterable[str], timeout: float
    ) -> CommandResult: ...


class SubprocessRunner:
    """默认执行器：命令存在才运行，禁止 shell。"""

    def which(self, command: str) -> str | None:
        return shutil.which(command)

    def run(
        self, command: str, args: Iterable[str], timeout: float
    ) -> CommandResult:
        resolved = self.which(command)
        if not resolved:
            return CommandResult(found=False)
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [resolved, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            return CommandResult(found=True, error_type="TimeoutExpired")
        except OSError as exc:
            return CommandResult(found=True, error_type=type(exc).__name__)
        return CommandResult(
            found=True,
            exit_code=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )


@dataclass(frozen=True)
class CommandSpec:
    id: str
    command: str
    display: str
    version_args: tuple[str, ...]
    risk: str
    platforms: tuple[str, ...] | None = None


@dataclass(frozen=True)
class PackageSpec:
    id: str
    distribution: str
    display: str
    risk: str


@dataclass(frozen=True)
class PathSpec:
    id: str
    display: str
    candidates: tuple[str, ...]
    risk: str
    platforms: tuple[str, ...] | None = None


COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("cli.git", "git", "git", ("--version",), "outbound"),
    CommandSpec("cli.gh", "gh", "GitHub CLI", ("--version",), "outbound"),
    CommandSpec("cli.rg", "rg", "ripgrep", ("--version",), "local_read"),
    CommandSpec("cli.curl", "curl", "curl", ("--version",), "external_read"),
    CommandSpec("cli.node", "node", "Node.js", ("--version",), "local_write"),
    CommandSpec("cli.npm", "npm", "npm", ("--version",), "install"),
    CommandSpec("cli.python", "python", "Python", ("--version",), "local_write"),
    CommandSpec("cli.pytest", "pytest", "pytest", ("--version",), "local_write"),
    CommandSpec(
        "cli.playwright",
        "playwright",
        "Playwright CLI",
        ("--version",),
        "external_read",
    ),
    CommandSpec("cli.pdftotext", "pdftotext", "pdftotext", ("-v",), "local_read"),
    CommandSpec("cli.ffmpeg", "ffmpeg", "ffmpeg", ("-version",), "local_write"),
    CommandSpec("cli.pandoc", "pandoc", "pandoc", ("--version",), "local_write"),
    CommandSpec(
        "cli.libreoffice", "soffice", "LibreOffice", ("--version",), "local_write"
    ),
    CommandSpec(
        "cli.tesseract", "tesseract", "Tesseract", ("--version",), "local_read"
    ),
    CommandSpec("cli.7z", "7z", "7-Zip", ("i",), "local_write"),
    CommandSpec("cli.jq", "jq", "jq", ("--version",), "local_read"),
    CommandSpec("cli.sqlite3", "sqlite3", "SQLite CLI", ("--version",), "local_write"),
    CommandSpec("cli.docker", "docker", "Docker", ("--version",), "system"),
    CommandSpec(
        "cli.winget", "winget", "winget", ("--version",), "install", ("Windows",)
    ),
    CommandSpec("cli.wsl", "wsl", "WSL", (), "system", ("Windows",)),
    CommandSpec(
        "cli.powershell",
        "powershell",
        "Windows PowerShell",
        ("-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"),
        "system",
        ("Windows",),
    ),
    CommandSpec("cli.pwsh", "pwsh", "PowerShell", ("--version",), "system"),
)


PYTHON_PACKAGE_SPECS: tuple[PackageSpec, ...] = (
    PackageSpec("python.pytest", "pytest", "pytest", "local_write"),
    PackageSpec("python.playwright", "playwright", "Playwright", "external_read"),
    PackageSpec("python.pillow", "Pillow", "Pillow", "local_write"),
    PackageSpec("python.pymupdf", "PyMuPDF", "PyMuPDF", "local_read"),
    PackageSpec("python.docx", "python-docx", "python-docx", "local_write"),
    PackageSpec("python.pptx", "python-pptx", "python-pptx", "local_write"),
    PackageSpec("python.openpyxl", "openpyxl", "openpyxl", "local_write"),
    PackageSpec("python.matplotlib", "matplotlib", "matplotlib", "local_write"),
    PackageSpec("python.numpy", "numpy", "NumPy", "local_write"),
    PackageSpec("python.pandas", "pandas", "pandas", "local_write"),
    PackageSpec("python.lxml", "lxml", "lxml", "local_read"),
    PackageSpec("python.httpx", "httpx", "HTTPX", "external_read"),
    PackageSpec("python.requests", "requests", "requests", "external_read"),
    PackageSpec("python.fastapi", "fastapi", "FastAPI", "local_write"),
    PackageSpec("python.pydantic", "pydantic", "Pydantic", "local_write"),
    PackageSpec("python.yaml", "PyYAML", "PyYAML", "local_read"),
    PackageSpec("python.bs4", "beautifulsoup4", "BeautifulSoup", "local_read"),
    PackageSpec("python.tiktoken", "tiktoken", "tiktoken", "local_read"),
    PackageSpec("python.mcp", "mcp", "MCP SDK", "external_write"),
)


PATH_SPECS: tuple[PathSpec, ...] = (
    PathSpec(
        "browser.chrome",
        "Google Chrome",
        (
            "%ProgramFiles%/Google/Chrome/Application/chrome.exe",
            "%ProgramFiles(x86)%/Google/Chrome/Application/chrome.exe",
            "%LOCALAPPDATA%/Google/Chrome/Application/chrome.exe",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
        ),
        "external_read",
    ),
    PathSpec(
        "browser.edge",
        "Microsoft Edge",
        (
            "%ProgramFiles%/Microsoft/Edge/Application/msedge.exe",
            "%ProgramFiles(x86)%/Microsoft/Edge/Application/msedge.exe",
            "%LOCALAPPDATA%/Microsoft/Edge/Application/msedge.exe",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/usr/bin/microsoft-edge",
        ),
        "external_read",
    ),
    PathSpec(
        "app.xmind",
        "XMind",
        (
            "%ProgramFiles%/XMind/XMind.exe",
            "%LOCALAPPDATA%/Programs/XMind/XMind.exe",
            "/Applications/XMind.app",
            "/opt/xmind/xmind",
        ),
        "local_write",
    ),
)


def extract_version(text: str) -> str | None:
    match = _VERSION_RE.search(text[:4000])
    if not match:
        return None
    return match.group(1)[:80]


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _unique_slug(value: str, seen: set[str]) -> str:
    slug = _slug(value)
    if slug not in seen:
        seen.add(slug)
        return slug
    suffix = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    candidate = f"{slug}-{suffix}"
    seen.add(candidate)
    return candidate


def _cap(
    cap_id: str,
    kind: str,
    display: str,
    status: str,
    risk: str,
    *,
    version: str | None = None,
    fingerprint: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    capability: dict[str, Any] = {
        "id": cap_id,
        "kind": kind,
        "display": display,
        "status": status,
        "risk": risk,
        "version": version,
        "fingerprint": fingerprint,
    }
    if details:
        capability["details"] = details
    return capability


def probe_commands(
    runner: Runner | None = None,
    errors: list[dict[str, Any]] | None = None,
    specs: Iterable[CommandSpec] | None = None,
) -> list[dict[str, Any]]:
    runner = runner or SubprocessRunner()
    errors = errors if errors is not None else []
    capabilities: list[dict[str, Any]] = []
    for spec in specs or COMMAND_SPECS:
        if spec.platforms and platform.system() not in spec.platforms:
            continue
        try:
            found = runner.which(spec.command)
            if not found:
                capabilities.append(
                    _cap(
                        spec.id,
                        "cli",
                        spec.display,
                        "missing",
                        spec.risk,
                        details={"checked": "which"},
                    )
                )
                continue
            if not spec.version_args:
                capabilities.append(
                    _cap(
                        spec.id,
                        "cli",
                        spec.display,
                        "available",
                        spec.risk,
                        details={"checked": "which"},
                    )
                )
                continue
            result = runner.run(spec.command, spec.version_args, 2.0)
            if not result.found:
                capabilities.append(
                    _cap(
                        spec.id,
                        "cli",
                        spec.display,
                        "missing",
                        spec.risk,
                        details={"checked": "which"},
                    )
                )
                continue
            version = extract_version(f"{result.stdout}\n{result.stderr}")
            details: dict[str, Any] = {"checked": "version"}
            if result.exit_code is not None:
                details["exit_code"] = result.exit_code
            if result.error_type:
                details["error_type"] = result.error_type
            status = "available" if result.exit_code == 0 or version else "error"
            capabilities.append(
                _cap(
                    spec.id,
                    "cli",
                    spec.display,
                    status,
                    spec.risk,
                    version=version,
                    details=details,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 探测失败要记录，不能中断全部
            errors.append({"id": spec.id, "error_type": type(exc).__name__})
            capabilities.append(
                _cap(
                    spec.id,
                    "cli",
                    spec.display,
                    "error",
                    spec.risk,
                    details={"error_type": type(exc).__name__},
                )
            )
    return capabilities


def probe_packages(
    specs: Iterable[PackageSpec] | None = None,
) -> list[dict[str, Any]]:
    capabilities: list[dict[str, Any]] = []
    for spec in specs or PYTHON_PACKAGE_SPECS:
        try:
            version = importlib.metadata.version(spec.distribution)
        except importlib.metadata.PackageNotFoundError:
            capabilities.append(
                _cap(
                    spec.id,
                    "python-package",
                    spec.display,
                    "missing",
                    spec.risk,
                    details={"checked": "importlib.metadata"},
                )
            )
        except Exception as exc:  # noqa: BLE001
            capabilities.append(
                _cap(
                    spec.id,
                    "python-package",
                    spec.display,
                    "error",
                    spec.risk,
                    details={"error_type": type(exc).__name__},
                )
            )
        else:
            capabilities.append(
                _cap(
                    spec.id,
                    "python-package",
                    spec.display,
                    "available",
                    spec.risk,
                    version=version,
                    details={"checked": "importlib.metadata"},
                )
            )
    return capabilities


def _expanded(candidate: str) -> Path:
    return Path(os.path.expandvars(candidate)).expanduser()


def probe_paths(
    specs: Iterable[PathSpec] | None = None,
) -> list[dict[str, Any]]:
    capabilities: list[dict[str, Any]] = []
    for spec in specs or PATH_SPECS:
        if spec.platforms and platform.system() not in spec.platforms:
            continue
        exists = any(_expanded(candidate).exists() for candidate in spec.candidates)
        capabilities.append(
            _cap(
                spec.id,
                "path",
                spec.display,
                "available" if exists else "missing",
                spec.risk,
                details={"checked": "known-path"},
            )
        )
    return capabilities


def probe_playwright_browsers(home: Path | None = None) -> list[dict[str, Any]]:
    home = home or Path.home()
    roots = (
        home / "AppData" / "Local" / "ms-playwright",
        home / ".cache" / "ms-playwright",
    )
    builds: list[str] = []
    for root in roots:
        try:
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir(), key=lambda path: path.name.lower()):
                if child.is_dir() and child.name.lower().startswith("chromium"):
                    builds.append(child.name)
        except OSError:
            continue
    unique_builds = sorted(set(builds))
    fingerprint = (
        hashlib.sha256("\n".join(unique_builds).encode("utf-8")).hexdigest()
        if unique_builds
        else None
    )
    return [
        _cap(
            "browser.playwright_chromium",
            "browser",
            "Playwright Chromium",
            "available" if unique_builds else "missing",
            "external_read",
            fingerprint=fingerprint,
            details={"count": len(unique_builds)},
        )
    ]


def probe_skills(
    project_root: str | Path,
    home: Path | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    home = home or Path.home()
    errors = errors if errors is not None else []
    roots = (
        ("user", home / ".claude" / "skills"),
        ("project", Path(project_root).expanduser().resolve() / ".claude" / "skills"),
    )
    capabilities: list[dict[str, Any]] = []
    for scope, root in roots:
        aggregate_id = f"skills.{scope}"
        if not root.is_dir():
            capabilities.append(
                _cap(
                    aggregate_id,
                    "skills",
                    f"{scope} skills",
                    "missing",
                    "unknown",
                    details={"count": 0, "session_loaded": "unknown"},
                )
            )
            continue
        items: list[tuple[str, str]] = []
        seen_slugs: set[str] = set()
        try:
            children = sorted(root.iterdir(), key=lambda path: path.name.lower())
        except OSError as exc:
            errors.append({"id": aggregate_id, "error_type": type(exc).__name__})
            capabilities.append(
                _cap(
                    aggregate_id,
                    "skills",
                    f"{scope} skills",
                    "error",
                    "unknown",
                    details={"error_type": type(exc).__name__},
                )
            )
            continue
        for child in children:
            if not child.is_dir():
                continue
            skill_file = child / "SKILL.md"
            if not skill_file.is_file():
                continue
            try:
                digest = hashlib.sha256(skill_file.read_bytes()).hexdigest()
            except OSError as exc:
                errors.append(
                    {"id": f"skill.{scope}", "error_type": type(exc).__name__}
                )
                continue
            slug = _unique_slug(child.name, seen_slugs)
            items.append((child.name, digest))
            capabilities.append(
                _cap(
                    f"skill.{scope}.{slug}",
                    "skill",
                    child.name,
                    "available",
                    "unknown",
                    fingerprint=digest,
                    details={"session_loaded": "unknown", "source": scope},
                )
            )
        aggregate_fp = (
            hashlib.sha256(
                "\n".join(f"{name}:{digest}" for name, digest in items).encode("utf-8")
            ).hexdigest()
            if items
            else None
        )
        capabilities.append(
            _cap(
                aggregate_id,
                "skills",
                f"{scope} skills",
                "available",
                "unknown",
                fingerprint=aggregate_fp,
                details={"count": len(items), "session_loaded": "unknown"},
            )
        )
    return capabilities


def probe_mcp(
    project_root: str | Path,
    errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    errors = errors if errors is not None else []
    project_root = Path(project_root).expanduser().resolve()
    configs = (
        (project_root / ".mcp.json", "project"),
        (project_root / ".cursor" / "mcp.json", "cursor"),
    )
    capabilities: list[dict[str, Any]] = []
    for target, scope in configs:
        aggregate_id = f"mcp.{scope}"
        if not target.exists():
            capabilities.append(
                _cap(
                    aggregate_id,
                    "mcp",
                    f"{scope} MCP config",
                    "missing",
                    "unknown",
                    details={"count": 0, "running": "unknown"},
                )
            )
            continue
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append({"id": aggregate_id, "error_type": type(exc).__name__})
            capabilities.append(
                _cap(
                    aggregate_id,
                    "mcp",
                    f"{scope} MCP config",
                    "error",
                    "unknown",
                    details={"error_type": type(exc).__name__},
                )
            )
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            errors.append({"id": aggregate_id, "error_type": "InvalidConfig"})
            capabilities.append(
                _cap(
                    aggregate_id,
                    "mcp",
                    f"{scope} MCP config",
                    "error",
                    "unknown",
                    details={"error_type": "InvalidConfig"},
                )
            )
            continue
        names = sorted(str(name) for name in servers)
        seen_slugs: set[str] = set()
        for name in names:
            slug = _unique_slug(name, seen_slugs)
            capabilities.append(
                _cap(
                    f"mcp.{scope}.{slug}",
                    "mcp",
                    name,
                    "available",
                    "unknown",
                    details={"running": "unknown", "source": scope},
                )
            )
        fingerprint = (
            hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()
            if names
            else None
        )
        capabilities.append(
            _cap(
                aggregate_id,
                "mcp",
                f"{scope} MCP config",
                "available",
                "unknown",
                fingerprint=fingerprint,
                details={"count": len(names), "running": "unknown"},
            )
        )
    return capabilities


def probe_network(
    url: str = "https://api.github.com", timeout: float = 3.0
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "agent-capabilities/0.1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", response.getcode())
        return _cap(
            "network.github",
            "network",
            "GitHub 网络",
            "available",
            "external_read",
            details={"checked": True, "http_status": status},
        )
    except urllib.error.HTTPError as exc:
        return _cap(
            "network.github",
            "network",
            "GitHub 网络",
            "available",
            "external_read",
            details={"checked": True, "http_status": exc.code},
        )
    except Exception as exc:  # noqa: BLE001
        return _cap(
            "network.github",
            "network",
            "GitHub 网络",
            "error",
            "external_read",
            details={"checked": True, "error_type": type(exc).__name__},
        )


def probe_auth(runner: Runner | None = None) -> dict[str, Any]:
    runner = runner or SubprocessRunner()
    if not runner.which("gh"):
        return _cap(
            "auth.github",
            "auth",
            "GitHub CLI 认证",
            "missing",
            "credential",
            details={"checked": True},
        )
    result = runner.run("gh", ("auth", "status"), 3.0)
    if not result.found:
        return _cap(
            "auth.github",
            "auth",
            "GitHub CLI 认证",
            "missing",
            "credential",
            details={"checked": True},
        )
    return _cap(
        "auth.github",
        "auth",
        "GitHub CLI 认证",
        "available",
        "credential",
        details={"checked": True, "authenticated": result.exit_code == 0},
    )


def _dedupe(capabilities: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for capability in capabilities:
        cap_id = capability.get("id")
        if not cap_id or cap_id in seen:
            continue
        seen.add(cap_id)
        unique.append(capability)
    return sorted(unique, key=lambda cap: str(cap.get("id")))


def probe_all(
    project_root: str | Path,
    *,
    home: Path | None = None,
    runner: Runner | None = None,
    network: bool = False,
    check_auth: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    home = home or Path.home()
    runner = runner or SubprocessRunner()
    errors: list[dict[str, Any]] = []
    capabilities: list[dict[str, Any]] = []
    capabilities.extend(probe_commands(runner, errors))
    capabilities.extend(probe_packages())
    capabilities.extend(probe_paths())
    capabilities.extend(probe_playwright_browsers(home))
    capabilities.extend(probe_skills(project_root, home, errors))
    capabilities.extend(probe_mcp(project_root, errors))
    if network:
        capabilities.append(probe_network())
    else:
        capabilities.append(
            _cap(
                "network.github",
                "network",
                "GitHub 网络",
                "unknown",
                "external_read",
                details={"checked": False},
            )
        )
    if check_auth:
        capabilities.append(probe_auth(runner))
    else:
        capabilities.append(
            _cap(
                "auth.github",
                "auth",
                "GitHub CLI 认证",
                "unknown",
                "credential",
                details={"checked": False},
            )
        )
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "machine": {
            "os": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "probe": {
            "mode": "full" if network or check_auth else "quick",
            "network": network,
            "check_auth": check_auth,
            "duration_ms": duration_ms,
            "errors": errors,
        },
        "capabilities": _dedupe(capabilities),
    }
