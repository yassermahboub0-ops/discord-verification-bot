"""Roles, the #verification channel, channel overwrites and authorization checks."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import discord

from .database import GuildConfig

log = logging.getLogger(__name__)

UNVERIFIED = "Unverified"
MEMBER = "Member"
SUPPORT = "Support Team"
CHANNEL = "verification"

# Roles handed out (or gating newcomers) must never carry these.
DANGEROUS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_messages",
    "manage_webhooks",
    "kick_members",
    "ban_members",
    "moderate_members",
    "mention_everyone",
)

REQUIRED_BOT_PERMISSIONS = (
    "view_channel",
    "manage_roles",
    "manage_channels",
    "kick_members",
    "send_messages",
    "embed_links",
    "read_message_history",
)


class SetupError(RuntimeError):
    """Setup cannot continue safely. The message is shown to staff."""


@dataclass
class Resources:
    unverified: discord.Role
    member: discord.Role
    support: discord.Role
    channel: discord.TextChannel
    created: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def is_admin(member) -> bool:
    return member.id == member.guild.owner_id or member.guild_permissions.administrator


def is_staff(member, config: GuildConfig | None) -> bool:
    """Administrators and Support Team members only."""
    if is_admin(member):
        return True
    return config is not None and any(role.id == config.support_role_id for role in member.roles)


def dangerous_permissions(role) -> list[str]:
    return [name for name in DANGEROUS if getattr(role.permissions, name)]


def missing_bot_permissions(guild) -> list[str]:
    perms = guild.me.guild_permissions
    return [name for name in REQUIRED_BOT_PERMISSIONS if not getattr(perms, name)]


def check_assignable(role) -> None:
    if role.managed:
        raise SetupError(f"The role “{role.name}” belongs to an integration and cannot be assigned.")
    if found := dangerous_permissions(role):
        raise SetupError(
            f"The role “{role.name}” has powerful permissions ({', '.join(found)}). "
            "Remove them before the bot can use it."
        )
    if role >= role.guild.me.top_role:
        raise SetupError(f"The bot's role must be above “{role.name}” in Server Settings → Roles.")


async def _ensure_role(guild, stored_id: int | None, name: str, created: list[str], **kwargs):
    role = guild.get_role(stored_id) if stored_id else None
    role = role or discord.utils.get(guild.roles, name=name)
    if role is None:
        role = await guild.create_role(
            name=name,
            permissions=discord.Permissions.none(),
            reason="Verification setup",
            **kwargs,
        )
        created.append(f"role {name}")
    return role


def _overwrite(guild, base: discord.PermissionOverwrite | None = None, **values):
    """Merge values into an overwrite, skipping permissions the bot itself lacks."""
    overwrite = discord.PermissionOverwrite.from_pair(*base.pair()) if base else discord.PermissionOverwrite()
    mine = guild.me.guild_permissions
    overwrite.update(**{key: value for key, value in values.items() if getattr(mine, key)})
    return overwrite


def verification_overwrites(guild, unverified, support, existing, unverified_can_see: bool) -> dict:
    """Overwrites for #verification. Unrelated overwrites are preserved."""
    wanted = {
        guild.me: dict(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
            mention_everyone=True,  # lets the bot ping the Support Team role
        ),
        support: dict(view_channel=True, send_messages=True, read_message_history=True),
        unverified: dict(
            view_channel=unverified_can_see,
            read_message_history=unverified_can_see,
            send_messages=False,
            send_messages_in_threads=False,
            create_public_threads=False,
            create_private_threads=False,
            add_reactions=False,
        ),
        guild.default_role: dict(view_channel=False),
    }
    result = dict(existing)
    for target, values in wanted.items():
        result[target] = _overwrite(guild, existing.get(target), **values)
    return result


async def lock_channel(channel, unverified) -> bool:
    """Hide one channel from Unverified. Returns True if a change was made.

    Only the Unverified role is touched, so administrators and existing members
    are never affected. An explicit "allow" set by an admin (for example on a
    rules channel) is respected.
    """
    overwrite = channel.overwrites_for(unverified)
    if overwrite.view_channel is not None:
        return False
    overwrite.view_channel = False
    await channel.set_permissions(unverified, overwrite=overwrite, reason="Restrict unverified members")
    return True


async def ensure_resources(guild, config: GuildConfig | None, unverified_can_see: bool) -> Resources:
    """Create whatever is missing and repair permissions. Safe to run repeatedly."""
    if missing := missing_bot_permissions(guild):
        raise SetupError(f"The bot is missing permissions: {', '.join(missing)}.")

    created: list[str] = []
    warnings: list[str] = []
    unverified = await _ensure_role(guild, config and config.unverified_role_id, UNVERIFIED, created)
    member = await _ensure_role(guild, config and config.member_role_id, MEMBER, created)
    support = await _ensure_role(guild, config and config.support_role_id, SUPPORT, created)
    check_assignable(unverified)
    check_assignable(member)

    channel = guild.get_channel(config.channel_id) if config else None
    channel = channel or discord.utils.get(guild.text_channels, name=CHANNEL)
    if channel is None:
        channel = await guild.create_text_channel(
            CHANNEL,
            overwrites=verification_overwrites(guild, unverified, support, {}, unverified_can_see),
            reason="Verification setup",
        )
        created.append(f"channel #{CHANNEL}")
    else:
        wanted = verification_overwrites(guild, unverified, support, channel.overwrites, unverified_can_see)
        if wanted != channel.overwrites:
            await channel.edit(overwrites=wanted, reason="Verification setup")

    # Categories first, so synced channels stay synced.
    others = [c for c in guild.channels if c.id != channel.id]
    others.sort(key=lambda c: not isinstance(c, discord.CategoryChannel))
    for other in others:
        try:
            await lock_channel(other, unverified)
        except discord.HTTPException as error:
            warnings.append(f"Could not restrict #{other.name} (HTTP {error.status}).")

    if not guild.me.guild_permissions.mention_everyone and not support.mentionable:
        warnings.append(
            "The bot cannot ping Support Team: grant it “Mention @everyone, @here, and All Roles”."
        )
    return Resources(unverified, member, support, channel, created, warnings)
