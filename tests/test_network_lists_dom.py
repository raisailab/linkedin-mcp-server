"""Browser-DOM tests for the member's own network lists.

``NetworkReader`` runs whole here, in headless chromium, because the page
scripts never execute under the unit suite's mocks. Each document copies the
structure measured on the live page in 12/2026, with invented people:

* connections: two links per person, an empty photo link and one that wraps
  the name and the headline; ``<main>`` scrolls and appends ten rows at a time
* sent invitations: the photo is the only link, with no text at all, and the
  name stands beside it; ``<main>`` scrolls the same way
* followers: a photo link and a name link; the body scrolls, and a "Show more
  results" button comes and goes between loads

Every request is intercepted, so nothing leaves the machine. Skipped when
chromium is not installed; run locally after
``uv run patchright install chromium --no-shell``.
"""

from __future__ import annotations

import anyio
import pytest
from patchright.async_api import async_playwright

from linkedin_mcp_server.linkedin import capture as capture_module
from linkedin_mcp_server.linkedin.capture import SectionCapture
from linkedin_mcp_server.linkedin.content import PageContentReader
from linkedin_mcp_server.linkedin.navigation import PageNavigator
from linkedin_mcp_server.linkedin.network import NetworkReader, NetworkSection
from linkedin_mcp_server.linkedin.session import PageSession

#: One worker for every test that launches Chromium; see test_wheel_load_dom.
pytestmark = [
    pytest.mark.browser_dom,
    pytest.mark.xdist_group("browser_runtime"),
]

LONG_HEADLINE = "Building things that take a while to describe properly " * 3

CONNECTION_ROW = f"""
  `<div role="listitem" style="height:90px">
     <a href="https://www.linkedin.com/in/person-${{n}}/"><img alt=""></a>
     <a href="https://www.linkedin.com/in/person-${{n}}/">
       <p>Person ${{n}}</p><p>{LONG_HEADLINE}</p></a>
     <p>Connected on December ${{n}}, 2026</p><button>Message</button>
   </div>`"""

INVITATION_ROW = """
  `<div role="listitem" style="height:90px">
     <a href="https://www.linkedin.com/in/person-${n}/"><img alt="photo"></a>
     <div><p>Person ${n}</p><p>Head of Things</p><p>Sent yesterday</p></div>
     <button>Withdraw</button>
   </div>`"""

FOLLOWER_ROW = """
  `<li style="height:90px">
     <a href="https://www.linkedin.com/in/person-${n}?mini=1"><img alt=""></a>
     <a href="https://www.linkedin.com/in/person-${n}?mini=1">Person ${n}</a>
     <p>Head of Things</p><button>Follow</button>
   </li>`"""


def scrolling_page(row: str, total: int) -> str:
    """``<main>`` is the scroller and appends ten rows when it nears its end."""
    return f"""<!DOCTYPE html><html lang="en"><body style="margin:0">
      <main style="display:block;height:100vh;overflow-y:auto"><div id="rows"></div></main>
      <script>
        const main = document.querySelector("main");
        let n = 0;
        const add = () => {{
          for (let i = 0; i < 10 && n < {total}; i += 1) {{
            n += 1;
            document.getElementById("rows").insertAdjacentHTML("beforeend", {row});
          }}
        }};
        add(); add();
        let loading = false;
        main.addEventListener("scroll", () => {{
          if (loading || main.scrollTop + main.clientHeight < main.scrollHeight - 400) return;
          loading = true;
          setTimeout(() => {{ add(); loading = false; }}, 50);
        }});
      </script></body></html>"""


def paged_page(row: str, total: int, *, autoload: bool = True) -> str:
    """The body scrolls. Rows load near the end, and a button does the same.

    The button is gone while a batch loads, as on the live page, so its absence
    says nothing about the end of the list.
    """
    return f"""<!DOCTYPE html><html lang="en"><body>
      <main><ul id="rows"></ul><div id="end"></div></main>
      <script>
        let n = 0;
        let loading = false;
        const end = document.getElementById("end");
        const add = () => {{
          for (let i = 0; i < 10 && n < {total}; i += 1) {{
            n += 1;
            document.getElementById("rows").insertAdjacentHTML("beforeend", {row});
          }}
          end.innerHTML = n < {total} ? "<button>Show more results</button>" : "";
        }};
        const load = () => {{
          if (loading || n >= {total}) return;
          loading = true;
          end.innerHTML = "";
          setTimeout(() => {{ add(); loading = false; }}, 700);
        }};
        add(); add();
        end.addEventListener("click", load);
        if ({str(autoload).lower()}) window.addEventListener("scroll", () => {{
          if (scrollY + innerHeight >= document.body.scrollHeight - 400) load();
        }});
      </script></body></html>"""


def button_page(row: str, total: int, *, slow: int = 0, dead_after: int = 0) -> str:
    """``<main>`` scrolls, but only its "Load more" button brings ten more rows.

    Batch *slow* takes 2.5 s. From *dead_after* rows on the button does nothing.
    """
    return f"""<!DOCTYPE html><html lang="en"><body style="margin:0">
      <main style="display:block;height:100vh;overflow-y:auto">
        <div id="rows"></div><div id="end"></div></main>
      <script>
        let n = 0;
        let batch = 0;
        const end = document.getElementById("end");
        const add = () => {{
          for (let i = 0; i < 10 && n < {total}; i += 1) {{
            n += 1;
            document.getElementById("rows").insertAdjacentHTML("beforeend", {row});
          }}
          end.innerHTML = n < {total} ? "<button>Load more</button>" : "";
        }};
        add();
        end.addEventListener("click", () => {{
          if ({dead_after} && n >= {dead_after}) return;
          batch += 1;
          setTimeout(add, batch === {slow} ? 2500 : 50);
        }});
      </script></body></html>"""


PAGES: dict[NetworkSection, tuple] = {
    "connections": (scrolling_page, CONNECTION_ROW),
    "sent_invitations": (scrolling_page, INVITATION_ROW),
    "followers": (paged_page, FOLLOWER_ROW),
}


@pytest.fixture
async def dom_page(monkeypatch):
    monkeypatch.setenv("LINKEDIN_TRACE_MODE", "off")
    # Three quiet rounds end a list, so they outlast the 0.7 s a followers batch
    # takes. That batch is slower than the 0.5 s after a scroll on purpose: a
    # reader that takes the missing button for the end then stops too early.
    monkeypatch.setattr(capture_module, "_WHEEL_LOAD_PAUSE", 0.5)
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(
                channel="chromium", headless=True
            )
            page = await browser.new_page()
        except Exception as exc:  # pragma: no cover - environment dependent
            pytest.skip(f"chromium unavailable: {exc}")
        try:
            yield page
        finally:
            await browser.close()


async def read(
    page,
    section: NetworkSection,
    total: int,
    max_scrolls: int,
    html: str | None = None,
):
    build, row = PAGES[section]
    html = html or build(row, total)

    async def handle(route) -> None:
        if route.request.is_navigation_request():
            await route.fulfill(content_type="text/html", body=html)
        else:
            await route.abort()

    await page.route("**/*", handle)
    session = PageSession(page)
    capture = SectionCapture(
        session, PageNavigator(session), PageContentReader(session)
    )
    return await NetworkReader(session, capture).read_network(section, max_scrolls)


@pytest.mark.parametrize("section", list(PAGES))
async def test_every_person_comes_back_with_name_and_profile(dom_page, section):
    result = await read(dom_page, section, total=35, max_scrolls=10)

    assert result["references"][section] == [
        {"kind": "person", "url": f"/in/person-{n}/", "text": f"Person {n}"}
        for n in range(1, 36)
    ]
    assert "Person 35" in result["sections"][section]
    assert "section_errors" not in result


@pytest.mark.parametrize("section", list(PAGES))
async def test_a_list_cut_off_keeps_the_newest_and_says_so(dom_page, section):
    result = await read(dom_page, section, total=500, max_scrolls=2)

    people = result["references"][section]
    assert people[0]["url"] == "/in/person-1/"
    assert 20 < len(people) < 100
    assert result["section_errors"][section]["error_type"] == "list_incomplete"


async def test_a_list_that_stops_loading_with_its_button_is_not_complete(dom_page):
    html = paged_page(FOLLOWER_ROW, 500, autoload=False)

    result = await read(dom_page, "followers", 500, max_scrolls=10, html=html)

    assert len(result["references"]["followers"]) == 20
    assert result["section_errors"]["followers"]["error_type"] == "list_incomplete"


@pytest.mark.parametrize(
    ("section", "row"),
    [("connections", CONNECTION_ROW), ("sent_invitations", INVITATION_ROW)],
)
async def test_a_list_that_loads_by_its_button_comes_back_whole(dom_page, section, row):
    html = button_page(row, 57, slow=2)

    result = await read(dom_page, section, 57, max_scrolls=20, html=html)

    assert [person["text"] for person in result["references"][section]] == [
        f"Person {n}" for n in range(1, 58)
    ]
    assert "section_errors" not in result


@pytest.mark.parametrize(
    ("max_scrolls", "dead_after", "read_people"), [(2, 0, 30), (20, 20, 20)]
)
async def test_a_load_more_button_left_over_means_not_complete(
    dom_page, monkeypatch, max_scrolls, dead_after, read_people
):
    monkeypatch.setattr(capture_module, "_LOAD_MORE_WAIT", 1.0, raising=False)
    html = button_page(CONNECTION_ROW, 500, dead_after=dead_after)

    result = await read(dom_page, "connections", 500, max_scrolls, html=html)

    assert len(result["references"]["connections"]) == read_people
    assert result["section_errors"]["connections"]["error_type"] == "list_incomplete"


@pytest.mark.parametrize("covered", [False, True])
async def test_a_slow_list_answers_before_the_tool_is_cut_off(dom_page, covered):
    """A tool runs inside ``anyio.fail_after``, which discards everything read.

    The button brings nothing more, or something covers it and no press lands:
    each round then waits its full time.
    """
    html = button_page(CONNECTION_ROW, 500, dead_after=0 if covered else 10)
    if covered:
        html = html.replace(
            "</body>", '<div style="position:fixed;inset:0;z-index:9"></div></body>'
        )

    with anyio.fail_after(12):
        result = await read(dom_page, "connections", 500, max_scrolls=5, html=html)

    assert len(result["references"]["connections"]) == 10
    assert result["section_errors"]["connections"]["error_type"] == "list_incomplete"


async def test_an_invitation_sent_to_an_email_stays_in_the_text(dom_page):
    html = scrolling_page(INVITATION_ROW, 3).replace(
        '<div id="rows"></div>',
        '<div role="listitem"><p>ada@example.com</p><p>Sent yesterday</p></div>'
        '<div id="rows"></div>',
    )

    result = await read(dom_page, "sent_invitations", 3, max_scrolls=5, html=html)

    assert "ada@example.com" in result["sections"]["sent_invitations"]
    assert [person["text"] for person in result["references"]["sent_invitations"]] == [
        "Person 1",
        "Person 2",
        "Person 3",
    ]
