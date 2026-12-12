# Changelog

## 0.1.0 - 2026-12-12

- Connect authorized private Telegram chats to Pi Agent 1.8.0 with
  independent persistent sessions, new-session creation and cancellation.
  Run one operation at a time across the installation. Configure the
  provider and model in Pi.
- Install, adopt, update and roll back managed systemd deployments with
  checksum-verified bundles. Preserve configuration, credentials, persistent
  data, runtime service state and boot enablement across updates, rollback
  and automatic recovery. Support a standard update after rollback to an
  adopted version.
- Wait for Pi's native retries to settle within the existing execution
  deadline. Report startup, RPC, provider and transcript failures with
  bounded, allowlisted diagnostics.
- Show a typing indicator for admitted prompts while Pi works.
- Deliver eligible HTTPS Markdown images as native Telegram photos, with
  captions and text-link fallback after an explicit photo rejection.
- Render assistant Markdown as escaped Telegram HTML with HTTP(S) links and
  previews disabled.
- Deliver long replies as ordered, grapheme-aware chunks. Preserve fenced-code
  whitespace across chunks and report when delivery limits truncate a reply.
- Retry only explicitly rejected chunks for formatting or bounded Telegram
  rate limits.
- Ship the pure-Python `pitgw` and `pitgw-rpc` commands under the MIT license.
  Run the Telegram gateway and Pi RPC adapter as separate unprivileged
  systemd services, with Python subprocess supervision and systemd cleanup.
