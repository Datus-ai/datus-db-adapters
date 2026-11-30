# Microsoft SQL Server for Datus

Install Microsoft ODBC Driver 18 for SQL Server on the client, then install
`datus-mssql`. Use `type: mssql` (alias `sqlserver`), a TCP host and port,
SQL login, password and database. Qualify tables with their schema in SQL.
Encryption and server certificate validation are enabled by default. The testkit
Developer container uses a self-signed certificate and explicitly opts into
`trust_server_certificate: true` for that connection.

The package includes the Agent skill `db-mssql-sql`.

From the adapter repository, run unit tests with
`uv run --package datus-mssql pytest datus-mssql/tests/unit`. With the testkit
Developer service running, set `MSSQL_HOST`, `MSSQL_PORT`, `MSSQL_USER`,
`MSSQL_PASSWORD` and the test-only `MSSQL_TRUST_SERVER_CERTIFICATE=true`, then run
`uv run --package datus-mssql pytest datus-mssql/tests/integration`.
The integration fixture creates and removes its own database. For manual TPC-H
setup run `python datus-mssql/scripts/init_tpch_data.py --database <test_database>`.
Pass `--drop` to replace just those five tables. For the official sample tests,
restore both backups with the testkit sample loader, install the matching Dosi
wheel and run `MSSQL_TEST_OFFICIAL_SAMPLES=1 python -m pytest datus-mssql/tests/samples`.

Fork PRs run the same SQL Server environment using the versioned copy in
`datus-mssql/testkit/`. Maintain the Compose file and ODBC helper in
`datus-db-testkit/engines/mssql/deployment/`, then refresh both files together
from the adapter repository root:

```sh
cp ../datus-db-testkit/engines/mssql/deployment/{compose.yml,prepare-odbc.sh} datus-mssql/testkit/
```
