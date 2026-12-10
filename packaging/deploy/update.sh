#!/bin/bash
set +x
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

[[ $# == 1 || ( $# == 3 && $2 == --adopt-stopped ) ]] ||
    die 'Usage: update.sh BUNDLE [--adopt-stopped FULL_INSTALLED_COMMIT]'
begin
verify_bundle "$1"
verify_layout "$LIVE"
verify_environment "$LIVE"
if [[ -e $PREVIOUS || -L $PREVIOUS ]]; then verify_rollback "$PREVIOUS"; fi
adopting=0
if [[ ! -e $LIVE/.pitgw-install && ! -L $LIVE/.pitgw-install ]]; then
    [[ $# == 3 && $3 =~ ^[0-9a-f]{40}$ ]] ||
        die 'Use --adopt-stopped with the existing full commit ID for first adoption.'
    require_stopped || die 'Legacy adoption requires both units stopped and their cgroups empty.'
    installed_commit=$3
    installed_gate=gate=0
    adopting=1
else
    [[ $# == 1 ]] || die 'This installation already has a recorded commit ID.'
    read_install "$LIVE"
fi
[[ $commit != "$installed_commit" ]] || die 'This commit is already installed.'
if [[ $installed_gate == gate=0 ]]; then
    require_stopped || die 'Stop both legacy units before updating.'
fi
prepare_packages
verify_compatible "$LIVE" "$WORK/candidate"
if [[ $installed_gate == gate=0 ]]; then install_gate; fi
acquire_gate
if [[ $installed_gate == gate=0 ]]; then
    require_stopped || die 'Legacy units must remain stopped during adoption.'
else
    require_live_gate
fi
if ((adopting)); then record_legacy "$installed_commit"; fi
transaction=1
stop_services || die 'Could not stop both services cleanly.'
if [[ -e $PREVIOUS || -L $PREVIOUS ]]; then
    verify_rollback "$PREVIOUS"
    mv -T -- "$PREVIOUS" "$WORK/older"
fi
mv -T -- "$LIVE" "$WORK/original"
install_env "$LIVE"
start_services || die 'The updated services did not become ready.'
publish_previous
printf 'Updated PiTGW to %s. Previous installation retained.\n' "$commit"
