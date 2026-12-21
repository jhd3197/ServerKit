#!/usr/bin/env bash
# Installs systemd services and changes /opt. Never run on a developer host.
set -euo pipefail
[[ "${RUNNER_ENVIRONMENT:-}" == github-hosted && ! -e /opt/serverkit ]] || {
    echo "Requires a fresh GitHub-hosted runner" >&2
    exit 1
}

candidate="v$(tr -d '[:space:]' < VERSION)"
archive="serverkit-$candidate-linux-amd64.tar.gz"
test -s "$archive"
sha256sum -c checksums.txt
digest="$(sha256sum "$archive" | cut -d' ' -f1)"
tags="$(gh release list --repo "$GITHUB_REPOSITORY" --exclude-drafts --exclude-pre-releases \
    --limit 20 --json tagName --jq '.[].tagName')"
baseline=""
while IFS= read -r tag; do
    if [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && "$tag" != "$candidate" ]]; then
        baseline="$tag"
        break
    fi
done <<< "$tags"
[[ -n "$baseline" && "$baseline" != "$candidate" ]] || {
    echo "No distinct stable release available" >&2
    exit 1
}
previous="$(mktemp -d)"
prior_archive="serverkit-$baseline-linux-amd64.tar.gz"
gh release download "$baseline" --repo "$GITHUB_REPOSITORY" --dir "$previous" \
    -p "$prior_archive" -p checksums.txt
unset GH_TOKEN
(cd "$previous" && test -s "$prior_archive" && sha256sum -c --ignore-missing checksums.txt)

check_install() {
    test "v$(tr -d '[:space:]' < /opt/serverkit/VERSION)" = "$1"
    curl -fsS --retry 30 --retry-delay 2 --retry-all-errors --max-time 5 \
        http://127.0.0.1:5000/api/v1/system/health >/dev/null
    # An account created by the baseline installer must still work after the
    # switch. Keep this runner-only fixture and the response out of logs.
    FIXTURE_PASSWORD="$fixture_password" python3 - <<'PY'
import json, os, urllib.request
body = json.dumps({"email": "candidate@example.com", "password": os.environ["FIXTURE_PASSWORD"]})
request = urllib.request.Request("http://127.0.0.1:5000/api/v1/auth/login",
                                 data=body.encode(), headers={"Content-Type": "application/json"})
with urllib.request.urlopen(request, timeout=15) as response:
    assert response.status == 200 and json.load(response)["user"]["username"] == "candidate"
PY
}

echo "Rehearsing $baseline -> $candidate, SHA256 $digest"
fixture_password="Release-$(openssl rand -hex 18)!7"
sudo env PATH="$PATH" INSTALL_FROM_RELEASE=1 SERVERKIT_SKIP_SSL=1 \
    SERVERKIT_ADMIN_EMAIL=candidate@example.com SERVERKIT_ADMIN_PASSWORD="$fixture_password" \
    SERVERKIT_OFFLINE_TARBALL="$previous/$prior_archive" bash install.sh
check_install "$baseline"
db=/opt/serverkit/backend/instance/serverkit.db
sudo test -s "$db"
# A real parent/child binding survives the switch. Commit the fixture before
# handing the running install to the updater, then reconnect after cutover.
sudo python3 - "$db" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("PRAGMA foreign_keys=ON")
    db.executemany("INSERT INTO server_groups (id, name, parent_id) VALUES (?, ?, ?)", [
        ("e5579322-8df0-421e-b498-96ef0aa34a81", "upgrade-root", None),
        ("172e442a-a159-4233-a365-3e17ddb04072", "upgrade-child", "e5579322-8df0-421e-b498-96ef0aa34a81"),
    ])
    print("Baseline migration", db.execute("SELECT version_num FROM alembic_version").fetchone()[0])
PY

sudo env PATH="$PATH" SERVERKIT_NO_SELF_UPDATE=1 SERVERKIT_OFFLINE_TARBALL="$PWD/$archive" \
    bash scripts/update.sh --force --release "$candidate"
check_install "$candidate"
sudo /opt/serverkit/venv/bin/python - "$db" <<'PY'
import sqlite3, sys
from alembic.script import ScriptDirectory
heads = set(ScriptDirectory("/opt/serverkit/backend/migrations").get_heads())
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    actual = {r[0] for r in db.execute("SELECT version_num FROM alembic_version")}
    assert actual and actual == heads, (actual, heads)
    rows = db.execute("""SELECT c.id, p.id FROM server_groups c
        JOIN server_groups p ON c.parent_id = p.id
        WHERE c.name = 'upgrade-child' AND p.name = 'upgrade-root'""").fetchall()
    assert rows == [("172e442a-a159-4233-a365-3e17ddb04072", "e5579322-8df0-421e-b498-96ef0aa34a81")], rows
    print("Verified migration heads", sorted(heads))
PY
printf 'Passed %s → %s on SQLite. Verified health, login, migration heads, integrity and group UUIDs. Candidate SHA256 `%s`.\n' \
    "$baseline" "$candidate" "$digest" >> "$GITHUB_STEP_SUMMARY"
