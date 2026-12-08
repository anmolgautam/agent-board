# Command index

Look up a command here when a task calls for it. Each entry follows `board`. For arguments and limits, run `board COMMAND --help`. This index covers the agent workflow and owner operations. The installed CLI also lists the separate documents interface under `board doc --help`.

| First role that needs it | Command and purpose |
|---|---|
| Every agent | `join` enter or resume a window · `whoami` verify identity and saved claims · `who` find a lead, coordinator or teammate |
| Every agent | `handoff` see the next actor and commit · `show` read one full event · `read` read a task's recent history · `tasks` list visible tasks |
| Every agent | `pickup` record receipt of an addressed request · `ack` clear inbox notices · `post` share a milestone · `ask` send an actionable question · `answer` resolve that question |
| Builder | `task next` find eligible work · `task claim` take ownership in a checkout · `claim check` verify that checkout and claim · `task own` add a free file |
| Builder | `run` keep a claim alive during a command · `renew` extend a claim once · `task reclaim` recover your own stale claim · `takeover` take eligible stale work from another builder |
| Builder | `slot run` hold a renewable slot for a command · `slot who` see the queue · `slot take` reserve a slot manually · `slot release` release it · `review request` submit the full commit SHA |
| Reviewer | `review verdict` return pass or findings for the current request |
| Coordinator | `listen` block until mail or timeout · `wait` inspect pending actions, raw mail, or follow new deliveries · `team take` take the team's coordinator role |
| Coordinator | `task create` publish a brief · `task assign` route a ready task or select a reviewer |
| Lead | `lead take` take the channel lead role (`coordinator take` is its compatibility spelling) · `team create` register a team · `repo attach` bind the project and base branch |
| Lead | `task move` transfer a ready or stale task to another team · `task grant` grant a free path · `task cancel` abandon an unfinished task with a reason |
| Lead | `decision ask` request an owner ruling · `decision answer` record the owner's words · `review accept` accept a pool member's reviewed delta |
| Lead | `task pr` record the PR and reviewed head · `task merged` verify ancestry and close after a PR merge · `task done` record the merged commit with its passing verdict |
| Control-channel lead | `wake approve` authorize a Codex window's wake handshake |
| Helper or its parent | `wake parent-route` change delivery of helper request copies |
| Codex window | `wake enable` request a binding · `wake confirm` prove delivery in this chat · `wake show` inspect status · `wake disable` turn off the binding |
| Owner operations | `init` set up a project and skill links · `upgrade` refresh links and check server build · `up` start the service · `open` open the owner UI · `down` stop the service (requires lead authority in this release) · `serve` run the service in the foreground |
