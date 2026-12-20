#!/usr/bin/env bash
# Take out what install.sh put on this machine (Linux). Your handoffs and decision logs in
# ~/.claude/handoffs and the settings in ~/.config/orch stay: delete those yourself.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
for unit in orch-watchdog orch-discord; do
  systemctl --user disable --now "$unit.timer" 2>/dev/null || true
  rm -f ~/.config/systemd/user/"$unit".service ~/.config/systemd/user/"$unit".timer
done
systemctl --user daemon-reload 2>/dev/null || true
if command -v claude >/dev/null; then
  for dir in default ~/.claude-[0-9]*; do
    if [ "$dir" = default ]; then acct=(env -u CLAUDE_CONFIG_DIR claude)
    elif [ -f "$dir/.claude.json" ]; then acct=(env CLAUDE_CONFIG_DIR="$dir" claude)
    else continue; fi
    "${acct[@]}" mcp remove --scope user orch >/dev/null 2>&1 || true
  done
fi
if [ -f ~/.claude/hooks/context-handoff-install.py ]; then
  python3 ~/.claude/hooks/context-handoff-install.py --remove
fi
rm -f ~/.claude/hooks/context-handoff.py ~/.claude/hooks/context-handoff-agy.py ~/.claude/hooks/context-handoff-install.py \
      ~/.claude/hooks/orch.py ~/.claude/hooks/orch_*.py ~/.local/bin/orch
rm -rf ~/.claude/skills/orchestrate ~/.claude/skills/worker
echo "removed; sessions that run now keep the hooks in their settings until they restart"
