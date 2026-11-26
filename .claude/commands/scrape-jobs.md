---
description: List or delete Google Maps scrape jobs on the local engine.
argument-hint: "[list | delete <job-id>]"
---
Manage scrape jobs on the engine with the kit's own script. Request: **$ARGUMENTS** (default to "list" if empty).

- **list**: run `python3 services/maps/scripts/engine.py jobs` (Windows: `py services/maps/scripts/engine.py jobs`). It prints the id, status,
  creation time and name of every job, newest first. Show them as a tidy table. Job names are the keywords the jobs ran.
- **delete <job-id>**: run `python3 services/maps/scripts/engine.py delete <job-id>` to remove the job and its results and free
  disk space, then report its `✓ Deleted` line.
- A job's rows: the web UI at the engine's URL (`python3 services/maps/scripts/engine.py status` prints it) has CSV and JSON
  buttons per job; `services/maps/scripts/scrape.py` writes its own file for every scrape it runs.

If the script says the engine is not reachable, start it as in `/scrape-setup`. A kit without `services/maps/scripts/`
(skill installed on its own): ask the user to install the kit.
