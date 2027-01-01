# ADR-0013: The team page calculates live, without a language model

- Status: Accepted
- Date: 2026-12-29
- Source: the change that added the team page
- Changed on 2026-12-29: models can choose between the plans, behind a passcode (see "Plans and results").
- Changed on 2026-12-29: one page with one answer replaces the four boxes, and a click never starts a calculation (see "One prepared view").
- Changed on 2027-01-01: the models read manager quotes, with a limit on their effect (see "News").
- Changed on 2027-01-01: visitors can save their own decision (see "Your decision").
- Changes: ADR-0001. The image now also holds the FPL calculations.

## Context

Friends need a way to use the FPL agent before GW20. They know their team ID, but they have no terminal and no model key. They have one question: what to do this gameweek.

The first version had four boxes for the squad, the transfers, the chips and the plans. Each box had its own calculation, so "Transfers" could say no transfer while "Plans" said Free Hit. A click also showed a waiting message, and visitors thought that a language model ran.

## Decision

`/team` takes a public team ID or a Points link and answers that one question. The projections and the solver make every plan. No language model runs when a page opens, so the page has no model cost and no invented numbers.

### One prepared view

`LiveTeams` prepares one `TeamView` for each team. It holds both goals, every plan and every line-up, so the browser switches between them without a request. A background thread loads the FPL data every 30 minutes and prepares the views of the 20 most recent teams again. The views are in the database, so a restart shows the last ones at once.

Only the first visit of a team calculates. `/team` then answers with a message, and the message asks `/team/view` for the calculation. One lock guards the refresh and every calculation, but not the prepared views.

### Plans and results

The solver builds legal plans for the next GW: no transfer, the best transfers, and each chip that it can value. The projection model marks one, and it follows its own chip schedule, also for the Free Hit. A visitor with the passcode can ask three models on Ollama Cloud to choose one too, for one of two goals: the season or this gameweek only. The page shows only the choices for the goal in view, and equal plans appear once with the names of everyone who chose them. A model returns a letter, a captain and a reason. The code rejects a plan that is not in the list and a captain who does not start, so a model cannot make an illegal team.

The page saves the plans and the choices in `saved_plans`. When the GW is finished, it adds the points that each plan scored. `/evals` compares the average points of each model with the projection model for the same teams and gameweeks. `/history` lists the choices. Neither page names a team.

The model key is worth money, so these rules protect it:

- The key and the passcode stay on the server, in `deploy/web.env`. Without both, no model request is possible.
- The visitor sends only a team ID and the passcode. The question is fixed, so nobody can use the page as a free chat service.
- Each model answers once a day for each team and goal, and all teams together get 30 answers a day. With manager quotes, one answer needs two requests.
- The browser keeps the passcode in a cookie that scripts and other websites cannot read.

### Your decision

FPL publishes what a manager did only after the deadline, and never why. Before the deadline, a visitor can save the plan, the captain, a points target and a reason. The form starts with the plan on the page.

A team has one decision for each GW, and every browser shows it. Anyone with the passcode can change it until the deadline. The site has no accounts, so the passcode is the only protection, and people who share it can change the decisions of each other. The first version tied a decision to one browser. It was private, but a manager could not save on a laptop and look on a phone.

After the GW, the comparison has a row with the real team from FPL and a row with the saved decision, because a manager can still change the team on the FPL website.

### Where this applies

- `src/fpl/live.py` › `LiveTeams` › `self._lock`
  - DuckDB allows one writer. One calculation at a time also keeps a small server responsive.
- `src/fpl/live.py` › `RENEW_EVERY_S`
  - Prices and injury news change during the day. A refresh of the FPL data takes about 12 seconds of CPU time, so it must not run for each visitor.
- `src/fpl/live.py` › `MAX_KEPT_TEAMS`
  - Each view costs about 5 to 15 seconds of CPU time, so the background work has a limit.
- `src/fpl/live.py` › `MAX_NEW_TEAMS`
  - Each new team costs several requests to FPL. The limit stops one visitor from sending thousands of requests through this server.
- `src/fpl/live.py` › `_prepare` › `if data.deadline > datetime.now(UTC)`
  - After the deadline, new suggestions for that GW are too late, and FPL data for the next GW is not complete until the last match is finished. The page keeps the last plan.
- `src/fpl/options.py` › `_chip_reason`
  - The model takes 10% off for each week that a chip waits. Without that number, "4.8 now, 5.2 in GW19, play now" looks like a mistake.
- `src/fpl/web/app.py` › `lifespan`
  - The first load takes about 50 seconds. A thread does it, so the health check answers at once.
- `src/fpl/web/app.py` › `compare_models`
  - Runs on different versions of the agent are not a fair comparison, so the table uses the newest version that several models were tested on.
- `src/fpl/web/app.py` › `TEAM_ID`
  - The team ID is the only text that a visitor sends to FPL. It must be a number.
- `Dockerfile` › `apt-get install -y --no-install-recommends git`
  - The history loader clones fplcache with git.
- `Dockerfile` › `ENV OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1`
  - On half a CPU, several threads wait for each other. One thread cut a transfer answer from 39 to 17 seconds and the chips from 35 to 12 seconds.
- `src/fpl/web/app.py` › `request_deploy`
  - GitHub calls this address after a push. The container writes one empty file, and a systemd path unit on the server starts `deploy/update.sh`. The container needs no access to Docker, so a stolen secret can only make the server look at main again.

### News

The page shows the official FPL news for every player in the squad and in the plans. With `TAVILY_API_KEY`, the background thread also searches for each club's press conference in the last 60 hours before a deadline, at most once every 12 hours, so one deadline needs at most 100 searches. A model lists what the manager said. The search uses a fixed list of sites: the Premier League, its clubs and large news organisations. On 29 December 2026 the first open search returned a year-old article with a new date, and it showed B.Fernandes as ruled out next to a quote about something else. The code keeps a claim only if the quote is in the article word for word, the quote names the player, the speaker is named there, the player is one player of that club, and FPL has no newer news. The claims do not change a projection, and a visitor cannot start a search.

The language models read the newest quote about each player in the plans. A manager can hide the truth, so a quote has little weight. Each model chooses twice at the same time: without quotes and with quotes. The choice with quotes counts only when it costs at most one expected point, in this GW and over the next four GWs, keeps the same chip decision, and names the manager in its reason. A model can give two answers to one question, so a change without that reason is probably chance. When a quote changes the choice, the page also shows the choice without quotes. That record can show later if quotes help. The limit has a cost: if a manager truly rules out a player, the models can keep that player until FPL changes the official news.

### How the page looks

Text has one size for reading and one for headings, and only the line-up has grass. A yellow card marks a warning or a doubt, and a red card marks "out" or "failed". Sections have a line on top and no box around them. The browser shows each time in the time zone of the visitor, with its name.

### What was done and what was recommended

The last plans before a deadline stay saved. FPL publishes each real team after the deadline, so the page then compares it with every recommendation: the decision, the number of equal starters, the expected points and, after the gameweek, the real points.

### Who used the page

`visits.sqlite` holds the public team number, the team name, the action and the time. It holds no IP address. Only `/teams` shows it, behind its own passcode, because friends can have the passcode for the models. The team page tells visitors that it remembers the team number.

## Consequences

- The service must run as one process. A second process needs its own data folder.
- A view can be 30 minutes old. The page shows its time.
- On 29 December 2026 the image ran with 0.5 CPU and 512 MB of memory. It used 267 MB. The first visitor waited 43 seconds. A saved answer came back in less than 0.1 seconds.
- A free typed question still needs the agent and the limits in Step 21.4.
- The team ID is in the address of the page, so the server log holds it. The ID is public.
