# Microsoft SQL Server for Datus

Install Microsoft ODBC Driver 18 for SQL Server on the client, then install
`datus-mssql`. Use `type: mssql` (alias `sqlserver`), a TCP host and port,
SQL login, password and database. Qualify tables with their schema in SQL.
Encryption and server certificate validation are enabled by default. If the TCP
address differs from the name on the server certificate, set
`hostname_in_certificate` to the expected certificate name. The testkit
Developer container uses a self-signed certificate and explicitly opts into
`trust_server_certificate: true` for that connection.

The package includes the Agent skill `db-mssql-sql`.

From the adapter repository, run unit tests with
`uv run --package datus-mssql --with pytest python -m pytest datus-mssql/tests/unit`. To start the bundled Developer fixture and run the integration suite from the repository root:

```bash
export DATUS_TEST_MSSQL_PASSWORD="Aa1_$(openssl rand -hex 16)"
docker compose -p datus-mssql-local -f datus-mssql/testkit/compose.yml up -d --wait
export MSSQL_HOST=127.0.0.1 MSSQL_USER=sa MSSQL_TRUST_SERVER_CERTIFICATE=true
export MSSQL_PORT="$(docker compose -p datus-mssql-local -f datus-mssql/testkit/compose.yml port mssql 1433 | sed 's/.*://')"
export MSSQL_PASSWORD="$DATUS_TEST_MSSQL_PASSWORD"
uv run --package datus-mssql --with pytest python -m pytest datus-mssql/tests/integration
docker compose -p datus-mssql-local -f datus-mssql/testkit/compose.yml down -v
```

For verified TLS and a hostname-rejection check, run `python -m ci.run_tls_integration_tests mssql` from the repository root. The TLS suite trusts a temporary CA only for its client process.

The integration fixture creates and removes its own database. For manual TPC-H
setup run `python datus-mssql/scripts/init_tpch_data.py --database <test_database>`.
Pass `--drop` to replace just those five tables. For the official sample tests,
restore both backups with the testkit sample loader, install the matching Dosi
wheel and run `MSSQL_TEST_OFFICIAL_SAMPLES=1 python -m pytest datus-mssql/tests/samples`.

Local runs and the integration jobs in the merge queue, scheduled and manual
workflows use the versioned fixture in `datus-mssql/testkit/`. Maintain the Compose file and ODBC helper in
`datus-db-testkit/engines/mssql/deployment/`, then refresh both files together
from the adapter repository root:

```sh
cp ../datus-db-testkit/engines/mssql/deployment/{compose.yml,prepare-odbc.sh} datus-mssql/testkit/
```
