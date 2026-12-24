"""Tools that read the signed-in member's own network."""

import logging
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from pydantic import Field

from linkedin_mcp_server.config.schema import DEFAULT_TOOL_TIMEOUT_SECONDS
from linkedin_mcp_server.dependencies import get_ready_extractor, tool_errors
from linkedin_mcp_server.linkedin.network import NetworkSection

logger = logging.getLogger(__name__)

MaxScrolls = Annotated[int, Field(ge=1, le=20)]


async def _read(
    ctx: Context, tool_name: str, section: NetworkSection, max_scrolls: int
) -> dict[str, Any]:
    extractor = await get_ready_extractor(ctx, tool_name=tool_name)
    logger.info("Reading own %s (max_scrolls=%d)", section, max_scrolls)
    await ctx.report_progress(progress=0, total=100, message=f"Reading {section}")
    result = await extractor.read_network(section, max_scrolls)
    await ctx.report_progress(progress=100, total=100, message="Complete")
    return result


def register_network_tools(
    mcp: FastMCP, *, tool_timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS
) -> None:
    """Register the tools for the member's own network lists."""

    @mcp.tool(
        timeout=tool_timeout,
        title="Get My Connections",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"network"},
    )
    @tool_errors
    async def get_my_connections(
        ctx: Context, max_scrolls: MaxScrolls = 5
    ) -> dict[str, Any]:
        """
        List the authenticated user's own connections, most recently added first,
        each with name, headline and the date they connected.

        To see who is new, read until the dates are older than your last read;
        the whole list is rarely needed.

        Args:
            ctx: FastMCP context for progress reporting
            max_scrolls: How far to scroll (1-20, default 5). The page opens with
                about 20 people and each scroll adds 10 or more.

        Returns:
            Dict with url, sections (connections -> raw text) and references
            (connections -> one entry per person in the same order, with the
            name as text and the /in/ profile path as url).
            section_errors["connections"] of error_type "list_incomplete" means
            older connections were not loaded; everything returned is valid.
        """
        return await _read(ctx, "get_my_connections", "connections", max_scrolls)

    @mcp.tool(
        timeout=tool_timeout,
        title="Get Sent Invitations",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"network"},
    )
    @tool_errors
    async def get_sent_invitations(
        ctx: Context, max_scrolls: MaxScrolls = 5
    ) -> dict[str, Any]:
        """
        List the connection requests the authenticated user sent that are still
        pending, newest first, each with name, headline and when it was sent.
        Reads only: it never withdraws or sends an invitation.

        LinkedIn shows the time as an age ("Sent yesterday", "Sent 2 weeks ago").
        An invitation sent to an email address has no profile: it is in the text
        and not in the references.

        Args:
            ctx: FastMCP context for progress reporting
            max_scrolls: How far to scroll (1-20, default 5). The page opens with
                about 20 people and each scroll adds 10 or more.

        Returns:
            Dict with url, sections (sent_invitations -> raw text) and references
            (sent_invitations -> one entry per person in the same order, with the
            name as text and the /in/ profile path as url).
            section_errors["sent_invitations"] of error_type "list_incomplete"
            means older invitations were not loaded, so someone missing from the
            result may still be pending; everything returned is valid.
        """
        return await _read(ctx, "get_sent_invitations", "sent_invitations", max_scrolls)

    @mcp.tool(
        timeout=tool_timeout,
        title="Get My Followers",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"network"},
    )
    @tool_errors
    async def get_my_followers(
        ctx: Context, max_scrolls: MaxScrolls = 5
    ) -> dict[str, Any]:
        """
        List the people who follow the authenticated user's own profile, each
        with name and headline. Connections follow each other by default, so they
        appear here too. For a company page's followers this is the wrong tool.

        LinkedIn gives no follow date, so compare with who you already know.

        Args:
            ctx: FastMCP context for progress reporting
            max_scrolls: How far to scroll (1-20, default 5). The page opens with
                about 20 people and each scroll adds 10 or more.

        Returns:
            Dict with url, sections (followers -> raw text) and references
            (followers -> one entry per person in the same order, with the name
            as text and the /in/ profile path as url).
            section_errors["followers"] of error_type "list_incomplete" means
            more followers were not loaded; everything returned is valid.
        """
        return await _read(ctx, "get_my_followers", "followers", max_scrolls)
