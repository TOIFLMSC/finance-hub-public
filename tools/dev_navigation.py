"""Run the local code navigation tools against this checkout."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL_HOME = ROOT / ".tools" / "dev-navigation"
NODE_MODULES = TOOL_HOME / "codegraph" / "node_modules"


def run_codegraph(arguments):
    entry = NODE_MODULES / "@colbymchenry" / "codegraph" / "npm-shim.js"
    node = shutil.which("node")
    if node is None or not entry.is_file():
        raise SystemExit("Set up the local CodeGraph runtime using docs/dev-navigation.md.")
    command = arguments or ["serve", "--mcp", "--path", str(ROOT), "--no-telemetry"]
    environment = {
        **os.environ,
        "DO_NOT_TRACK": "1",
        "CODEGRAPH_MCP_TOOLS": "explore,node",
        "CODEGRAPH_INSTALL_DIR": str(TOOL_HOME / "codegraph-install"),
        "CODEGRAPH_NO_DOWNLOAD": "1",
    }
    return subprocess.run([node, str(entry), *command], cwd=ROOT, env=environment, check=False).returncode


def run_serena():
    scripts = TOOL_HOME / "serena" / ("Scripts" if os.name == "nt" else "bin")
    entry = scripts / ("serena.exe" if os.name == "nt" else "serena")
    if not entry.is_file():
        raise SystemExit("Set up the local Serena runtime using docs/dev-navigation.md.")
    environment = {
        **os.environ,
        "PATH": os.pathsep.join([str(scripts), str(NODE_MODULES / ".bin"), os.environ.get("PATH", "")]),
        "SERENA_HOME": str(TOOL_HOME / "serena-home"),
        "SERENA_USAGE_REPORTING": "false",
        "NPM_CONFIG_CACHE": str(TOOL_HOME / "npm-cache"),
        "UV_CACHE_DIR": str(TOOL_HOME / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(TOOL_HOME / "uv-python"),
    }
    command = [
        str(entry),
        "start-mcp-server",
        "--project", str(ROOT),
        "--context", str(ROOT / ".serena" / "navigation-context.yml"),
        "--agent-interface", "tools",
        "--transport", "stdio",
        "--enable-web-dashboard", "false",
        "--open-web-dashboard", "false",
        "--enable-gui-log-window", "false",
    ]
    return subprocess.run(command, cwd=ROOT, env=environment, check=False).returncode


def main(arguments):
    if arguments and arguments[0] == "codegraph":
        return run_codegraph(arguments[1:])
    if arguments == ["serena"]:
        return run_serena()
    raise SystemExit("Usage: python tools/dev_navigation.py {codegraph [command ...]|serena}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
