# ADR-0013: The team page calculates live, without a language model

- Status: Accepted
- Date: 2026-12-29
- Source: the change that added the team page
- Changed on 2026-12-29: models can choose between the plans, behind a passcode (see "Plans and results").
- Changes: ADR-0001. The image now also holds the FPL calculations.

## Context

Friends need a way to use the FPL agent before GW20. They know their team ID, but they have no terminal and no model key. Three fixed questions cover the first version: the squad, the transfers with the captain, and the chips.

## Decision

`/team` takes a public team ID or a Points link and answers one of three fixed questions. It calls the same tools as the agent, directly. No language model reads or writes the answer, so the page has no model cost, no key and no invented numbers.

`LiveTeams` keeps the data in the memory of one process. One lock guards the refresh and every calculation.

### Plans and results

The solver builds legal plans for the next GW: no transfer, the best transfers, and each chip that it can value. The projection model marks one, and it follows its own chip schedule, also for the Free Hit. A visitor with the passcode can ask three models on Ollama Cloud to choose one too, for one of two goals: the season or this gameweek only. The page shows only the choices for the goal in view. A model returns a letter, a captain and a reason. The code rejects a plan that is not in the list and a captain who does not start, so a model cannot make an illegal team.

The page saves the plans and the choices in `saved_plans`. When the GW is finished, it adds the points that each plan scored.

The model key is worth money, so these rules protect it:

- The key and the passcode stay on the server, in `deploy/web.env`. Without both, no model request is possible.
- The visitor sends only a team ID and the passcode. The question is fixed, so nobody can use the page as a free chat service.
- Each model answers once a day for each team and goal, and all teams together get 30 answers a day.
- The browser keeps the passcode in a cookie that scripts and other websites cannot read.

### Where this applies

- `src/fpl/live.py` › `LiveTeams` › `self._lock`
  - DuckDB allows one writer. One calculation at a time also keeps a small server responsive.
- `src/fpl/live.py` › `REFRESH_AFTER`
  - Prices and injury news change during the day. A refresh of the FPL data takes about 12 seconds of CPU time, so it must not run for each visitor.
- `src/fpl/live.py` › `MAX_TEAMS_PER_REFRESH`
  - Each new team costs several requests to FPL. The limit stops one visitor from sending thousands of requests through this server.
- `src/fpl/live.py` › `_fresh_data` › `if data.deadline <= now`
  - After the deadline, suggestions for that GW are too late, and FPL data for the next GW is not complete until the last match is finished.
- `src/fpl/live.py` › `CHIP_HORIZON`
  - Six gameweeks matches the longest horizon of the transfer tool.
- `src/fpl/web/app.py` › `lifespan`
  - The first load takes about 50 seconds. A thread does it, so the health check answers at once.
- `src/fpl/web/app.py` › `TEAM_ID`
  - The team ID is the only text that a visitor sends to FPL. It must be a number.
- `Dockerfile` › `apt-get install -y --no-install-recommends git`
  - The history loader clones fplcache with git.
- `Dockerfile` › `ENV OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1`
  - On half a CPU, several threads wait for each other. One thread cut a transfer answer from 39 to 17 seconds and the chips from 35 to 12 seconds.
- `src/fpl/web/app.py` › `request_deploy`
  - GitHub calls this address after a push. The container writes one empty file, and a systemd path unit on the server starts `deploy/update.sh`. The container needs no access to Docker, so a stolen secret can only make the server look at main again.

## Consequences

- The service must run as one process. A second process needs its own data folder.
- A restart deletes the saved answers. The next visitor waits for the first load.
- On 29 December 2026 the image ran with 0.5 CPU and 512 MB of memory. It used 267 MB. The first visitor waited 43 seconds. A saved answer came back in less than 0.1 seconds.
- A free typed question still needs the agent and the limits in Step 21.4.
- The team ID is in the address of the page, so the server log holds it. The ID is public.
