"""The setup failure of a notes publication logs a cleaned tool name (#756)."""

from __future__ import annotations

import logging

import pytest
from cfactory import mcp


def test_the_tool_name_is_cleaned(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(mcp, "_NOTES_PUBLICATION_NAMES", {"a\nb"})
    with caplog.at_level(logging.WARNING):
        mcp._tool_call_error("a\nb", RuntimeError("x"), 1)
    [record] = caplog.records
    assert "notes publication setup failed" in record.getMessage()
    assert "\n" not in record.getMessage()
