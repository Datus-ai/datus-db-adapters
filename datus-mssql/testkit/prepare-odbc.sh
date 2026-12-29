#!/usr/bin/env bash
# Export the client shipped in the matching SQL Server image to this Linux job.
# The extracted files stay under a disposable runner directory.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
client_dir="$1"
env_file="$2"
test "$(uname -sm)" = "Linux x86_64"
mkdir -p "$client_dir/lib"
image="$(docker compose -f "$root/compose.yml" config --images)"
docker pull --platform linux/amd64 "$image" >/dev/null
id="$(docker create --platform linux/amd64 "$image")"
trap 'docker rm "$id" >/dev/null' EXIT
docker cp "$id:/opt/microsoft/msodbcsql18" "$client_dir/"
for lib in libodbc.so.2 libodbcinst.so.2 libltdl.so.7; do
  docker cp -L "$id:/usr/lib/x86_64-linux-gnu/$lib" "$client_dir/lib/$lib"
done
driver="$(find "$client_dir/msodbcsql18/lib64" -name 'libmsodbcsql-*.so*' -type f -print -quit)"
test -n "$driver"
cat > "$client_dir/odbcinst.ini" <<EOF
[ODBC Driver 18 for SQL Server]
Driver=$driver
EOF
{
  echo "ODBCSYSINI=$client_dir"
  echo "LD_LIBRARY_PATH=$client_dir/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
} >> "$env_file"
