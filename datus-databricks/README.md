# datus-databricks

Databricks SQL warehouse adapter for Datus.

## Installation

```bash
pip install datus-databricks
```

This will automatically install the required dependencies:

- `datus-db-core`
- `datus-sqlalchemy`
- `databricks-sql-connector`
- `databricks-sqlalchemy`
- `databricks-sdk`

## Configuration

The adapter is registered when the package is installed. Point it at a SQL warehouse.

### Namespace mapping

Unity Catalog has two levels above a table: catalog → schema → table. Datus has three: catalog → database → schema → table. This adapter maps them as:

| Datus | Databricks |
|---|---|
| `catalog` | Unity Catalog catalog |
| `database` / config `schema` | Unity Catalog schema |
| `schema` | unused |

So `get_databases()` runs `SHOW SCHEMAS` and returns Unity Catalog schemas. There is no third namespace, so `get_schemas()` always returns `[]`.

Both `catalog` and `schema` are optional. You can set either one independently.
The adapter uses the SQL warehouse session defaults for omitted values when running SQL and listing tables.

Configure the datasource under `agent.services.datasources`. For an unattended application use a
service principal with permission to use the warehouse and read the target catalog/schema.

```yaml
agent:
  services:
    datasources:
      analytics:
        type: databricks
        host: adb-0000000000000000.azuredatabricks.net
        warehouse_id: "0123456789abcdef"
        catalog: main
        schema: analytics
        auth_mode: oauth_m2m
        client_id: ${DATABRICKS_CLIENT_ID}
        client_secret: ${DATABRICKS_CLIENT_SECRET}
```

For an interactive user replace the three authentication fields with
`auth_mode: oauth_profile` and `profile: dev`. For a personal access token use
`auth_mode: access_token` and `access_token: ${DATABRICKS_TOKEN}`. Configure only the credentials
for the selected mode. Both OAuth paths obtain fresh credentials as needed.

Instead of `warehouse_id`, you can copy the SQL warehouse HTTP path into `http_path`.
The Python connector also accepts cluster HTTP paths; native metric execution requires a SQL warehouse.

`timeout_seconds` defaults to 120 because a serverless warehouse may spend most of the first call waking up.

## Run SQL

Installing the adapter also makes the [Databricks SQL skill](datus_databricks/skills/db-databricks-sql/SKILL.md)
available to Agent nodes bound to this datasource. It covers identifier quoting, namespace selection,
window queries with `QUALIFY`, and Delta Lake upserts.

Generated statements go through `execute()`. The adapter classifies each statement and runs the kinds it supports:

- **Read:** `SELECT`, `SHOW`, `EXPLAIN`
- **Write:** `INSERT`, `UPDATE`, `DELETE`, `MERGE`
- **Structure:** `CREATE`, `DROP`, `ALTER`
- **Session state:** `SET`, `USE CATALOG`, `USE SCHEMA`

Each statement is sent to the SQL warehouse. Databricks applies the change when the statement succeeds.

The warehouse reports native metric views as `METRIC_VIEW` in `INFORMATION_SCHEMA.TABLES`.
Discovery includes them in the view list with their `WITH METRICS LANGUAGE YAML` definitions.
Automatic sampling skips them, including when a caller names the view explicitly. Query a measure
with `MEASURE(measure_name)` and group by the desired dimensions. Ordinary views and materialized
views support row sampling. [Query metric views](https://docs.databricks.com/aws/en/uc-semantics/metric-views/query)
For `hive_metastore`, the adapter lists permanent tables and views using `SHOW TABLES` and `SHOW VIEWS`.
On a warehouse without Unity Catalog, omit `catalog`. The adapter uses the
session schema or your configured `schema`, and addresses tables as `schema.table`.
An existing `catalog: hive_metastore` setting works with the same two-part names.
On a Unity Catalog warehouse, Hive tables keep their three-part names.

## Set up a CLI profile

Do this once on the machine that will run Datus, as the same OS user. The adapter reads that user's Databricks CLI cache. It does not load a `.env` file and it does not store the token.

1. Install the [Databricks CLI](https://docs.databricks.com/en/dev-tools/cli/install.html) 0.207.1 or newer and confirm it is on your `PATH`:

   ```bash
   databricks --version
   ```

2. If this network needs an HTTP proxy, export it in the same shell before logging in. The CLI uses these variables for the browser login and for later token refresh. Skip this step on a network that reaches the workspace directly.

   ```bash
   export ALL_PROXY=http://proxy.example.com:8888
   export HTTP_PROXY=$ALL_PROXY
   export HTTPS_PROXY=$ALL_PROXY
   export http_proxy=$ALL_PROXY
   export https_proxy=$ALL_PROXY
   ```

3. Log in to the workspace. `--host` is the workspace URL. `--profile` is the name you will put in the Datus config. Pick any name. `dev` matches the example above.

   ```bash
   databricks auth login \
     --host https://adb-0000000000000000.azuredatabricks.net \
     --profile dev
   ```

   A browser opens. Finish the sign-in there. The CLI writes the profile to `~/.databrickscfg` and the refresh token to its cache under your home directory.

4. Confirm the profile is usable. The `Valid` column must be `YES`.

   ```bash
   databricks auth profiles
   ```

   ```text
   Name  Host                                                     Valid
   dev   https://adb-0000000000000000.azuredatabricks.net         YES
   ```

5. Use that profile name in the datasource config. `host` there is the same workspace hostname without `https://`.

Start Datus from a process that can read this home directory. If you exported a proxy for the login, export the same variables for the Datus process. The SDK and the SQL connector read `HTTPS_PROXY` and `ALL_PROXY` from the environment. A proxy set only in one terminal does not apply to an app launched another way.

When `databricks auth profiles` shows `NO`, or a later call reports an invalid refresh token, run `databricks auth login` again in a shell that already has the proxy variables set.

## Testing

From the adapter directory run `python -m pytest tests/unit`. For a real SQL Warehouse export
`DATABRICKS_HOST`, `DATABRICKS_WAREHOUSE_ID`, `DATABRICKS_CATALOG` and `DATABRICKS_AUTH_MODE`.
Use `DATABRICKS_TOKEN` for PAT, `DATABRICKS_CONFIG_PROFILE` for CLI OAuth, or
`DATABRICKS_CLIENT_ID` and `DATABRICKS_CLIENT_SECRET` for M2M.
Run `python -m pytest tests/integration -m integration`. The identity needs warehouse use
and permission to create a temporary schema inside the catalog selected by `DATABRICKS_CATALOG`. The tests remove
their schema after completion. To keep sample data in your own schema, run
`python scripts/init_tpch_data.py --schema <test_schema>`. Use `--host`, `--warehouse-id` or
`--http-path`, and `--catalog` to override the environment for one run. For CLI OAuth, add
`--auth-mode oauth_profile --profile <profile>`. For M2M, use `--auth-mode oauth_m2m --client-id <id>`
with `DATABRICKS_CLIENT_SECRET`. Run the script with `--help` for all options.
