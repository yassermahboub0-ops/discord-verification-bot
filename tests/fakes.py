"""Minimal in-memory stand-ins for the Discord objects the bot uses."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord

_ids = itertools.count(1000)


def not_found(code: int):
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), {"code": code, "message": "x"})


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), {"code": 50013, "message": "x"})


class Role:
    def __init__(self, guild, name, position=1, permissions=None, managed=False, mentionable=False):
        self.id = next(_ids)
        self.guild, self.name, self.position = guild, name, position
        self.permissions = permissions or discord.Permissions.none()
        self.managed, self.mentionable = managed, mentionable
        self.mention = f"<@&{self.id}>"

    def __ge__(self, other):
        return self.position >= other.position


class Member:
    def __init__(self, guild, name, roles=(), bot=False, joined_at=None, admin=False):
        self.id = next(_ids)
        self.guild, self.name, self.display_name, self.bot = guild, name, name.title(), bot
        self.roles = [guild.default_role, *roles]
        self.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        self.joined_at = joined_at or datetime.now(timezone.utc) + timedelta(seconds=1)
        self.admin = admin
        self.fail: set[str] = set()

    def __str__(self):
        return self.name

    @property
    def guild_permissions(self):
        return discord.Permissions.all() if self.admin else discord.Permissions.none()

    @property
    def top_role(self):
        return max(self.roles, key=lambda r: r.position)

    async def add_roles(self, *roles, reason=None):
        if "add" in self.fail:
            raise forbidden()
        self.roles += [r for r in roles if r not in self.roles]

    async def remove_roles(self, *roles, reason=None):
        if any(f"remove:{r.name}" in self.fail for r in roles):
            raise forbidden()
        self.roles = [r for r in self.roles if r not in roles]

    async def kick(self, reason=None):
        if "kick" in self.fail:
            raise forbidden()
        self.guild.kicked.append(self.id)
        self.guild.members.remove(self)


class Channel:
    def __init__(self, guild, name, overwrites=None):
        self.id = next(_ids)
        self.guild, self.name = guild, name
        self.overwrites = dict(overwrites or {})
        self.mention = f"<#{self.id}>"
        self.messages: dict[int, SimpleNamespace] = {}

    def overwrites_for(self, target):
        current = self.overwrites.get(target)
        if current is None:
            return discord.PermissionOverwrite()
        return discord.PermissionOverwrite.from_pair(*current.pair())

    async def set_permissions(self, target, *, overwrite, reason=None):
        self.overwrites[target] = overwrite

    async def edit(self, *, overwrites, reason=None):
        self.overwrites = dict(overwrites)

    async def send(self, content=None, **kwargs):
        message = SimpleNamespace(id=next(_ids), content=content, **kwargs)

        async def edit(**changes):
            vars(message).update(changes)

        message.edit = edit
        self.messages[message.id] = message
        return message

    def get_partial_message(self, message_id):
        if message_id not in self.messages:

            async def edit(**_):
                raise not_found(10008)

            return SimpleNamespace(edit=edit)
        return self.messages[message_id]

    async def fetch_message(self, message_id):
        if message_id not in self.messages:
            raise not_found(10008)
        return self.messages[message_id]


class Guild:
    def __init__(self):
        self.id = next(_ids)
        self.default_role = Role(self, "@everyone", position=0)
        self.roles = [self.default_role]
        bot_role = Role(self, "Bot", position=50, permissions=discord.Permissions.all())
        self.roles.append(bot_role)
        self.owner_id = -1
        self.channels: list[Channel] = []
        self.members: list[Member] = []
        self.kicked: list[int] = []
        self.me = Member(self, "verifier", [bot_role], bot=True, admin=True)

    @property
    def text_channels(self):
        return self.channels

    def get_role(self, role_id):
        return next((r for r in self.roles if r.id == role_id), None)

    def get_channel(self, channel_id):
        return next((c for c in self.channels if c.id == channel_id), None)

    async def create_role(self, *, name, permissions, reason=None, mentionable=False):
        role = Role(self, name, permissions=permissions, mentionable=mentionable)
        self.roles.append(role)
        return role

    async def create_text_channel(self, name, *, overwrites=None, reason=None):
        channel = Channel(self, name, overwrites)
        self.channels.append(channel)
        return channel

    async def fetch_member(self, user_id):
        member = next((m for m in self.members if m.id == user_id), None)
        if member is None:
            raise not_found(10007)
        return member

    def add_member(self, name, roles=(), **kwargs) -> Member:
        member = Member(self, name, roles, **kwargs)
        self.members.append(member)
        return member
