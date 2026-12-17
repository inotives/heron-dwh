# Connect an MCP client to heron-dwh

This guide connects MCP Inspector, Claude Desktop or Claude Code to the local
`/mcp` endpoint with a `data_analyst` Personal Access Token (PAT). It is also
the manual acceptance check for Phase 4: the client must authenticate, list
the tools, and return a market summary.

The endpoint is `http://127.0.0.1:8000/mcp` (streamable HTTP). Every request
needs `Authorization: Bearer <token>`; without it the server answers `401`.
The tools read only `mart.*` as the read-only `mcp_reader` database role, so a
client cannot change any data.

## 1. Start the stack and load data

1. Start the stack: `docker compose up -d --build` (see the README,
   [Run the stack](../README.md#run-the-stack)).
2. Make sure the warehouse has prices. Trigger an ingestion as a
   `data_engineer` (see [Ingestion jobs](../README.md#ingestion-jobs)). Each
   successful ingestion queues a `dbt build`. Wait until the dbt job is
   `SUCCESS`:

   ```sh
   curl -s "http://127.0.0.1:8000/api/v1/jobs?job_type=dbt&limit=1" -H "Authorization: Bearer $ENGINEER_PAT"
   ```

## 2. Create a data_analyst PAT

Use the seed analyst (`SEED_DATA_ANALYST_EMAIL` in `.env`), or have a
`super_admin` create a `data_analyst` user. Log in as that user with the
password-safe login in the README
([Accounts and access](../README.md#accounts-and-access)), then create a PAT
with the login JWT:

```sh
ANALYST_PAT=$(curl -sf http://127.0.0.1:8000/api/v1/auth/tokens \
    -H "Authorization: Bearer $JWT" -H 'Content-Type: application/json' \
    -d '{"name": "mcp-client", "expires_in_days": 30}' \
  | jq -r .token)
```

The token is shown only once. Treat it like a password: never commit it, and
never paste it into an issue or a chat. Revoke it when you are done
(`DELETE /api/v1/auth/tokens/<id>` with the login JWT).

## 3a. MCP Inspector

1. Run `npx @modelcontextprotocol/inspector` and open the URL it prints.
2. Set **Transport** to `Streamable HTTP` and **URL** to
   `http://127.0.0.1:8000/mcp`.
3. Under **Authentication**, add the header `Authorization` with the value
   `Bearer <ANALYST_PAT>`.
4. Click **Connect**, then **List Tools**.

## 3b. Claude Code

```sh
claude mcp add --transport http heron http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $ANALYST_PAT"
```

Run `/mcp` in Claude Code to see the server and its tools. The command stores
the header in your Claude Code configuration; remove it with
`claude mcp remove heron` when you are done.

## 3c. Claude Desktop

Claude Desktop starts local servers from `claude_desktop_config.json`. Bridge
it to the HTTP endpoint with `mcp-remote`:

```json
{
  "mcpServers": {
    "heron": {
      "command": "npx",
      "args": ["mcp-remote", "http://127.0.0.1:8000/mcp", "--header", "Authorization:${HERON_AUTH}"],
      "env": { "HERON_AUTH": "Bearer <ANALYST_PAT>" }
    }
  }
}
```

The header value goes in `env`, without a space after the colon in `args`,
because some platforms split arguments on spaces. The file now holds the
token: keep it private, and remove the entry when you no longer need it.
Restart Claude Desktop after you edit the file.

## 4. Check it works

The client must show these five tools, each with an output schema:

| Tool | Try |
| --- | --- |
| `whoami` | No arguments. Returns your id, email and role `data_analyst`. |
| `list_tracked_assets` | No arguments, or `asset_class: "crypto"`. |
| `get_price_history` | `symbol: "BTC"`; optional `start_date`, `end_date` (`YYYY-MM-DD`). |
| `get_market_summary` | `symbols: ["BTC", "AAPL"]`, or no arguments for every active asset. |
| `compare_assets` | `symbols: ["BTC", "AAPL"]`. |

Expected results:

- `get_market_summary` returns `as_of` (today, UTC) and one row per asset
  with `last_price_date`, `last_source_name`, the returns and
  `days_since_last_price`. A large `days_since_last_price` means the data is
  stale: run an ingestion.
- An unknown symbol returns the error `unknown symbol: <SYMBOL>`.
- Removing the `Authorization` header makes the connection fail with `401`.

## What the data means

- Prices are daily and cover completed UTC days only. Today appears after the
  first `dbt build` after midnight UTC.
- Each day's price comes from the source whose mapping has the lowest
  `priority`. Today only Yahoo Finance provides prices.
- Returns are fractions (`0.05` is +5%) on Yahoo's split- and
  dividend-adjusted close. After a split or dividend, older days keep the
  previous basis until an engineer reloads the history with a longer window
  (see the README, [Market data](../README.md#market-data)). Volatility is annualized with 365 days for crypto and 252 for other
  classes, and is `null` with fewer than 10 daily returns.
