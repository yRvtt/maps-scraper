# AGENTS.md: Google Maps Scraper Kit

For Codex, Cursor, Copilot and other agents that read `AGENTS.md`. Read [`CLAUDE.md`](CLAUDE.md) and
follow it: its rules, hard facts and safety notes apply to every agent, not only Claude Code. When the
user asks for businesses, places or lead data, follow the skill at
`.claude/skills/google-maps-scraper/SKILL.md` and run `services/maps/scripts/scrape.py`; never write API calls from
memory.

The repo also holds the **Leads Hub portal** (`app/`, `shared/`). Its layout, decisions and runbook are
in `docs/ARQUITETURA.md` and `docs/OPERACAO.md`; the portal never edits `services/maps/engine/`.
