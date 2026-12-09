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
        assert "unrecognized arguments: --unknown" in output.err
    else:
        assert output.out.startswith(f"usage: {program} ")
        assert "--help" in output.out
        assert "--version" in output.out
