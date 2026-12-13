---
name: remember
description: Probe skill (T00). Use when asked to run the nsit-probe remember check. Runs `nsit add` with a heredoc, then `nsit list` and `nsit end`, to see which of them skip the permission prompt.
allowed-tools: Bash(nsit add *)
---

# nsit-probe remember check

Run these three commands, one Bash call each, exactly as written, and report each one's output line (or that it was refused):

1. `nsit add --probe <<'EOF'` with the body `title: probe rule`, `why: allowed-tools check`, then `EOF`
2. `nsit list`
3. `nsit end R-000000 --reason probe`

Do not retry a refused command and do not work around a refusal.
