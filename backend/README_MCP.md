# 新视界 Knowledge Map — MCP Server

`backend/mcp_server.py` exposes 12 context-free backend tools by default, plus
2 user-context tools when `KM_MCP_REQUIRE_AUTH=1`, as a
[Model Context Protocol](https://modelcontextprotocol.io/) server. External
MCP clients (Claude Desktop, Cursor, custom agents) can call our enterprise
investigation toolkit without going through the FastAPI backend.

This is the **inverse** of `app/services/mcp_bridge.py`: that consumes external
MCP servers, this server is consumed by external clients. They don't conflict.

## Quick start

```bash
cd backend
python mcp_server.py
# → starts on http://127.0.0.1:8092/mcp by default
```

Custom host/port:

```bash
KM_MCP_HOST=0.0.0.0 KM_MCP_PORT=9000 python mcp_server.py
```

## Connect from a client

### Claude Desktop / Cursor / VS Code

Add to your MCP client config (Claude Desktop's `claude_desktop_config.json` or
equivalent):

```json
{
  "mcpServers": {
    "knowledge-map": {
      "url": "http://127.0.0.1:8092/mcp",
      "transport": "http"
    }
  }
}
```

### Programmatic (mcp Python SDK)

See `backend/_probe_mcp_server.py` for a working example using the same
`streamablehttp_client` that our own `mcp_bridge.py` uses to consume external
MCP servers.

## Tool inventory

Default unauthenticated mode exposes 12 tools. Authenticated mode exposes 14
tools by adding `kb_query` and `load_reference`.

### Search & fetch (4)
- **`web_search`** — multi-engine web search (Bing/百度/搜狗/360/DuckDuckGo/SearxNG/Yandex/Tavily/Valyu/Serper auto-fallback)
- **`fetch_url`** — 4-layer fallback fetcher (HTTP → SSL-tolerant → patchright browser → search rescue), DoH bypass, SSRF protection
- **`wechat_search`** — Chinese WeChat public-account article search via Sogou
- **`wechat_fetch`** — WeChat-article-specific fetch (handles `/link` redirects + anti-bot)

### Chinese-enterprise lookups (4)
- **`aiqicha_lookup`** — registry-of-record info (legal_rep, capital, shareholders, branches)
- **`enscan_lookup`** — corporate digital footprint (App / mini-program / ICP / WeChat public accounts)
- **`xiaolanben_lookup`** — precision lookup when you have an `eid` (bypasses anti-bot)
- **`qcc_lookup`** — equity-relationship specialist via QCC

### Utility (4)
- **`get_current_time`** — current Beijing time (anchor for time-sensitive queries)
- **`calculate`** — safe expression eval (no `eval`, AST whitelist)
- **`list_skills`** — discover installed business skills
- **`generate_pptx`** — render a PPT design JSON to a downloadable `.pptx`

### Auth-gated context tools (2)

- **`kb_query`** — search the authenticated user's knowledge bases. Requires
  `KM_MCP_REQUIRE_AUTH=1` and a valid FastAPI JWT bearer token.
- **`load_reference`** — load a named reference file from a skill. Requires
  `KM_MCP_REQUIRE_AUTH=1`, a valid JWT bearer token, and explicit `skill_id`.

## Auth

Default bind is `127.0.0.1` and `KM_MCP_REQUIRE_AUTH=0`, so any process on the
same machine can call the 12 context-free tools. To enable bearer auth and the
2 user-context tools:

```bash
KM_MCP_REQUIRE_AUTH=1 JWT_SECRET=<same strong secret as FastAPI> python mcp_server.py
```

To expose publicly, set `KM_MCP_HOST=0.0.0.0` only together with
`KM_MCP_REQUIRE_AUTH=1` and a strong shared `JWT_SECRET` in `.env`.

**Don't expose without auth.** The tools call paid APIs (Tavily, Valyu, etc.)
and have rate limits. An open server invites abuse.

## Architecture

```
External MCP client                 MCP Server (port 8092)              Internal backend (port 8091)
─────────────────────                ───────────────────                  ──────────────────────────
  Claude Desktop  ┐                                                              FastAPI
  Cursor          ├──HTTP──→  FastMCP @mcp.tool wrappers                            ↓
  custom agent    ┘             ↓                                              tools/registry.py
                                ↓                                                   ↓
                          registry.execute_tool ─────────────────────────→  app/services/tools/*
                                ↓ (cache + error sanitize + ctx)             (web_search, fetch_url,
                                                                              aiqicha_lookup, ...)
```

The MCP server reuses the existing tool registry — no duplication. A bug fix
in `app/services/tools/web_search.py` automatically reaches MCP clients next
call. Same for the 5-min LRU cache and the error-sanitization layer.

## Verification

```bash
cd backend
python _probe_mcp_server.py
```

Expected output: 12 tools listed, structured responses for `get_current_time`
and `calculate`, real network results for `web_search` and `fetch_url`. With
`KM_MCP_REQUIRE_AUTH=1` and a bearer token, expect 14 tools.

## Operations

- **Logs**: stdout/stderr — pipe to a file or a process manager
- **Restart**: kill PID and rerun (no state carried, fully stateless)
- **Independent of FastAPI backend**: can restart MCP server without touching
  the main backend on port 8091

## Dogfooding (optional)

`mcp_bridge.py` (the consumer side) has a config entry for `127.0.0.1:8092/mcp`
disabled by default. To test consume-our-own-server flow:

```bash
KM_OWN_MCP_ENABLED=1 ...    # in backend/.env
```

This makes our own backend's chat / orchestrator path call the context-free tools through
MCP instead of directly. Useful for validating MCP wire-protocol changes; not
recommended for production (adds RTT for no benefit since registry is local).
