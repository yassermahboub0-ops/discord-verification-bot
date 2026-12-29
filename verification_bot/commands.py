"""Slash commands. Every reply is ephemeral and every command checks authorization."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown, format_dt

from . import permissions
from .database import ACCEPTED, LEFT, PENDING, REJECTED
from .embeds import handled_by, request_embed

log = logging.getLogger(__name__)


class VerificationCommands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or not self.bot.allows(interaction.guild.id):
            await interaction.response.send_message("Not available here.", ephemeral=True)
            return False
        config = self.bot.db.get_guild_config(interaction.guild.id)
        if not permissions.is_staff(interaction.user, config):
            await interaction.response.send_message(
                "Only Support Team members and administrators can use this.", ephemeral=True
            )
            return False
        return True

    @app_commands.command(
        name="verification-setup", description="Create or repair verification roles and channel"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def setup_command(self, interaction: discord.Interaction):
        if not permissions.is_admin(interaction.user):
            await interaction.response.send_message("Administrators only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            resources = await self.bot.manager.setup_guild(interaction.guild)
            await self.bot.manager.reconcile(interaction.guild)
        except permissions.SetupError as error:
            await interaction.followup.send(f"Setup failed: {error}", ephemeral=True)
            return
        except discord.Forbidden:
            await interaction.followup.send(
                "Setup failed: Discord denied access. Move the bot's role higher, and make sure the bot "
                "can see and manage #verification if that channel already existed.",
                ephemeral=True,
            )
            return
        lines = [
            "Setup complete.",
            f"Roles: {resources.unverified.mention}, {resources.member.mention}, {resources.support.mention}",
            f"Channel: {resources.channel.mention}",
            "Created: " + (", ".join(resources.created) or "nothing (already in place)"),
            *[f"⚠️ {warning}" for warning in resources.warnings[:10]],
            "Assign the Support Team role to your staff yourself.",
        ]
        await interaction.followup.send("\n".join(lines)[:2000], ephemeral=True)

    @app_commands.command(name="verification-status", description="Health of the verification system")
    @app_commands.guild_only()
    async def status_command(self, interaction: discord.Interaction):
        guild = interaction.guild
        config = self.bot.db.get_guild_config(guild.id)
        if config is None:
            await interaction.response.send_message(
                "Not set up yet. Run `/verification-setup`.", ephemeral=True
            )
            return
        lines = []
        for label, role_id, assignable in (
            ("Unverified", config.unverified_role_id, True),
            ("Member", config.member_role_id, True),
            ("Support Team", config.support_role_id, False),
        ):
            role = guild.get_role(role_id)
            if role is None:
                lines.append(f"❌ {label} role missing")
                continue
            try:
                if assignable:
                    permissions.check_assignable(role)
                lines.append(f"✅ {label}: {role.mention}")
            except permissions.SetupError as error:
                lines.append(f"❌ {error}")
        channel = guild.get_channel(config.channel_id)
        lines.append(f"✅ Channel: {channel.mention}" if channel else "❌ Channel missing")
        missing = permissions.missing_bot_permissions(guild)
        lines.append(f"❌ Bot is missing: {', '.join(missing)}" if missing else "✅ Bot permissions")
        unverified = guild.get_role(config.unverified_role_id)
        if unverified:
            visible = [
                c
                for c in guild.channels
                if c.id != config.channel_id and c.overwrites_for(unverified).view_channel is not False
            ]
            if visible:
                names = ", ".join(c.name for c in visible[:10])
                lines.append(f"⚠️ {len(visible)} channel(s) not restricted for Unverified: {names}")
            else:
                lines.append("✅ All other channels are restricted for Unverified")
        counts = self.bot.db.counts(guild.id)
        lines.append(" · ".join(f"{s}: {counts.get(s, 0)}" for s in (PENDING, ACCEPTED, REJECTED, LEFT)))
        await interaction.response.send_message("\n".join(lines)[:2000], ephemeral=True)

    @app_commands.command(name="verification-info", description="Verification records for a member")
    @app_commands.describe(member="Member (or user who has left)")
    @app_commands.guild_only()
    async def info_command(self, interaction: discord.Interaction, member: discord.User):
        records = self.bot.db.history(interaction.guild.id, member.id)
        if not records:
            await interaction.response.send_message("No verification record for that user.", ephemeral=True)
            return
        older = "\n".join(
            f"#{r.id} {r.status} · {format_dt(r.created_at, 'd')} · {handled_by(r)}" for r in records[1:]
        )
        await interaction.response.send_message(
            content=f"Earlier requests:\n{older}" if older else None,
            embed=request_embed(records[0]),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="verification-pending", description="List pending verification requests")
    @app_commands.guild_only()
    async def pending_command(self, interaction: discord.Interaction):
        records = self.bot.db.pending(interaction.guild.id)
        if not records:
            await interaction.response.send_message("No pending requests. 🎉", ephemeral=True)
            return
        lines = [f"**{len(records)} pending** (oldest first)"]
        for record in records:
            link = (
                f" · [open](https://discord.com/channels/{record.guild_id}/{record.channel_id}/{record.message_id})"
                if record.message_id
                else " · not posted yet"
            )
            line = (
                f"#{record.id} <@{record.user_id}> ({escape_markdown(record.username)}) · "
                f"{format_dt(record.created_at, 'R')}{link}"
            )
            if len("\n".join(lines + [line])) > 1900:
                lines.append(f"…and {len(records) - len(lines) + 1} more")
                break
            lines.append(line)
        await interaction.response.send_message(
            "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    async def cog_app_command_error(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.CheckFailure):
            return  # already answered by interaction_check
        log.error("Command failed", exc_info=error)
        message = "Something went wrong. Check the bot logs."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            log.warning("Could not report the command error")
