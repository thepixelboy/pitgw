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
    adopting=1
else
    [[ $# == 1 ]] || die 'This installation already has a recorded commit ID.'
    read_install "$LIVE"
fi
[[ $commit != "$installed_commit" ]] || die 'This commit is already installed.'
prepare_packages
verify_compatible "$LIVE" "$WORK/candidate"
if ((adopting)); then install_gate; fi
acquire_gate
if ((!adopting)) && [[ $installed_gate == gate=1 ]]; then
    require_live_gate
fi
capture_service_state
if ((adopting)); then
    [[ $adapter_state_before == inactive && $gateway_state_before == inactive ]] ||
        die 'Legacy units must remain stopped during adoption.'
    record_legacy "$installed_commit"
fi
# An adopted adapter without lock support is quiesced by stopping both units.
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
verify_started_adapter || die 'Adapter invocation changed before completing the update.'
transaction=0
printf 'Updated PiTGW to %s. Previous installation retained.\n' "$commit"
