# Manual file map

| Package path | Purpose | Manual destination |
|---|---|---|
| `content/skills/` | Copilot slash skills | `%USERPROFILE%\.copilot\skills\` |
| `content/instructions/` | Copilot instruction files | `%USERPROFILE%\.copilot\instructions\` |
| `server/` | MCP server, generator, reviewers, config | `%USERPROFILE%\.copilot\k6-toolkit\server\` |
| `server/config/allowed_hosts.txt` | Host allowlist | Same relative path under installed server |
| `server/config/standard.json` | Framework/profile defaults | Same relative path under installed server |
| `setup.cmd` | CMD-based user-level setup | Run from extracted package |
| `verify.cmd` | Basic local environment verification | Run after setup |
| `NATIVE_K6_ONLY.md` | Running copied JS without MCP | Read when toolkit setup is blocked |

The helper does not require administrator rights, but it cannot override organizational restrictions on Python, package installation, VS Code extensions, Copilot Agent mode, MCP servers, or k6.
