#!/usr/bin/env bash
# Read-only checks of a running Matrix-LAN installation on a real machine.
# Usage: sudo bash tools/verify-install.sh   (runtime/ is root-only; run after `start`)
# Prints one line per check: PASS / FAIL / WARN. Exit code 1 if any FAIL.
set -uo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
RUNTIME="$ROOT/runtime"
if [[ ! -r "$RUNTIME/bootstrap.private.json" ]]; then
  if [[ -d "$RUNTIME" && $EUID -ne 0 ]]; then
    echo "runtime/ is private (owned by root, mode 0700): run with sudo: sudo bash tools/verify-install.sh" >&2
  else
    echo "runtime/ not found: run prepare and start first" >&2
  fi
  exit 2
fi
[[ -f "$RUNTIME/compose.yaml" ]] || { echo "runtime/compose.yaml not found: run prepare/start first" >&2; exit 2; }
compose=(docker compose --project-directory "$RUNTIME" -f "$RUNTIME/compose.yaml")
fail=0
pass() { printf 'PASS  %s\n' "$1"; }
bad()  { printf 'FAIL  %s\n' "$1"; fail=1; }
warn() { printf 'WARN  %s\n' "$1"; }
sql()  { timeout 30 "${compose[@]}" exec -T db psql -U matrix_lan -d matrix_lan -v ON_ERROR_STOP=1 -Atc "$1" </dev/null 2>&1; }

# 1. Containers: every service of the project must be running (healthy where defined).
while read -r name state health; do
  [[ -z "$name" ]] && continue
  if [[ "$state" == running && ( -z "$health" || "$health" == healthy ) ]]; then pass "container $name $state ${health}"
  else bad "container $name state=$state health=${health:-none}"; fi
done < <(timeout 30 "${compose[@]}" ps --format '{{.Service}} {{.State}} {{.Health}}' </dev/null)

# 2. One role, one database.
roles="$(sql "SELECT string_agg(rolname, ',') FROM pg_roles WHERE rolname !~ '^pg_'")"
[[ "$roles" == matrix_lan ]] && pass "only role: matrix_lan" || bad "unexpected roles: $roles"
dbs="$(sql "SELECT string_agg(datname, ',' ORDER BY datname) FROM pg_database WHERE NOT datistemplate")"
[[ "$dbs" == matrix_lan,postgres || "$dbs" == matrix_lan ]] && pass "databases: $dbs" || bad "unexpected databases: $dbs"
loc="$(sql "SELECT datcollate FROM pg_database WHERE datname='matrix_lan'")"
[[ "$loc" == C ]] && pass "matrix_lan collation C" || bad "collation is '$loc' (Synapse requires C)"

# 3. Bridge schemas exist.
expected="email facebook imo instagram linkedin ok pinduoduo signal taobao telegram threads tiktok twitter vk wechat whatsapp"
have="$(sql "SELECT string_agg(nspname, ' ') FROM pg_namespace WHERE nspname !~ '^(pg_|information_schema|public)' AND nspname !~ '^imo_'")"
for s in $expected; do [[ " $have " == *" $s "* ]] && pass "schema $s" || bad "schema $s missing"; done

# 4. Authorization tables and Synapse tables live in public.
n="$(sql "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename LIKE 'matrix_lan_%'")"
[[ "$n" -ge 6 ]] && pass "matrix_lan_* tables in public: $n" || bad "matrix_lan_* tables in public: $n"
n="$(sql "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename IN ('users','rooms','events')")"
[[ "$n" == 3 ]] && pass "Synapse tables in public" || bad "Synapse tables missing (found $n of 3)"

# 5. Which schemas actually received tables (a bridge that never connected stays empty).
while IFS='|' read -r s t; do
  [[ -z "$s" ]] && continue
  if [[ "$t" -gt 0 ]]; then pass "schema $s has $t tables"; else warn "schema $s is empty (bridge not configured yet or not connecting)"; fi
done < <(sql "SELECT n.nspname, count(c.oid) FROM pg_namespace n LEFT JOIN pg_class c ON c.relnamespace=n.oid AND c.relkind='r' WHERE n.nspname = ANY(string_to_array('${expected// /,}', ',')) GROUP BY n.nspname ORDER BY 1" | tr -d ' ')

# 6. Bridge supervisor state as published by manager.py.
if rows="$(sql "SELECT bridge||'|'||state||'|'||health FROM matrix_lan_bridge_runtime ORDER BY bridge")" && [[ -n "$rows" ]]; then
  while IFS='|' read -r b st h; do
    case "$st/$h" in
      running/healthy) pass "bridge $b running/healthy" ;;
      running/*) warn "bridge $b running but health=$h" ;;
      configuration_required/*|stopped/*|not_prepared/*) warn "bridge $b $st (expected until configured/enabled in the admin UI)" ;;
      *) bad "bridge $b state=$st health=$h" ;;
    esac
  done <<< "$rows"
else
  bad "no rows in matrix_lan_bridge_runtime: matrix-bridges supervisor did not publish state"
fi

# 7. HTTPS entry point and setup endpoint.
read -r HOST PORT BIND < <(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["host"],d["port"],d["bind"])' "$RUNTIME/bootstrap.private.json")
if out="$(curl --fail --silent --insecure --max-time 10 --resolve "$HOST:$PORT:$BIND" "https://$HOST:$PORT/api/setup/status")"; then pass "setup status: $out"; else bad "https://$HOST:$PORT/api/setup/status not reachable"; fi
code="$(curl --silent --insecure --max-time 10 --resolve "$HOST:$PORT:$BIND" -o /dev/null -w '%{http_code}' "https://$HOST:$PORT/")"
[[ "$code" == 200 ]] && pass "Element entry page HTTP 200" || bad "Element entry page HTTP $code"
code="$(curl --silent --insecure --max-time 10 --resolve "$HOST:$PORT:$BIND" -o /dev/null -w '%{http_code}' "https://$HOST:$PORT/_matrix/client/versions")"
[[ "$code" == 200 ]] && pass "Synapse /_matrix/client/versions HTTP 200" || bad "Synapse versions HTTP $code"

# 8. Recent errors in the bridge container (secrets are masked by manager.py).
errs="$(timeout 30 "${compose[@]}" logs --no-color --tail 300 matrix-bridges </dev/null 2>&1 | grep -c -i -E 'panic|traceback|fatal|exec format error|cannot open shared object|not found' || true)"
[[ "$errs" == 0 ]] && pass "no panic/traceback/loader errors in last 300 bridge log lines" || warn "$errs suspicious lines in matrix-bridges logs: run '${compose[*]} logs --tail 300 matrix-bridges'"

echo
[[ $fail == 0 ]] && echo "RESULT: no FAIL checks" || echo "RESULT: FAIL present"
exit $fail
