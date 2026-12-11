# Changelog

## Unreleased

- Install, adopt, update and roll back managed systemd deployments with
  checksum-verified bundles. Preserve configuration and session state and
  allow a standard update after rollback to an adopted version.
- Show a typing indicator for admitted prompts while Pi works.
- Deliver eligible HTTPS Markdown images as native Telegram photos, with
  captions and text-link fallback after an explicit photo rejection.
- Render assistant Markdown as escaped Telegram HTML with HTTP(S) links and
  previews disabled.
- Deliver long replies as ordered, grapheme-aware chunks. Preserve fenced-code
  whitespace across chunks and report when delivery limits truncate a reply.
- Retry only explicitly rejected chunks for formatting or bounded Telegram
  rate limits.
- Connect private Telegram conversations to Pi 1.8.0 with one global operation,
  cancellation and independent persistent sessions. Authorize numeric Telegram
  user IDs, and let administrators configure the model and provider in Pi.
- Replace native supervision with Python subprocesses and systemd service
  cleanup. Restore the pure-Python build.
- Scaffold the Python package and the `pitgw` and `pitgw-rpc` commands.
- Add locked development tooling, Linux CI, and dependency update monitoring.
- Add the MIT license and contributor and security documentation.
