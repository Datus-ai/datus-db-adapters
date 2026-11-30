# shellcheck shell=bash disable=SC2034
ADAPTER_NAME="mssql"
ADAPTER_PACKAGE="datus-mssql"
ADAPTER_COMPOSE="$ROOT_DIR/datus-mssql/testkit/compose.yml"
if [[ -n "${DATUS_DB_TESTKIT_ROOT:-}" ]]; then
  ADAPTER_COMPOSE="$DATUS_DB_TESTKIT_ROOT/engines/mssql/deployment/compose.yml"
fi
ADAPTER_TEST_PATH="datus-mssql/tests/integration"
ADAPTER_SERVICES=("mssql:180")

export_adapter_env() {
  export MSSQL_HOST=127.0.0.1
  export MSSQL_HOST_PORT="${MSSQL_HOST_PORT:-21433}"
  export MSSQL_PORT="$MSSQL_HOST_PORT"
  export MSSQL_USER=sa
  export DATUS_TEST_MSSQL_PASSWORD="${DATUS_TEST_MSSQL_PASSWORD:-Datus-Testkit_2022}"
  export MSSQL_PASSWORD="$DATUS_TEST_MSSQL_PASSWORD"
  export MSSQL_TRUST_SERVER_CERTIFICATE=true
}

adapter_env_summary() {
  echo "env: MSSQL_HOST=$MSSQL_HOST MSSQL_PORT=$MSSQL_PORT"
}

wait_for_adapter_client_readiness() {
  wait_for_python_connector_readiness "$ADAPTER_NAME" "$ADAPTER_PACKAGE"
}
