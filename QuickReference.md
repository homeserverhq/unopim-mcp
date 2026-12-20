# Quick Reference — UnoPim MCP Server

## Build & Run
```bash
docker build -t unopim-mcp .            # Use cached build; do not use --no-cache
docker rm -f unopim-mcp 2>/dev/null
docker run -d --name unopim-mcp --network dock-ext \
    -p 9295:9295 \
    -e UNOPIM_BASE_URL="http://unopim-app:80" \
    -e UNOPIM_PUBLIC_URL="https://unopim.selfhostingbox.com" \
    -e MCP_SERVER_PORT=9295 \
    -e ALLOW_ALL_AGGREGATE=true \
    -e IS_STATEFUL=false \
    unopim-mcp:latest
sleep 3
```

No API token is stored in the MCP container. Every request forwards the caller's
`Authorization: Bearer <token>` header to UnoPim.

## Run Tests
```bash
export API_KEY="<user API token>"       # never commit this value
export MCP_URL="http://unopim-mcp:9295/mcp"   # omit to use http://localhost:9295/mcp
export MCP_SERVER_PORT=9295
python3 -m src.test_runner
```

The runner paces requests below UnoPim's 120 requests/minute limit.

## Quick Check (summary only)
```bash
python3 -m src.test_runner 2>&1 | grep -E '===|PASS|FAIL|Discovered|Summary|---|Total'
```

## Raw API Query (explore/debug)
The public hostname is required in the `Host` header because the internal hostname
is rejected by Laravel TrustHosts.

```bash
curl -sS \
  -H "Host: unopim.selfhostingbox.com" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Accept: application/json" \
  "http://unopim-app:80/api/v1/rest/locales?limit=1"
```

## Key Env Vars
| Variable | Value |
|----------|-------|
| `UNOPIM_BASE_URL` | `http://unopim-app:80` |
| `UNOPIM_PUBLIC_URL` | `https://unopim.selfhostingbox.com` |
| `MCP_SERVER_PORT` | `9295` |
| `ALLOW_ALL_AGGREGATE` | `true` during development/testing; default `false` |
| `IS_STATEFUL` | `false` (stateless is default) |

## Files
- `src/main.py` — Tool definitions, Pydantic input models, MCP entrypoint
- `src/client.py` — UnoPim API client and pagination
- `src/test_runner.py` — End-to-end MCP test harness
