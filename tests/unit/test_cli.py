"""Exercise both CLI entry points without Telegram or Pi."""

from collections.abc import Callable
from importlib.metadata import version

import pytest

from pitgw.cli import gateway_main, rpc_main


@pytest.mark.parametrize(
    ("program", "main"), [("pitgw", gateway_main), ("pitgw-rpc", rpc_main)]
)
@pytest.mark.parametrize("flag", [None, "--help", "--version", "--unknown"])
def test_console_arguments(
    program: str,
    main: Callable[[], None],
    flag: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", [program] if flag is None else [program, flag])
    if flag is None:
        main()
    else:
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == (2 if flag == "--unknown" else 0)

    output = capsys.readouterr()
    if flag == "--version":
        assert output.out == f"{program} {version('pitgw')}\n"
    elif flag == "--unknown":
        assert "invalid command-line options (see --help)" in output.err
        assert "--unknown" not in output.out + output.err
    else:
        assert output.out.startswith(f"usage: {program} ")
        assert "--help" in output.out
        assert "--version" in output.out


@pytest.mark.parametrize(
    ("program", "main"), [("pitgw", gateway_main), ("pitgw-rpc", rpc_main)]
)
@pytest.mark.parametrize(
    "options",
    [
        ["--synthetic-private-value"],
        ["--unexpected=synthetic-private-value"],
        ["synthetic-private-value"],
        ["--check-config=synthetic-private-value"],
        ["--config", "--synthetic-private-value"],
    ],
)
def test_cli_parse_errors_never_echo_supplied_values(
    program: str,
    main: Callable[[], None],
    options: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", [program, *options])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "invalid command-line options (see --help)" in output.err
    assert "synthetic-private-value" not in output.out + output.err
