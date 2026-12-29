# Discord Verification & Security Bot

New members get the **Unverified** role, see only `#verification`, and wait for a **Support Team**
member or an administrator to press **VERIFY** or **REFUSE**. Records are kept in SQLite, and buttons
keep working after restarts.

Python 3.11+ · discord.py 2.x · SQLite · Railway

## 1. Discord Developer Portal

1. Open <https://discord.com/developers/applications> → **New Application**.
2. **Bot** page:
   - **Reset Token**, then copy it. This is `DISCORD_TOKEN`. Never commit or share it.
   - Enable **Server Members Intent** (required). Message Content and Presence are not needed.
   - Turn **Public Bot** off so nobody else can add your bot. If Discord refuses, first set the
     **Installation** page's *Install Link* to **None**.
3. **OAuth2 → URL Generator**: select the scopes `bot` and `applications.commands`, select the
   permissions below, open the generated URL and add the bot to your server.

   Or use this URL, replacing `APPLICATION_ID` (General Information page):

   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=378226822226
   ```

### Bot permissions

| Permission | Why |
|---|---|
| View Channels, Send Messages, Embed Links, Read Message History | Post and update requests |
| Manage Roles | Create and assign roles, edit channel permissions |
| Manage Channels | Create `#verification`, restrict channels |
| Kick Members | REFUSE |
| Mention @everyone, @here, and All Roles | Ping Support Team |
| Add Reactions, Send Messages in Threads, Create Public/Private Threads | So the bot can deny these to Unverified |
| Connect | So the bot can restrict voice channels |

The bot does **not** need Administrator.

## 2. After inviting the bot

1. **Server Settings → Roles:** drag the bot's role **above** `Unverified`, `Member` and every role
   held by people you may need to refuse.
2. Give the **Support Team** role to your staff. The bot never assigns it.
3. Run `/verification-status` and fix anything marked ❌ or ⚠️.
4. For private channels the bot cannot see, check by hand that they don't allow `Unverified`.
5. Test with a second account.

## 3. Environment variables

| Name | Required | Description |
|---|---|---|
| `DISCORD_TOKEN` | yes | Bot token |
| `GUILD_ID` | recommended | Your server ID (enable Developer Mode, right-click the server → Copy Server ID). Other servers are ignored and commands appear immediately |
| `DATABASE_PATH` | no | SQLite path. Default: the Railway volume if attached, otherwise `data/verification.db` |
| `UNVERIFIED_CAN_SEE_VERIFICATION` | no | `true` (default): newcomers can read `#verification` but not write |
| `LOG_LEVEL` | no | Default `INFO` |

## 4. Run locally

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then fill in DISCORD_TOKEN and GUILD_ID
python main.py
```

## 5. Deploy on Railway

1. <https://railway.com> → **New Project** → **Deploy from GitHub repo** → `discord-verification-bot`
   (authorize Railway for the private repository when asked).
2. Service → **Variables**: add `DISCORD_TOKEN` and `GUILD_ID`.
3. **Attach a volume** to the service with mount path `/data`. Without it, every redeploy erases the
   database. The bot finds the volume automatically, so leave `DATABASE_PATH` unset.
4. Service → **Settings**: set the restart policy to *On Failure*. No public domain or port is needed.
5. Deploy, then look for `Logged in as ...` in the logs.

Run **one replica only**, and don't run a local copy with the same token at the same time.

The build is configured by `railpack.json`, `Procfile` and `.python-version`. There is no
`railway.json` because Railway has deprecated that format.

## Slash commands

| Command | Who | Purpose |
|---|---|---|
| `/verification-setup` | Administrators | Create or repair roles, channel and permissions |
| `/verification-status` | Staff | Health check and counts |
| `/verification-info member` | Staff | A user's records, including users who left |
| `/verification-pending` | Staff | Pending requests with links |

"Staff" means Support Team or administrator. All replies are private.

## How it behaves

**Permissions.** Outside `#verification`, the bot only adds a *View Channel: deny* for `Unverified`.
It never changes `@everyone` there, so existing members and administrators are unaffected. New
channels are restricted automatically. If you explicitly **allow** `Unverified` on a channel (for
example `#rules`), that choice is kept.

**"Normal access" for Member** means whatever `@everyone` can already see. Grant extra channels to
`Member` yourself if you want them.

**Existing roles and channel.** Roles or a `#verification` channel with these names are reused. The bot
refuses to use a `Member` or `Unverified` role that has moderation or admin permissions.

**Existing members** are not gated. People who join while the bot is offline are picked up at the next
start.

**Statuses.** `PENDING`, `ACCEPTED`, `REJECTED`, plus `LEFT` for people who leave before a decision.
If a Discord action fails, the request stays `PENDING` and can be retried.

**Bots** that join are ignored.

**Limits.** Anyone refused can rejoin with a new invite and will need verification again; refusing is
a kick, not a ban. If Unverified members can read `#verification`, they can see each other's requests;
set `UNVERIFIED_CAN_SEE_VERIFICATION=false` and run `/verification-setup` to hide it.

**Data.** The database stores user IDs, names, dates and decisions. Tell your members, and delete
records when asked.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

```
main.py                        entry point
verification_bot/client.py     bot initialization
verification_bot/events.py     event handling
verification_bot/manager.py    verification workflow and recovery
verification_bot/commands.py   slash commands
verification_bot/database.py   SQLite
verification_bot/permissions.py roles, channels, authorization
verification_bot/views.py      persistent buttons
verification_bot/embeds.py     embed rendering
verification_bot/config.py     environment variables
tests/                         tests against in-memory Discord fakes
```
