# Outstanding deployment verification

The earlier two-service containment design was archived before the functional
MVP. The supported design now uses systemd unit cleanup and one operation
globally. Historical research and tests for the prior architecture are
available on the local archive branch.

Before production, qualify actual Linux peer authentication, unit resource
limits and descendant cleanup on Debian and unprivileged Proxmox LXC.
Validate Pi 1.8.0 prompt settlement, transcript restoration, aborted prompts
and trusted extension behavior. Verify Telegram polling and update
acknowledgement ordering with the supported client, including disconnects
and lost replies.
