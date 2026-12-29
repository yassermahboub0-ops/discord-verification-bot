"""Persistent buttons. The request ID lives in custom_id, so restarts lose nothing."""

from __future__ import annotations

import logging

import discord

from .database import ACCEPT, PENDING, REFUSE, Request

log = logging.getLogger(__name__)


class DecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"verification:(?P<action>accept|refuse):(?P<request_id>[0-9]+)",
):
    def __init__(self, action: str, request_id: int, disabled: bool = False):
        accept = action == ACCEPT
        super().__init__(
            discord.ui.Button(
                label="VERIFY" if accept else "REFUSE",
                style=discord.ButtonStyle.success if accept else discord.ButtonStyle.danger,
                custom_id=f"verification:{action}:{request_id}",
                disabled=disabled,
            )
        )
        self.action = action
        self.request_id = request_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["request_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        # Discord allows 3 seconds to acknowledge; role changes can take longer.
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except discord.HTTPException:
            log.warning("Could not acknowledge click on request %s", self.request_id)
            return
        try:
            reply = await interaction.client.manager.decide(
                interaction.guild, interaction.user, self.request_id, self.action
            )
        except Exception:
            log.exception("Decision on request %s failed", self.request_id)
            reply = "Something went wrong. Check the bot logs and try again."
        try:
            await interaction.followup.send(reply, ephemeral=True)
        except discord.HTTPException:
            log.warning("Could not reply for request %s", self.request_id)


def request_view(request: Request) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for action in (ACCEPT, REFUSE):
        view.add_item(DecisionButton(action, request.id, disabled=request.status != PENDING))
    return view
