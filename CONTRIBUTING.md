# Contributing to PiTGW

Read [AGENTS.md](AGENTS.md) and its linked specifications before changing
behavior. Keep changes focused, update relevant documentation and tests,
and flag any specification conflicts in the pull request.

Use the [issue tracker](https://github.com/thepixelboy/pitgw/issues) for
ordinary bugs and questions. Include the PiTGW, Python and Pi versions,
relevant deployment details, and a short description of how to reproduce
the problem. Use redacted or synthetic examples. Follow [SECURITY.md](SECURITY.md)
for vulnerability reports.

## Local checks

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked mypy
uv run --locked bandit -c pyproject.toml -r src
uv export --locked --no-emit-project -o .venv/audit-requirements.txt
uv run --locked pip-audit --strict --require-hashes --disable-pip -r .venv/audit-requirements.txt
uv build
```

Tests use synthetic data without real bot tokens, provider credentials or Pi.
The [pipe simulator](tests/fixtures/pi_rpc_simulator.py) covers deterministic
scenarios inspired by the tagged Pi 1.8.0 research. Its transcripts and
events are test fixtures. Real Pi behavior requires the separate runtime
verification described in [the lifecycle specification](docs/session-lifecycle.md).

The dependency audit queries the Python Packaging Advisory Database through
PyPI. [CI](.github/workflows/ci.yml) runs the locked checks and installs and
smoke-tests the wheel on Linux x86-64 and ARM64 with Python 3.12, 3.13, and
3.14. Run Linux-specific checks on Linux and report any relevant skips
when opening a pull request.

## Dependency changes

Update and review `uv.lock` with dependency changes. Check upstream
maintenance, Python compatibility, licensing, and vulnerabilities for the
resolved dependency graph. Run the locked checks after updating.

The Telegram runtime dependency is
[python-telegram-bot](https://pypi.org/project/python-telegram-bot/), the async
Telegram Bot API client required by the MVP. It will handle bot credentials at
runtime. It is LGPL-3.0-only and is installed separately by the package
manager. PiTGW's wheel contains its own MIT-licensed code. Review LGPL notices,
replacement rights, and source obligations before distributing any bundle
that includes the library. See [LGPL-3.0, section 4](https://www.gnu.org/licenses/lgpl-3.0.html#section4).

[markdown-it-py](https://pypi.org/project/markdown-it-py/) parses assistant
Markdown without raw HTML. PiTGW consumes its token tree and emits its own
limited Telegram markup. The maintained parser and its small URL-parsing
dependency [mdurl](https://pypi.org/project/mdurl/) are MIT-licensed and already
present in the development lock through Rich. Keep the parser updated and
audit it as part of the production dependency graph.

[graphemeu](https://pypi.org/project/graphemeu/) implements Unicode UAX #29
extended grapheme boundaries for message splitting. It is an MIT-licensed,
pure-Python fork that ships the current Unicode tables in a small wheel.
Using its segmentation covers scripts and emoji beyond the Unicode
categories exposed by the standard library. Audit Unicode-boundary
regressions when updating the locked release.

## Publication checklist

- [ ] Enable GitHub Private Vulnerability Reporting on the public repository
  and verify that **Report a vulnerability** is available to reporters.
  [GitHub configuration guide](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository)
- [ ] Set the release version, refresh `uv.lock`, and move the unreleased
  entries into a dated changelog section.
- [ ] Confirm the Linux CI matrix passes for the release revision. Verify a
  fresh systemd install and a live smoke test with Pi and Telegram on the
  target platform. [Deployment verification](docs/milestone-0-review.md)
- [ ] Build the deployment bundle from the release commit, verify its
  checksums, and generate the release SBOM for the locked runtime
  dependencies. [Deployment guide](docs/deployment.md)
