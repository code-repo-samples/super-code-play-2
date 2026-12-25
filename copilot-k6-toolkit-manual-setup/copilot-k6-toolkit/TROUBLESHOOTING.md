# Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `setup.cmd` says Python not found | Python launcher/runtime is unavailable or blocked | Ask IT for Python 3.10+; standalone k6 scripts remain an option. |
| `pip install` fails | Proxy, package index or policy blocks downloads | Ask IT to provide approved wheels/dependencies and install them in the toolkit virtual environment. Do not bypass corporate controls. |
| MCP server does not appear | Invalid MCP JSON, wrong paths, unsupported VS Code version or MCP disabled | Validate JSON, copy exact paths from `mcp-snippet.json`, restart VS Code, ask IT about MCP policy. |
| Skills do not appear | Copilot feature/version or settings path differs | Confirm `chat.agentSkillsLocations` and `chat.instructionsFilesLocations`; check current VS Code/Copilot documentation. |
| `k6` command not found | k6 is not installed or not on PATH | Ask IT for an approved k6 installation; generation/review can still work without k6. |
| Managed run is refused | Target hostname is not allowlisted | Add the approved hostname pattern to `config\allowed_hosts.txt`. Do not broaden the allowlist unnecessarily. |
| Native fallback selected | Framework files, exports, manifest or SLA entries are missing/incompatible | Read the compatibility report; add the required framework assets or use the generated native k6 script. |
| Script imports internal framework modules | Framework-backed script was moved without its dependencies | Regenerate with `generation_mode=native` or copy the full framework dependency tree. |
| Corporate laptop blocks CMD/Python too | Endpoint policy prevents local setup | Use an approved build/test machine or request IT provisioning; do not attempt to evade device controls. |
