"""Verification workflow: onboarding, decisions and recovery."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict

import discord

from . import permissions
from .database import ACCEPT, ACCEPTED, LEFT, PENDING, REFUSE, REJECTED, Database, Request
from .embeds import request_embed
from .views import request_view

log = logging.getLogger(__name__)


class VerificationManager:
    def __init__(self, db: Database, unverified_can_see: bool = True):
        self.db = db
        self.unverified_can_see = unverified_can_see
        self._guild_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._member_locks: dict[tuple[int, int], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._in_flight: set[int] = set()  # requests being decided by this process

    # Setup ----------------------------------------------------------------

    async def setup_guild(self, guild) -> permissions.Resources:
        async with self._guild_locks[guild.id]:
            resources = await permissions.ensure_resources(
                guild, self.db.get_guild_config(guild.id), self.unverified_can_see
            )
            self.db.save_guild_config(
                guild.id,
                resources.unverified.id,
                resources.member.id,
                resources.support.id,
                resources.channel.id,
            )
            return resources

    async def resources(self, guild) -> permissions.Resources:
        """Return the configured roles/channel, rebuilding them if any are missing."""
        config = self.db.get_guild_config(guild.id)
        if config:
            unverified = guild.get_role(config.unverified_role_id)
            member = guild.get_role(config.member_role_id)
            support = guild.get_role(config.support_role_id)
            channel = guild.get_channel(config.channel_id)
            if unverified and member and support and channel:
                return permissions.Resources(unverified, member, support, channel)
        return await self.setup_guild(guild)

    # Onboarding -----------------------------------------------------------

    async def onboard(self, member) -> None:
        if member.bot:
            return
        guild = member.guild
        resources = await self.resources(guild)
        async with self._member_locks[(guild.id, member.id)]:
            # Restrict first; everything else can be retried later.
            try:
                await member.add_roles(resources.unverified, reason="Awaiting verification")
            except discord.NotFound:
                return
            except discord.HTTPException:
                log.exception("Could not assign Unverified to %s in %s", member.id, guild.id)

            joined_at = member.joined_at or discord.utils.utcnow()
            record = self.db.pending_for(guild.id, member.id)
            if record and record.joined_at != joined_at:
                # Left and rejoined while the bot was offline.
                self.db.finalize(record.id, LEFT)
                await self.refresh_message(guild, record.id)
                record = None
            if record is None:
                record = self.db.create_request(
                    guild.id,
                    member.id,
                    str(member),
                    member.display_name,
                    member.created_at,
                    joined_at,
                )
            elif record.message_id:
                return  # duplicate join event
            await self.publish(guild, record)

    async def publish(self, guild, record: Request) -> None:
        resources = await self.resources(guild)
        try:
            message = await resources.channel.send(
                content=f"{resources.support.mention} new member awaiting verification: <@{record.user_id}>",
                embed=request_embed(record),
                view=request_view(record),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[resources.support]
                ),
            )
        except discord.HTTPException:
            # The record is saved; reconcile() posts it again later.
            log.exception("Could not post request %s", record.id)
            return
        self.db.set_message(record.id, resources.channel.id, message.id)

    async def refresh_message(self, guild, request_id: int) -> None:
        record = self.db.get_request(request_id)
        if record is None or record.message_id is None:
            return
        channel = guild.get_channel(record.channel_id)
        if channel is None:
            return
        try:
            await channel.get_partial_message(record.message_id).edit(
                embed=request_embed(record), view=request_view(record)
            )
        except discord.HTTPException as error:
            log.warning("Could not update message for request %s: %s", request_id, error)

    # Decisions ------------------------------------------------------------

    async def decide(self, guild, staff, request_id: int, action: str) -> str:
        if guild is None or action not in (ACCEPT, REFUSE):
            return "This action is not valid here."
        config = self.db.get_guild_config(guild.id)
        if not permissions.is_staff(staff, config):
            return "Only Support Team members and administrators can use these buttons."
        record = self.db.get_request(request_id)
        if record is None or record.guild_id != guild.id:
            return "That verification request does not exist."
        if staff.id == record.user_id:
            return "You cannot decide your own request."
        if not self.db.claim(request_id, action, staff.id, str(staff)):
            record = self.db.get_request(request_id)
            if record.status == PENDING:
                return "Another staff member is processing this request right now."
            await self.refresh_message(guild, request_id)
            return f"This request was already handled: **{record.status}**."

        self._in_flight.add(request_id)
        try:
            async with self._member_locks[(guild.id, record.user_id)]:
                reply = await self._apply(guild, staff, record, action)
                await self.refresh_message(guild, request_id)
                return reply
        finally:
            self.db.release(request_id)  # no-op once finalized
            self._in_flight.discard(request_id)

    async def _apply(self, guild, staff, record: Request, action: str) -> str:
        try:
            resources = await self.resources(guild)
            member = await guild.fetch_member(record.user_id)
            reason = f"Verification #{record.id} by {staff} ({staff.id})"
            if action == ACCEPT:
                await self._accept(resources, member, reason)
                status = ACCEPTED
            else:
                if refusal := self._kick_blocker(resources, member):
                    return refusal
                await member.kick(reason=reason)
                status = REJECTED
        except discord.NotFound as error:
            if error.code in (10007, 10013):  # unknown member / unknown user
                self.db.finalize(record.id, LEFT)
                return "That member is no longer in the server. The request was closed."
            log.warning("Request %s: Discord resource missing (%s)", record.id, error)
            return "A role or channel is missing. Run `/verification-setup`, then try again."
        except discord.Forbidden:
            return (
                "Discord refused the action. Check that the bot's role is above the member's roles "
                "and that it has Manage Roles and Kick Members. The request is still pending."
            )
        except discord.HTTPException as error:
            log.warning("Request %s: Discord API error %s", record.id, error)
            return "Discord returned an error. The request is still pending; try again shortly."
        except permissions.SetupError as error:
            return f"{error} The request is still pending."

        self.db.finalize(record.id, status, staff.id, str(staff))
        return f"<@{record.user_id}> — **{status}**."

    async def _accept(self, resources, member, reason: str) -> None:
        permissions.check_assignable(resources.member)
        await member.add_roles(resources.member, reason=reason)
        try:
            await member.remove_roles(resources.unverified, reason=reason)
        except discord.HTTPException:
            # Don't leave a half-verified member behind.
            try:
                await member.remove_roles(resources.member, reason="Rollback: verification failed")
            except discord.HTTPException:
                log.exception("Rollback failed for member %s", member.id)
            raise

    def _kick_blocker(self, resources, member) -> str | None:
        if permissions.is_admin(member):
            return "Administrators and the server owner cannot be kicked."
        if any(role.id == resources.member.id for role in member.roles):
            return (
                "That user already has the Member role (verified manually?). "
                "Kick them yourself if that is what you want."
            )
        if member.top_role >= member.guild.me.top_role:
            return "The bot's role must be above that member's highest role to kick them."
        return None

    # Departures and recovery ------------------------------------------------

    async def member_left(self, guild, user_id: int) -> None:
        async with self._member_locks[(guild.id, user_id)]:
            record = self.db.pending_for(guild.id, user_id)
            # A claimed request is being decided; decide() handles the departure.
            if record and record.claim_action is None:
                self.db.finalize(record.id, LEFT)
                await self.refresh_message(guild, record.id)

    async def reconcile(self, guild) -> None:
        """Repair state after a restart, outage or deleted resource."""
        resources = await self.resources(guild)
        for record in self.db.pending(guild.id):
            try:
                await self._reconcile_request(guild, resources, record.id)
            except discord.HTTPException:
                log.exception("Could not reconcile request %s", record.id)
        await self._onboard_missed(guild, resources)

    async def _reconcile_request(self, guild, resources, request_id: int) -> None:
        if request_id in self._in_flight:
            return
        record = self.db.get_request(request_id)
        async with self._member_locks[(guild.id, record.user_id)]:
            record = self.db.get_request(request_id)
            if record.status != PENDING or request_id in self._in_flight:
                return
            try:
                member = await guild.fetch_member(record.user_id)
            except discord.NotFound:
                member = None

            if member is None:
                if record.claim_action == REFUSE:  # stopped right after the kick
                    self.db.finalize(record.id, REJECTED, record.claimed_by, record.claimed_by_name)
                else:
                    self.db.finalize(record.id, LEFT)
                await self.refresh_message(guild, record.id)
                return

            role_ids = {role.id for role in member.roles}
            if record.claim_action:  # stale claim from a crash
                if (
                    record.claim_action == ACCEPT
                    and resources.member.id in role_ids
                    and resources.unverified.id not in role_ids
                ):  # the roles were already changed; only the record is missing
                    self.db.finalize(record.id, ACCEPTED, record.claimed_by, record.claimed_by_name)
                    await self.refresh_message(guild, record.id)
                    return
                self.db.release(record.id)
            if member.joined_at and record.joined_at != member.joined_at:
                self.db.finalize(record.id, LEFT)  # rejoined; _onboard_missed makes a new one
                await self.refresh_message(guild, record.id)
                return

            if resources.member.id not in role_ids and resources.unverified.id not in role_ids:
                await member.add_roles(resources.unverified, reason="Verification still pending")

            if record.message_id and record.channel_id == resources.channel.id:
                try:
                    await resources.channel.fetch_message(record.message_id)
                    return
                except discord.NotFound:
                    pass
            await self.publish(guild, record)

    async def _onboard_missed(self, guild, resources) -> None:
        """Onboard people who joined while the bot was offline."""
        since = self.db.get_guild_config(guild.id).gated_since
        for member in list(guild.members):
            if member.bot or not member.joined_at or member.joined_at <= since:
                continue
            if permissions.is_admin(member):
                continue
            if any(r.id in (resources.member.id, resources.support.id) for r in member.roles):
                continue
            history = self.db.history(guild.id, member.id, 1)
            if history and history[0].joined_at == member.joined_at and history[0].status != LEFT:
                continue  # already tracked for this join
            try:
                await self.onboard(member)
            except discord.HTTPException:
                log.exception("Could not onboard %s", member.id)

    async def message_deleted(self, guild, message_id: int) -> None:
        record = self.db.pending_by_message(message_id)
        if record and record.guild_id == guild.id:
            async with self._member_locks[(guild.id, record.user_id)]:
                record = self.db.get_request(record.id)
                if record.status == PENDING and record.message_id == message_id:
                    await self.publish(guild, record)
