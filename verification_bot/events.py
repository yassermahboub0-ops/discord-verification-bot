"""Gateway event handling."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from . import permissions

log = logging.getLogger(__name__)


class Events(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _safely(self, guild, action: str, coroutine_factory) -> None:
        """Run a handler for an allowed guild and log failures instead of raising."""
        if guild is None or not self.bot.allows(guild.id):
            return
        try:
            await coroutine_factory()
        except permissions.SetupError as error:
            log.error("%s in guild %s: %s", action, guild.id, error)
        except discord.HTTPException:
            log.exception("%s in guild %s failed", action, guild.id)

    async def _start_guild(self, guild) -> None:
        resources = await self.bot.manager.setup_guild(guild)
        for line in resources.created:
            log.info("Guild %s: created %s", guild.id, line)
        for line in resources.warnings:
            log.warning("Guild %s: %s", guild.id, line)
        await self.bot.manager.reconcile(guild)

    @commands.Cog.listener()
    async def on_ready(self):
        log.info("Logged in as %s (%s)", self.bot.user, self.bot.user.id)
        for guild in self.bot.guilds:
            await self._safely(guild, "Startup", lambda g=guild: self._start_guild(g))

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        await self._safely(guild, "Setup", lambda: self._start_guild(guild))

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._safely(member.guild, "Onboarding", lambda: self.bot.manager.onboard(member))

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        guild = self.bot.get_guild(payload.guild_id)
        await self._safely(guild, "Departure", lambda: self.bot.manager.member_left(guild, payload.user.id))

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        async def restrict():
            config = self.bot.db.get_guild_config(channel.guild.id)
            if config and channel.id != config.channel_id:
                if role := channel.guild.get_role(config.unverified_role_id):
                    await permissions.lock_channel(channel, role)

        await self._safely(channel.guild, "Restricting new channel", restrict)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        config = self.bot.db.get_guild_config(channel.guild.id)
        if config and channel.id == config.channel_id:
            await self._safely(channel.guild, "Recovery", lambda: self._start_guild(channel.guild))

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        config = self.bot.db.get_guild_config(role.guild.id)
        if config and role.id in (
            config.unverified_role_id,
            config.member_role_id,
            config.support_role_id,
        ):
            await self._safely(role.guild, "Recovery", lambda: self._start_guild(role.guild))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        await self._safely(
            guild, "Reposting", lambda: self.bot.manager.message_deleted(guild, payload.message_id)
        )
