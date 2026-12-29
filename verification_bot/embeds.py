"""Embed rendering. Everything comes from the database, so it works after restarts."""

from __future__ import annotations

import discord
from discord.utils import escape_markdown, format_dt

from .database import ACCEPTED, LEFT, PENDING, REJECTED, Request

COLORS = {
    PENDING: discord.Color.gold(),
    ACCEPTED: discord.Color.green(),
    REJECTED: discord.Color.red(),
    LEFT: discord.Color.dark_grey(),
}


def handled_by(request: Request) -> str:
    if request.handled_by is None:
        return "—"
    return f"<@{request.handled_by}> ({escape_markdown(request.handled_by_name or 'unknown')})"


def request_embed(request: Request) -> discord.Embed:
    embed = discord.Embed(title="Verification request", color=COLORS[request.status])
    status = "LEFT (left before a decision)" if request.status == LEFT else request.status
    fields = (
        ("Username", escape_markdown(request.username)),
        ("Display name", escape_markdown(request.display_name)),
        ("User ID", f"`{request.user_id}`"),
        ("Account created", format_dt(request.account_created_at, "F")),
        ("Joined server", format_dt(request.joined_at, "F")),
        ("Status", f"**{status}**"),
        ("Requested at", format_dt(request.created_at, "F")),
        ("Handled by", handled_by(request)),
        ("Decision time", format_dt(request.decided_at, "F") if request.decided_at else "—"),
    )
    for name, value in fields:
        embed.add_field(name=name, value=value, inline=True)
    embed.set_footer(text=f"Request #{request.id}")
    return embed
