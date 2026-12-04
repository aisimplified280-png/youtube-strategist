#!/usr/bin/env bash
set -euo pipefail

EXPECTED_PROJECT_ID="qvmilqrjgzfwxgzbwhgg"

if [[ "${GITHUB_EVENT_NAME:-}" != "workflow_dispatch" ]]; then
  echo "History reconciliation is allowed only from a manual workflow dispatch." >&2
  exit 1
fi

if [[ "${RECONCILE_EXISTING_HISTORY:-false}" != "true" ]]; then
  echo "Set reconcile_existing_history=true to run the one-time repair." >&2
  exit 1
fi

if [[ "${SUPABASE_PROJECT_ID:-}" != "$EXPECTED_PROJECT_ID" ]]; then
  echo "Refusing to repair an unexpected Supabase project." >&2
  exit 1
fi

if [[ -z "${SUPABASE_DB_URL:-}" ]]; then
  echo "Missing SUPABASE_DB_URL (IPv4 Session pooler connection string)." >&2
  exit 1
fi

# These 14 database history versions refer to migrations whose SQL files were
# later renamed with different timestamps. The live schema was verified first.
legacy_versions=(
  20261110042430
  20261111141113
  20261111141121
  20261111161655
  20261111171152
  20261114040326
  20261114040653
  20261114040801
  20261114041059
  20261125050547
  20261125051724
  20261130095449
  20261130103228
  20261201131915
)

# These 19 repository versions already match the live schema. The 14
# renamed migrations are re-registered under their current filename versions;
# the five previously-untracked migrations are recorded as already applied.
verified_existing_versions=(
  20261110000000
  20261111040000
  20261111090000
  20261111130000
  20261111170000
  20261111190000
  20261112100000
  20261114040200
  20261114041000
  20261114041100
  20261114041200
  20261125110000
  20261125123000
  20261125190000
  20261130101700
  20261201180000
  20261201213000
  20261201230000
  20261203090000
)

# Use the IPv4 Session pooler URL for PostgreSQL operations. GitHub-hosted
# runners may not have IPv6 connectivity to Supabase's direct database host.
echo "Removing only the 14 superseded migration-history version records..."
supabase migration repair "${legacy_versions[@]}" --status reverted --remote="${SUPABASE_DB_URL}" --yes

echo "Registering 19 migrations already represented in the verified live schema..."
supabase migration repair "${verified_existing_versions[@]}" --status applied --remote="${SUPABASE_DB_URL}" --yes

echo "History reconciliation commands completed."
