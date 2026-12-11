#!/bin/bash
set +x
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

[[ $# == 0 ]] || die 'Usage: rollback.sh'
begin
verify_layout "$LIVE"
verify_environment "$LIVE"
verify_rollback "$PREVIOUS"
read_install "$LIVE"
current_gate=$installed_gate
[[ $current_gate == gate=1 ]] || require_stopped ||
    die 'Stop both legacy units before rolling back.'
read_install "$PREVIOUS"
verify_compatible "$LIVE" "$PREVIOUS"
acquire_gate
if [[ $current_gate == gate=1 ]]; then
    require_live_gate
fi
capture_service_state
[[ $current_gate == gate=1 ||
   ( $adapter_state_before == inactive && $gateway_state_before == inactive ) ]] ||
    die 'Legacy units must remain stopped during rollback.'
transaction=2
stop_services || die 'Could not stop both services cleanly.'
verify_rollback "$PREVIOUS"
mv -T -- "$LIVE" "$WORK/original"
mv -T -- "$PREVIOUS" "$LIVE"
if [[ $installed_gate == gate=0 ]]; then
    # A legacy gateway can accept work after it starts. Keep the chosen version
    # if startup fails, so recovery cannot silently stop a new legacy operation.
    publish_previous
    transaction=0
    start_services || die 'Legacy version restored. Check the service journals.'
else
    start_services || die 'The restored services did not become ready.'
    publish_previous
    verify_started_adapter || die 'Adapter invocation changed before completing rollback.'
    transaction=0
fi
printf 'Restored PiTGW commit %s.\n' "$installed_commit"
