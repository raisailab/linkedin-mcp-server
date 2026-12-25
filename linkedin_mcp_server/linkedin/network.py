"""The authenticated member's own network: connections, invitations, followers."""

from __future__ import annotations

from typing import Any, Literal

from linkedin_mcp_server.linkedin.capture import (
    CaptureMode,
    CapturePlan,
    SectionCapture,
)
from linkedin_mcp_server.linkedin.contracts import (
    RATE_LIMITED_SECTION_TEXT,
    rate_limited_section_error,
)
from linkedin_mcp_server.linkedin.link_metadata import (
    Reference,
    classify_link,
    normalize_url,
)
from linkedin_mcp_server.linkedin.session import PageSession

NetworkSection = Literal["connections", "sent_invitations", "followers"]

_NETWORK_URL = "https://www.linkedin.com/mynetwork/"
_PAGES: dict[NetworkSection, str] = {
    "connections": "invite-connect/connections/",
    "sent_invitations": "invitation-manager/sent/",
    "followers": "network-manager/people-follow/followers/",
}
# Measured 12/2026: all three append ten rows whenever a wheel event brings the
# end near, the first two inside ``<main>`` and followers in the body. Followers
# also show a "Show more results" button, which is gone while a batch loads, so
# clicking it until it is gone stops at the first load. Some accounts get the
# first two with ten rows and a "Load more" button that the wheel does not
# trigger; the wheel loop presses that one.
_MODE = CaptureMode.PROFILE_ROWS | CaptureMode.WHEEL_LOAD

# The generic references need a label of at most 80 characters in the link. On
# these pages a connection's link wraps the name and the whole headline, and a
# sent invitation's only link is the photo, with no text at all, so most people
# would come back without a profile. The name is the first line of the link, or
# of the closest element around it that has text and holds nobody else.
_PEOPLE_JS = r"""
() => {
  const firstLine = (element) =>
    (element.innerText || '').split('\n').map((line) => line.trim()).find(Boolean) || '';
  const links = Array.from(document.querySelectorAll('main a[href*="/in/"]'));
  const holdsOthers = (element, href) =>
    links.some((link) => link.href !== href && element.contains(link));
  return links.map((link) => {
    let name = '';
    for (let at = link; at && at.tagName !== 'MAIN'; at = at.parentElement) {
      if (holdsOthers(at, link.href)) break;
      name = firstLine(at);
      if (name) break;
    }
    return { href: link.href, name };
  });
}
"""


class NetworkReader:
    """Read one list of the member's own network, newest first."""

    def __init__(self, session: PageSession, capture: SectionCapture):
        self._session = session
        self._capture = capture

    async def read_network(
        self, section: NetworkSection, max_scrolls: int = 5
    ) -> dict[str, Any]:
        """Read one network list.

        Returns:
            {url, sections: {section: text}, references: {section: [person]}},
            plus section_errors: {section: ...} when the list was cut off
            before its end (kept beside the text) or could not be read.
        """
        url = _NETWORK_URL + _PAGES[section]
        extracted = await self._capture.capture(
            url, section, CapturePlan(_MODE, max_scrolls)
        )

        result: dict[str, Any] = {"url": url, "sections": {}}
        error = extracted.error
        if extracted.text == RATE_LIMITED_SECTION_TEXT:
            error = rate_limited_section_error()
        elif extracted.text:
            result["sections"][section] = extracted.text
            if people := await self._people():
                result["references"] = {section: people}
        if error:
            result["section_errors"] = {section: error}
        return result

    async def _people(self) -> list[Reference]:
        """Everyone on the loaded page in page order, one entry per profile."""
        people: dict[str, Reference] = {}
        for row in await self._session.run_on_linkedin(_PEOPLE_JS):
            link = classify_link(normalize_url(row["href"]) or "")
            if link is None or link[0] != "person":
                continue
            person = people.setdefault(link[1], {"kind": "person", "url": link[1]})
            if row["name"]:
                person.setdefault("text", row["name"])
        return list(people.values())
