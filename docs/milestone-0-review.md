# Outstanding deployment verification

The supported design uses systemd unit cleanup and accepts one operation
across the installation. See [the deployment guide](deployment.md) for
the supported environment and validation already performed.

Before production, qualify actual Linux peer authentication, unit resource
limits and descendant cleanup on the intended Linux host or container.
Validate Pi 1.8.0 prompt settlement, transcript restoration, aborted prompts
and trusted extension behavior. Verify Telegram polling and update
acknowledgement ordering with the supported client, including disconnects
and lost replies.
