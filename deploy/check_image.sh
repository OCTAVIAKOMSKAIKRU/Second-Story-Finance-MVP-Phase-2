#!/usr/bin/env bash
# Leak ledger for the app image: every file under /app must be a tracked file we meant to ship, nothing more or less,
# and the whole image must hold no settings file, personal data, key or git history. Run from the repository root:
#   deploy/check_image.sh ss-finance:local
# Exit 0 = the ledger ties out. Needs docker and git; reads the image only.
set -euo pipefail
IMAGE="${1:?usage: deploy/check_image.sh IMAGE}"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
fail=0

cid="$(docker create "$IMAGE")"; docker export "$cid" | tar -t > "$work/all"; docker rm "$cid" > /dev/null

# 1. /app holds exactly the tracked app files, less what .dockerignore leaves out on purpose.
grep -E '^app/' "$work/all" | grep -v '/$' | sed 's#^app/##' | grep -vx 'requirements.txt' | sort > "$work/shipped"
git ls-files 2sc_finance_mvp | sed 's#^2sc_finance_mvp/##' \
  | grep -vE '^(tests/|data/|logic/bank_identifier/|config/user_rules\.json$)|(^|/)\.env|__pycache__|\.pytest_cache' | sort > "$work/expected"
extra="$(comm -23 "$work/shipped" "$work/expected")"; missing="$(comm -13 "$work/shipped" "$work/expected")"
echo "app files: $(wc -l < "$work/shipped") shipped, $(wc -l < "$work/expected") expected"
[ -z "$extra" ] || { echo "FAIL shipped but not expected:"; echo "$extra" | sed 's/^/  /'; fail=1; }
[ -z "$missing" ] || { echo "FAIL expected but not shipped:"; echo "$missing" | sed 's/^/  /'; fail=1; }

# 2. Nowhere in the image: settings files, statements or exports, rule files, private keys, git history.
# Installed libraries and the operating system's public root certificates are not ours and are skipped:
public='^(usr/local/lib/python[0-9.]+/site-packages/|usr/lib/python3/dist-packages/|etc/ssl/certs/|usr/share/ca-certificates/|usr/lib/ssl/cert\.pem$)'
ours="$(grep -vE "$public" "$work/all")"
hits="$(echo "$ours" | grep -iE '(^|/)\.env($|\.)|(^|/)user_[0-9]+\.json$|(^|/)user_rules\.json$|\.(pdf|csv|xlsx|ofx|qif)$|id_rsa|id_ed25519|credentials\.json|(^|/)\.git/' || true)"
key_hits="$(echo "$ours" | grep -iE '\.(pem|key|p12|pfx|crt)$' || true)"
[ -z "$hits$key_hits" ] || { echo "FAIL sensitive files in the image:"; printf '%s\n%s\n' "$hits" "$key_hits" | sed '/^$/d; s/^/  /'; fail=1; }

# 3. No setting that looks secret is baked in, and the app does not run as root.
envs="$(docker image inspect "$IMAGE" --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1)"
secret_env="$(echo "$envs" | grep -iE 'pass|secret|token|pepper|^DB_|^SS_ANALYTICS|credential|_KEY$' | grep -vx 'GPG_KEY' || true)"
[ -z "$secret_env" ] || { echo "FAIL settings baked into the image: $secret_env"; fail=1; }
user="$(docker image inspect "$IMAGE" --format '{{.Config.User}}')"
[ -n "$user" ] && [ "$user" != "root" ] && [ "$user" != "0" ] || { echo "FAIL the image runs as root"; fail=1; }

[ "$fail" = 0 ] && echo "PASS the image ledger ties out" || exit 1
