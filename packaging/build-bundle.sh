#!/usr/bin/env bash
# Build the deployment bundle from a committed tree using a locked uv export.
set -euo pipefail

[[ $# == 1 ]] || { printf '%s\n' 'Usage: packaging/build-bundle.sh COMMIT' >&2; exit 2; }
root=$(git rev-parse --show-toplevel)
commit=$(git -C "$root" rev-parse --verify "$1^{commit}")
short=$(git -C "$root" rev-parse --short "$commit")
out="$root/dist/$short"
[[ ! -e $out && ! -L $out ]] || { printf '%s\n' 'Bundle path already exists.' >&2; exit 1; }
checksum=(shasum -a 256)
if command -v sha256sum >/dev/null; then checksum=(sha256sum); fi
mkdir -p "$root/dist"
work=$(mktemp -d)
bundle=$(mktemp -d "$root/dist/.bundle.XXXXXXXX")
trap 'rm -rf -- "$work" "$bundle"' EXIT
git -C "$root" archive "$commit" | tar -xf - -C "$work"
(
    cd "$work"
    uv build --out-dir "$bundle"
    uv export --locked --format requirements-txt --no-dev --no-default-groups \
        --no-emit-project --no-header --output-file "$bundle/requirements.lock.txt"
    mkdir -p "$bundle/docs" "$bundle/packaging/systemd"
    cp docs/deployment.md "$bundle/docs/"
    cp packaging/systemd/*.service packaging/systemd/*.example.toml "$bundle/packaging/systemd/"
    cp packaging/deploy/{install,update,rollback,common}.sh "$bundle/"
    printf 'pitgw-bundle-v1\n%s\ngate=1\n' "$commit" >"$bundle/BUNDLE-INFO"
)
rm -f -- "$bundle/.gitignore"
(
    cd "$bundle"
    "${checksum[@]}" pitgw-*.whl pitgw-*.tar.gz BUNDLE-INFO requirements.lock.txt \
        docs/deployment.md packaging/systemd/* install.sh update.sh rollback.sh common.sh \
        > SHA256SUMS
    "${checksum[@]}" -c SHA256SUMS
)
mv -- "$bundle" "$out"
printf 'Deployment bundle: %s\n' "$out"
