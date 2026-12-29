import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest

from tests.fakes import Channel, Guild
from verification_bot import permissions
from verification_bot.client import VerificationBot, build_intents
from verification_bot.commands import VerificationCommands
from verification_bot.config import ConfigError, load_config
from verification_bot.database import ACCEPT, ACCEPTED, LEFT, PENDING, REFUSE, REJECTED, Database
from verification_bot.manager import VerificationManager
from verification_bot.views import DecisionButton, request_view


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture
def world(tmp_path):
    guild = Guild()
    general = Channel(guild, "general")
    guild.channels.append(general)
    db = Database(tmp_path / "test.db")
    manager = VerificationManager(db)
    resources = run(manager.setup_guild(guild))
    staff = guild.add_member(
        "staff", [resources.support], joined_at=datetime(2021, 1, 1, tzinfo=timezone.utc)
    )
    return guild, manager, resources, staff, general, tmp_path / "test.db"


def join(world, name="newbie"):
    guild, manager, *_ = world
    member = guild.add_member(name)
    run(manager.onboard(member))
    return member, manager.db.history(guild.id, member.id)[0]


def names(member):
    return {r.name for r in member.roles}


def message_of(world, record):
    record = world[1].db.get_request(record.id)
    return world[0].get_channel(record.channel_id).messages[record.message_id]


def buttons(view):
    return [(item.item.label, item.item.disabled) for item in view.children]


def test_setup_is_idempotent_and_never_locks_out_admins(world):
    guild, manager, resources, _, general, _ = world
    again = run(manager.setup_guild(guild))
    assert again.created == []
    assert [r.name for r in guild.roles].count("Member") == 1
    assert [c.name for c in guild.channels].count("verification") == 1
    # Outside #verification only the Unverified role is ever touched.
    assert list(general.overwrites) == [resources.unverified]
    assert general.overwrites[resources.unverified].view_channel is False
    ow = resources.channel.overwrites
    assert ow[guild.default_role].view_channel is False
    assert ow[resources.support].view_channel is True
    assert ow[resources.unverified].view_channel is True
    assert ow[resources.unverified].send_messages is False
    assert resources.support not in guild.me.roles


def test_admin_allow_on_a_channel_is_respected(world):
    guild, manager, resources, *_ = world
    rules = Channel(guild, "rules", {})
    rules.overwrites[resources.unverified] = discord.PermissionOverwrite(view_channel=True)
    guild.channels.append(rules)
    run(manager.setup_guild(guild))
    assert rules.overwrites[resources.unverified].view_channel is True


def test_dangerous_member_role_is_refused(world):
    guild, manager, resources, *_ = world
    resources.member.permissions = discord.Permissions(administrator=True)
    with pytest.raises(permissions.SetupError):
        run(manager.setup_guild(guild))


def test_join_creates_one_pending_request_and_pings_support(world):
    guild, manager, resources, *_ = world
    member, record = join(world)
    run(manager.onboard(member))  # duplicate event
    assert names(member) == {"@everyone", "Unverified"}
    assert record.status == PENDING
    assert len(resources.channel.messages) == 1
    message = message_of(world, record)
    assert resources.support.mention in message.content
    assert buttons(message.view) == [("VERIFY", False), ("REFUSE", False)]
    assert [f.name for f in message.embed.fields] == [
        "Username",
        "Display name",
        "User ID",
        "Account created",
        "Joined server",
        "Status",
        "Requested at",
        "Handled by",
        "Decision time",
    ]


def test_bots_are_ignored(world):
    guild, manager, resources, *_ = world
    other = guild.add_member("robot", bot=True)
    run(manager.onboard(other))
    assert manager.db.pending(guild.id) == [] and names(other) == {"@everyone"}


def test_verify(world):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    run(manager.decide(guild, staff, record.id, ACCEPT))
    record = manager.db.get_request(record.id)
    assert names(member) == {"@everyone", "Member"}
    assert (record.status, record.handled_by) == (ACCEPTED, staff.id)
    assert record.decided_at
    assert buttons(message_of(world, record).view) == [("VERIFY", True), ("REFUSE", True)]


def test_refuse_kicks_and_records(world):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    run(manager.decide(guild, staff, record.id, REFUSE))
    run(manager.member_left(guild, member.id))  # event caused by our own kick
    record = manager.db.get_request(record.id)
    assert guild.kicked == [member.id]
    assert (record.status, record.handled_by) == (REJECTED, staff.id)
    assert buttons(message_of(world, record).view) == [("VERIFY", True), ("REFUSE", True)]


def test_unauthorized_and_self_decisions_do_nothing(world):
    guild, manager, resources, staff, *_ = world
    member, record = join(world)
    stranger = guild.add_member("stranger", [resources.member])
    for actor in (stranger, member):
        run(manager.decide(guild, actor, record.id, ACCEPT))
    admin_self = member
    admin_self.admin = True
    assert "own request" in run(manager.decide(guild, admin_self, record.id, ACCEPT))
    assert manager.db.get_request(record.id).status == PENDING


def test_concurrent_decisions_only_one_wins(world):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    other = guild.add_member("admin", admin=True)

    original = guild.fetch_member

    async def slow_fetch(user_id):
        await asyncio.sleep(0.01)
        return await original(user_id)

    guild.fetch_member = slow_fetch

    async def both():
        return await asyncio.gather(
            manager.decide(guild, staff, record.id, ACCEPT),
            manager.decide(guild, other, record.id, REFUSE),
        )

    first, second = run(both())
    assert "ACCEPTED" in first and "processing" in second
    assert guild.kicked == [] and "Member" in names(member)
    assert "already handled" in run(manager.decide(guild, other, record.id, REFUSE))
    assert guild.kicked == []


@pytest.mark.parametrize("action,fail", [(REFUSE, "kick"), (ACCEPT, "add"), (ACCEPT, "remove:Unverified")])
def test_api_failure_keeps_request_pending_and_retryable(world, action, fail):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    member.fail.add(fail)
    run(manager.decide(guild, staff, record.id, action))
    record = manager.db.get_request(record.id)
    assert (record.status, record.claim_action) == (PENDING, None)
    assert names(member) == {"@everyone", "Unverified"}
    member.fail.clear()
    run(manager.decide(guild, staff, record.id, action))
    assert manager.db.get_request(record.id).status != PENDING


def test_departed_member_is_closed(world):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    guild.members.remove(member)
    assert "no longer" in run(manager.decide(guild, staff, record.id, ACCEPT))
    assert manager.db.get_request(record.id).status == LEFT


def test_restart_recovers_pending_missed_and_deleted(world):
    guild, manager, resources, staff, _, path = world
    member, record = join(world)
    gone, gone_record = join(world, "gone")
    kicked, kicked_record = join(world, "kicked")
    manager.db.claim(kicked_record.id, REFUSE, staff.id, "staff")  # crash right after the kick
    guild.members.remove(kicked)
    guild.members.remove(gone)
    resources.channel.messages.clear()  # request messages deleted while offline
    missed = guild.add_member("missed")  # joined while offline
    manager.db.close()

    restarted = VerificationManager(Database(path))
    run(restarted.reconcile(guild))
    run(restarted.reconcile(guild))  # idempotent

    def status(r):
        return restarted.db.get_request(r.id).status

    assert status(gone_record) == LEFT
    assert status(kicked_record) == REJECTED
    assert status(record) == PENDING
    assert "Unverified" in names(missed)
    assert {r.user_id for r in restarted.db.pending(guild.id)} == {member.id, missed.id}
    assert len(resources.channel.messages) == 2
    run(restarted.decide(guild, staff, record.id, ACCEPT))
    assert status(record) == ACCEPTED


def test_existing_members_are_not_gated(world):
    guild, manager, *_ = world
    old = guild.add_member("oldtimer", joined_at=datetime(2021, 1, 1, tzinfo=timezone.utc))
    run(manager.reconcile(guild))
    assert names(old) == {"@everyone"}


def test_deleted_resources_are_recreated(world):
    guild, manager, resources, *_ = world
    member, record = join(world)
    guild.channels.remove(resources.channel)
    guild.roles.remove(resources.unverified)
    member.roles.remove(resources.unverified)
    run(manager.reconcile(guild))
    fresh = run(manager.resources(guild))
    assert fresh.channel.id != resources.channel.id
    assert "Unverified" in names(member)
    assert manager.db.get_request(record.id).channel_id == fresh.channel.id


def test_persistent_buttons_survive_restart(world):
    _, record = join(world)
    view = request_view(record)
    assert view.is_persistent()
    for item in view.children:
        match = DecisionButton.__discord_ui_compiled_template__.fullmatch(item.custom_id)
        rebuilt = run(DecisionButton.from_custom_id(None, item.item, match))
        assert (rebuilt.action, rebuilt.request_id) == (item.action, record.id)


def test_bot_registers_commands_and_buttons(tmp_path):
    config = load_config({"DISCORD_TOKEN": "x", "DATABASE_PATH": str(tmp_path / "a.db")})

    async def start():
        bot = VerificationBot(config)
        synced = []

        async def sync(guild=None):
            synced.append(guild)

        bot.tree.sync = sync
        await bot.setup_hook()
        found = sorted(c.name for c in bot.tree.get_commands())
        listeners = bot.extra_events.keys()
        assert "on_member_join" in listeners and "on_ready" in listeners
        assert DecisionButton in bot._connection._view_store._dynamic_items.values()
        bot.db.close()
        return found, synced

    found, synced = run(start())
    assert found == ["verification-info", "verification-pending", "verification-setup", "verification-status"]
    assert synced == [None]
    assert build_intents().members and not build_intents().message_content


def test_config():
    with pytest.raises(ConfigError):
        load_config({})
    config = load_config({"DISCORD_TOKEN": "secret", "RAILWAY_VOLUME_MOUNT_PATH": "/data"})
    assert str(config.database_path) == "/data/verification.db"
    assert "secret" not in repr(config)


def test_real_discord_permission_resolution():
    """Resolve the generated overwrites with discord.py's own permission algorithm."""
    state = discord.state.ConnectionState(
        dispatch=lambda *a: None, handlers={}, hooks={}, http=None, intents=build_intents()
    )

    def role(i, name, perms=0, position=0):
        return {"id": str(i), "name": name, "permissions": str(perms), "position": position}

    def member(i, *roles):
        return {
            "user": {"id": str(i), "username": f"u{i}", "discriminator": "0", "avatar": None},
            "roles": [str(r) for r in roles],
            "joined_at": "2024-01-01T00:00:00+00:00",
            "flags": 0,
        }

    everyone = discord.Permissions(view_channel=True, send_messages=True).value
    guild = discord.Guild(
        data={
            "id": "1",
            "name": "g",
            "owner_id": "99",
            "roles": [
                role(1, "@everyone", everyone),
                role(2, "Unverified", position=1),
                role(3, "Member", position=1),
                role(4, "Support Team", position=1),
                role(5, "Admin", discord.Permissions(administrator=True).value, 2),
                role(6, "Bot", discord.Permissions.all().value, 3),
            ],
            "members": [member(10, 2), member(11, 3), member(12, 3, 4), member(13, 2, 5), member(14, 6)],
        },
        state=state,
    )
    state.user = type("Me", (), {"id": 14})()
    unverified, support = guild.get_role(2), guild.get_role(4)

    def channel(i, overwrites):
        ch = discord.TextChannel(
            state=state,
            guild=guild,
            data={"id": str(i), "type": 0, "name": "c", "position": 0, "permission_overwrites": []},
        )
        # discord.py's own loader puts @everyone first, as real gateway data is handled.
        ch._fill_overwrites(
            {
                "permission_overwrites": [
                    {"id": t.id, "type": 0, "allow": o.pair()[0].value, "deny": o.pair()[1].value}
                    for t, o in overwrites.items()
                    if isinstance(t, discord.Role)
                ]
            }
        )
        return ch

    general = channel(20, {unverified: discord.PermissionOverwrite(view_channel=False)})
    verification = channel(21, permissions.verification_overwrites(guild, unverified, support, {}, True))
    new, verified, staff, admin, bot = (guild.get_member(i) for i in (10, 11, 12, 13, 14))

    def view(ch, m):
        return ch.permissions_for(m).view_channel

    assert [view(general, m) for m in (new, verified, staff, admin)] == [False, True, True, True]
    assert [view(verification, m) for m in (new, verified, staff, admin, bot)] == [
        True,
        False,
        True,
        True,
        True,
    ]
    assert verification.permissions_for(new).send_messages is False


class Response:
    def __init__(self, sent):
        self.sent, self.done = sent, False

    async def send_message(self, content=None, **kwargs):
        self.sent.append((content, kwargs))
        self.done = True

    async def defer(self, **kwargs):
        self.done = True

    def is_done(self):
        return self.done


def interaction_for(world, user):
    guild, manager, *_ = world
    sent = []

    async def followup(content=None, **kwargs):
        sent.append((content, kwargs))

    bot = SimpleNamespace(db=manager.db, manager=manager, allows=lambda _: True)
    interaction = SimpleNamespace(
        guild=guild, user=user, client=bot, response=Response(sent), followup=SimpleNamespace(send=followup)
    )
    return bot, interaction, sent


def test_button_click_end_to_end(world):
    guild, manager, _, staff, *_ = world
    member, record = join(world)
    _, interaction, sent = interaction_for(world, staff)
    run(DecisionButton(ACCEPT, record.id).callback(interaction))
    assert "ACCEPTED" in sent[-1][0] and sent[-1][1]["ephemeral"]
    assert "Member" in names(member)


def test_slash_commands(world):
    guild, manager, resources, staff, *_ = world
    member, record = join(world)
    admin = guild.add_member("boss", admin=True)

    def call(command, user, *args):
        bot, interaction, sent = interaction_for(world, user)
        cog = VerificationCommands(bot)

        async def invoke():
            if await cog.interaction_check(interaction):
                await getattr(cog, command).callback(cog, interaction, *args)

        run(invoke())
        return sent[-1]

    for command in ("setup_command", "status_command", "pending_command"):
        assert "Only Support Team" in call(command, member)[0]
    assert "Administrators only" in call("setup_command", staff)[0]
    assert "Setup complete" in call("setup_command", admin)[0]
    assert "All other channels are restricted" in call("status_command", staff)[0]
    assert f"#{record.id}" in call("pending_command", staff)[0]
    assert call("info_command", staff, member)[1]["embed"].footer.text == f"Request #{record.id}"
    assert "No verification record" in call("info_command", staff, admin)[0]


def test_crash_after_role_change_is_finalized(world):
    guild, manager, resources, staff, *_ = world
    member, record = join(world)
    manager.db.claim(record.id, ACCEPT, staff.id, "staff")
    member.roles = [guild.default_role, resources.member]
    run(manager.reconcile(guild))
    assert manager.db.get_request(record.id).status == ACCEPTED
