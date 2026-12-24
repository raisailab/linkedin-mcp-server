"""Tests for the reader of the member's own network lists.

What the page scripts return is covered in ``tests/test_network_lists_dom.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from linkedin_mcp_server.linkedin.capture import SectionCapture
from linkedin_mcp_server.linkedin.content import PageContentReader
from linkedin_mcp_server.linkedin.contracts import (
    RATE_LIMITED_SECTION_TEXT,
    ExtractedSection,
)
from linkedin_mcp_server.linkedin.navigation import PageNavigator
from linkedin_mcp_server.linkedin.network import NetworkReader
from linkedin_mcp_server.linkedin.session import PageSession


async def _read(page, extracted: ExtractedSection, section="connections"):
    session = PageSession(page)
    capture = SectionCapture(
        session, PageNavigator(session), PageContentReader(session)
    )
    with patch.object(
        SectionCapture, "capture", new_callable=AsyncMock, return_value=extracted
    ) as mock_capture:
        result = await NetworkReader(session, capture).read_network(section)
    return result, mock_capture


@pytest.mark.parametrize(
    ("section", "path"),
    [
        ("connections", "invite-connect/connections/"),
        ("sent_invitations", "invitation-manager/sent/"),
        ("followers", "network-manager/people-follow/followers/"),
    ],
)
async def test_each_list_is_one_navigation_to_its_own_page(mock_page, section, path):
    mock_page.evaluate = AsyncMock(return_value=[])

    result, capture = await _read(mock_page, ExtractedSection("rows", []), section)

    url = f"https://www.linkedin.com/mynetwork/{path}"
    assert result == {"url": url, "sections": {section: "rows"}}
    capture.assert_awaited_once()
    assert capture.await_args.args[:2] == (url, section)


async def test_a_person_without_a_name_keeps_the_profile(mock_page):
    mock_page.evaluate = AsyncMock(
        return_value=[
            {"href": "https://www.linkedin.com/in/ACoAAB1/", "name": ""},
            {"href": "https://www.linkedin.com/in/ada/?x=1", "name": "Ada"},
            {"href": "https://www.linkedin.com/in/ada/overlay/photo/", "name": "Ada"},
        ]
    )

    result, _ = await _read(mock_page, ExtractedSection("rows", []))

    assert result["references"]["connections"] == [
        {"kind": "person", "url": "/in/ACoAAB1/"},
        {"kind": "person", "url": "/in/ada/", "text": "Ada"},
    ]


async def test_a_throttled_page_is_an_error_and_is_not_read_again(mock_page):
    mock_page.evaluate = AsyncMock(return_value=[])

    result, _ = await _read(mock_page, ExtractedSection(RATE_LIMITED_SECTION_TEXT, []))

    assert result["sections"] == {}
    assert result["section_errors"]["connections"]["error_type"] == "rate_limit"
    mock_page.evaluate.assert_not_awaited()


async def test_a_failed_page_reports_its_error(mock_page):
    error = {"error_type": "Boom", "error_message": "no page"}

    result, _ = await _read(mock_page, ExtractedSection("", [], error))

    assert result["sections"] == {}
    assert result["section_errors"] == {"connections": error}
