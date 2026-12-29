"""Bot initialization."""

from __future__ import annotations

import logging
import os
import sys

import discord
from discord.ext import commands
from dotenv import load_dotenv

from .commands import VerificationCommands
from .config import Config, ConfigError, load_config
from .database import Database
from .events import Events
from .manager import VerificationManager
from .views import DecisionButton

log = logging.getLogger(__name__)


def build_intents() -> discord.Intents:
    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True  # privileged: enable "Server Members Intent" in the portal
    intents.guild_messages = True  # only to notice deleted request messages
    return intents


class VerificationBot(commands.Bot):
    def __init__(self, config: Config):
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=build_intents(),
            help_command=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.config = config
        self.db = Database(config.database_path)
        self.manager = VerificationManager(self.db, config.unverified_can_see)

    def allows(self, guild_id: int) -> bool:
        return self.config.guild_id is None or guild_id == self.config.guild_id

    async def on_message(self, message: discord.Message) -> None:
        pass  # slash commands and buttons only; no prefix commands

    async def setup_hook(self) -> None:
        self.add_dynamic_items(DecisionButton)  # keeps old buttons working
        await self.add_cog(Events(self))
        await self.add_cog(VerificationCommands(self))
        try:
            if self.config.guild_id:
                guild = discord.Object(id=self.config.guild_id)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            else:
                await self.tree.sync()
        except discord.HTTPException:
            log.exception("Could not sync slash commands (was the bot invited with applications.commands?)")

    async def close(self) -> None:
        await super().close()
        self.db.close()


def run() -> None:
    load_dotenv()
    try:
        config = load_config()
    except ConfigError as error:
        sys.exit(f"Configuration error: {error}")
    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if os.getenv("RAILWAY_ENVIRONMENT_NAME") and not os.getenv("RAILWAY_VOLUME_MOUNT_PATH"):
        log.warning("No Railway volume attached: the database will be LOST on every redeploy.")
    log.info("Database: %s", config.database_path)
    try:
        VerificationBot(config).run(config.token, log_handler=None)
    except discord.LoginFailure:
        sys.exit("Discord rejected the token. Check DISCORD_TOKEN.")
    except discord.PrivilegedIntentsRequired:
        sys.exit("Enable 'Server Members Intent' in the Developer Portal (Bot page).")
