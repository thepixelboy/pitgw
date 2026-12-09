"""Console entry points for the PiTGW scaffold."""

from argparse import ArgumentParser
from importlib.metadata import version


def _run_cli(program: str, description: str) -> None:
    parser = ArgumentParser(prog=program, description=description)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('pitgw')}"
    )
    parser.parse_args()
    parser.print_help()


def gateway_main() -> None:
    """Run the Telegram gateway command-line scaffold."""
    _run_cli("pitgw", "PiTGW Telegram gateway (development scaffold).")


def rpc_main() -> None:
    """Run the RPC adapter command-line scaffold."""
    _run_cli("pitgw-rpc", "PiTGW RPC adapter (development scaffold).")
