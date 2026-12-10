"""Pi v3 transcript boundaries and reconstruction references."""

import io
from pathlib import Path

import pytest

from pitgw.protocol.framing import encode_frame
from pitgw.sessions import files
from pitgw.sessions.models import UnusableTranscript

CWD = Path("/synthetic-working-dir")
PI_ID = "synthetic-pi-id"
STAMP = "2026-01-01T00:00:00.000Z"


def entry(number: int, parent: int | None, kind: str, **fields: object) -> bytes:
    return encode_frame(
        {
            "id": f"{number:08x}",
            "parentId": None if parent is None else f"{parent:08x}",
            "type": kind,
            "timestamp": STAMP,
            **fields,
        },
        4096,
    )


def header() -> bytes:
    return encode_frame(
        {
            "type": "session",
            "version": 3,
            "id": PI_ID,
            "cwd": str(CWD),
            "timestamp": STAMP,
        },
        4096,
    )


def message(number: int, parent: int | None) -> bytes:
    return entry(
        number, parent, "message", message={"role": "user", "content": "sample"}
    )


def compaction(number: int, parent: int, kept: int) -> bytes:
    return entry(
        number,
        parent,
        "compaction",
        summary="synthetic summary",
        tokensBefore=13,
        firstKeptEntryId=f"{kept:08x}",
    )


@pytest.mark.parametrize("difference", [-1, 0, 1])
@pytest.mark.parametrize("limit", ["record", "aggregate", "count"])
def test_inspection_limits_at_exact_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    difference: int,
) -> None:
    base = header()
    first = message(1, None)
    if limit == "record":
        # Pad a later record so the test cannot pass via a header rejection.
        padded = entry(2, 1, "message", message={"role": "user", "content": "x" * 250})
        payload, setting, threshold = (
            base + first + padded,
            "MAX_RECORD_BYTES",
            len(padded) - 1,
        )
        assert threshold > max(len(base), len(first))
    elif limit == "aggregate":
        payload = base + first + message(2, 1)
        setting, threshold = "MAX_TRANSCRIPT_BYTES", len(payload)
    else:
        payload = base + first + message(2, 1) + message(3, 2)
        setting, threshold = "MAX_RECORDS", 3
    monkeypatch.setattr(files, setting, threshold + difference)
    if difference < 0:
        with pytest.raises(UnusableTranscript):
            files._inspect(io.BytesIO(payload), PI_ID, CWD)
    else:
        assert len(files._inspect(io.BytesIO(payload), PI_ID, CWD)) == 64


def test_valid_compaction_and_branch_local_context_edits() -> None:
    payload = b"".join(
        (
            header(),
            message(1, None),
            message(2, 1),
            # A newer branch can summarize an abandoned leaf.
            entry(
                3, 1, "branch_summary", fromId="00000002", summary="synthetic branch"
            ),
            entry(
                4,
                3,
                "context_edit",
                targetId="00000001",
                replacement={"content": "edit"},
            ),
            compaction(5, 4, 3),
            compaction(6, 5, 6),
            # Pi's resetLeaf can create a second root. Its absent abandoned
            # leaf is encoded with the root sentinel, not an entry UUID.
            entry(7, None, "branch_summary", fromId="root", summary="another root"),
            message(8, 7),
            entry(9, 8, "context_edit", targetId="00000008", replacement=None),
        )
    )
    assert len(files._inspect(io.BytesIO(payload), PI_ID, CWD)) == 64


@pytest.mark.parametrize(
    "tail",
    [
        compaction(4, 3, 9),
        compaction(4, 3, 2),
        entry(4, 3, "context_edit", targetId="00000002", replacement=None),
        entry(4, 3, "context_edit", targetId="00000003", replacement={}),
        entry(4, 3, "context_edit", targetId="00000009", replacement=None),
        entry(4, 3, "branch_summary", fromId="00000009", summary="missing"),
    ],
)
def test_supported_records_with_malformed_or_off_branch_references(tail: bytes) -> None:
    payload = header() + message(1, None) + message(2, 1) + message(3, 1) + tail
    with pytest.raises(UnusableTranscript):
        files._inspect(io.BytesIO(payload), PI_ID, CWD)
