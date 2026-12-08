# Coding Tool Integrations

JITJAT Core exposes a pure stdlib JSON-RPC 2.0 MCP server (`jitjat mcp`) and CLI (`jitjat`). Install once:

```bash
pip install -e /path/to/jitjat-core
jitjat init --db ~/.jitjat/cortex.db
jitjat ingest /path/to/your/skills --db ~/.jitjat/cortex.db
```

---

## 1. Claude Code

Add to `~/.claude.json` or project `.mcp.json`:

```json
{
  "mcpServers": {
    "jitjat": {
      "command": "jitjat",
      "args": ["mcp", "--db", "/home/YOUR_USER/.jitjat/cortex.db"]
    }
  }
}
```

---

## 2. Cursor

Add to `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "jitjat": {
      "command": "jitjat",
      "args": ["mcp", "--db", "/home/YOUR_USER/.jitjat/cortex.db"]
    }
  }
}
```

---

## 3. Antigravity

Add to your Antigravity MCP server configuration:

```json
{
  "mcpServers": {
    "jitjat": {
      "command": "jitjat",
      "args": ["mcp", "--db", "/home/YOUR_USER/.jitjat/cortex.db"]
    }
  }
}
```

Optional `.agents/rules/jitjat.md` hook:

```markdown
Before loading large skill manuals, call `jitjat_query` with your task keywords to retrieve a <=350-token capsule. Record execution outcomes with `jitjat_feedback`.
```

---

## 4. Windsurf

Add to `~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "jitjat": {
      "command": "jitjat",
      "args": ["mcp", "--db", "/home/YOUR_USER/.jitjat/cortex.db"]
    }
  }
}
```

---

## 5. Codex CLI

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.jitjat]
command = "jitjat"
args = ["mcp", "--db", "/home/YOUR_USER/.jitjat/cortex.db"]
```

---

## 6. GitHub Copilot (VS Code)

Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "jitjat": {
      "type": "stdio",
      "command": "jitjat",
      "args": ["mcp", "--db", "${env:HOME}/.jitjat/cortex.db"]
    }
  }
}
```

---

## 7. Hermes Agent

Use the CLI directly inside Hermes tool hooks or register `jitjat mcp`:

```bash
# Retrieve <=350-token capsule as JSON in a pre-turn hook
jitjat query "$TASK_PROMPT" --db ~/.jitjat/cortex.db --json
```
