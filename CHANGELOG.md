# Changelog

## Unreleased

- Render assistant Markdown as escaped Telegram HTML with HTTP(S) links and
  previews disabled.
- Deliver long replies as ordered, grapheme-aware chunks. Preserve fenced-code
  whitespace across chunks and report when delivery limits truncate a reply.
- Retry only explicitly rejected chunks for formatting or bounded Telegram
  rate limits.
- Connect private Telegram conversations to Pi 1.8.0 with one global operation,
  cancellation and independent persistent sessions.
- Replace native supervision with Python subprocesses and systemd service
  cleanup. Restore the pure-Python build.
- Scaffold the Python package and the `pitgw` and `pitgw-rpc` commands.
- Add locked development tooling, Linux CI, and dependency update monitoring.
- Add the MIT license and contributor and security documentation.
