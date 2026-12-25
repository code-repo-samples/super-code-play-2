#!/usr/bin/env python3
"""User-level, non-admin setup for the Copilot k6 toolkit on Windows."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE = Path.home()
COPILOT = PROFILE / ".copilot"
TOOL = COPILOT / "k6-toolkit"
SERVER = TOOL / "server"
VENV = TOOL / ".venv"
WORK = PROFILE / "k6-workspace"


def copy_tree(source: Path, destination: Path, *, preserve_config: bool = False) -> None:
    for item in source.rglob("*"):
        rel = item.relative_to(source)
        target = destination / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if preserve_config and rel.parts and rel.parts[0].lower() == "config" and target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)


def main() -> int:
    print("Copilot k6 Toolkit - manual Windows setup (no PowerShell, no admin rights)\n")
    if os.name != "nt":
        print("This helper is intended for Windows. You can still copy the content/ and server/ folders manually.")
        return 2

    copy_tree(ROOT / "content", COPILOT)
    copy_tree(ROOT / "server", SERVER, preserve_config=True)
    WORK.mkdir(parents=True, exist_ok=True)
    # Seed config files only when they do not exist; never overwrite local settings.
    src_cfg = ROOT / "server" / "config"
    dst_cfg = SERVER / "config"
    for name in ("standard.json", "allowed_hosts.txt"):
        src, dst = src_cfg / name, dst_cfg / name
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    print(f"Copied Copilot skills/instructions to: {COPILOT}")
    print(f"Copied MCP server to:                 {SERVER}")

    try:
        if not VENV.exists():
            subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
        vpy = VENV / "Scripts" / "python.exe"
        if not vpy.exists():
            raise FileNotFoundError(f"Virtual environment Python not found: {vpy}")
        subprocess.check_call([str(vpy), "-m", "pip", "install", "-r", str(SERVER / "requirements.txt")])
        mcp_config = {
            "servers": {
                "k6-toolkit": {
                    "type": "stdio",
                    "command": str(vpy),
                    "args": [str(SERVER / "server.py")],
                    "env": {"K6_WORKDIR": str(WORK), "GCP_PROJECT": "", "SPANNER_INSTANCE": "", "SPANNER_DATABASE": ""},
                }
            }
        }
        snippet = TOOL / "mcp-snippet.json"
        snippet.write_text(json.dumps(mcp_config, indent=2) + "\n", encoding="utf-8")
        print(f"\nPython dependencies installed. MCP configuration snippet: {snippet}")
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"\nPython/MCP setup could not finish: {exc}")
        print("The skills and server files were copied. Ask IT for Python 3.10+ and approved dependencies, or use standalone .js scripts with k6.")
        print("After Python is available, rerun setup.cmd.")
        return 1

    settings_path = Path(os.environ.get("APPDATA", str(PROFILE))) / "Code" / "User" / "settings.json"
    print("\nNext steps:")
    print("1. In VS Code, open Preferences: Open User Settings (JSON).")
    print('2. Add chat.instructionsFilesLocations: {"~/.copilot/instructions": true}')
    print('3. Add chat.agentSkillsLocations: {"~/.copilot/skills": true}')
    print(f"4. Merge the 'k6-toolkit' server entry from {TOOL / 'mcp-snippet.json'} into your existing MCP config.")
    print("   Do not replace an existing mcp.json; merge the 'servers' object.")
    print(f"5. Configure approved hosts in {SERVER / 'config' / 'allowed_hosts.txt'}.")
    print(f"6. Review framework settings in {SERVER / 'config' / 'standard.json'}.")
    print("7. Restart VS Code, start the k6-toolkit MCP server, and use Copilot Agent mode.")
    print(f"\nVS Code user settings location (for reference): {settings_path}")
    print("Setup copied files only into your user profile; no administrator privileges were requested.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
