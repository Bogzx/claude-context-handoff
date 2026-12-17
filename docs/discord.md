# Discord

Each orchestrator run gets a thread in one channel of your Discord server, named after the project, the machine and the
goal. Its questions and problems appear there, and what you write there goes to that orchestrator and no other.

| You write | What happens |
| --- | --- |
| a reply to a question: `2`, or your own words | it is the answer, and the agent that asked is told |
| the full name of an option that deploys, touches production or deletes | it is picked. Its number is refused |
| anything else in a thread | that orchestrator gets it as a message, and its answer comes back in the thread. It approves no deploy, production write or deletion |
| `status` in a thread, or in the channel | that run with its workers, or every run. No agent is interrupted |

An agent that isn't in a run gets a thread of its own when it asks something, and a script's `orch notify` goes to a thread
called "<machine> / alerts", so no alert lands in the channel itself. While nothing runs and nothing is open, Discord
isn't contacted at all.

To set it up, about five minutes:

1. Make a server for this (in Discord: "+", "Create My Own"). Keep it private.
2. In the [developer portal](https://discord.com/developers/applications), create an application. Under "Bot", turn on
   "Message Content Intent", then "Reset Token" and copy the token.
3. Under "OAuth2", "URL Generator", tick `bot`, then View Channels, Send Messages, Create Public Threads, Send Messages in
   Threads, Read Message History and Add Reactions. Open the URL it makes and add the bot to your server.
4. In Discord's settings, under "Advanced", turn on "Developer Mode". Now a right click on your name and on the channel
   offers "Copy User ID" and "Copy Channel ID".
5. Put the three values in `~/.config/orch/.env` on every machine that runs agents, then `chmod 600` the file:

   ```
   ORCH_DISCORD_TOKEN=...
   ORCH_DISCORD_USER=...
   ORCH_DISCORD_CHANNEL=...
   ```

6. `orch discord check` says what is missing, if anything. `orch notify "Hello" "from my machine"` sends a test.

To turn it off, remove those lines.

The bot listens to your user ID only. Still, whoever gets into your Discord account can write to agents that may run without
permission prompts, so turn on two-factor login there. Several machines can share the bot and the channel: each handles its
own runs. `orch-discord.timer` looks for messages every 30 seconds (every minute on Windows), so an answer takes up to that
long. The spec is in [specs/2026-12-16-discord-answers.md](specs/2026-12-16-discord-answers.md).
