# Model tiers

Which model and effort level fits which kind of work, for the main session and for subagent dispatches (`model:` on the call). A repo's own agent roster takes precedence.

`hooks/model_advisor.py` reads the table below to suggest a switch before a task starts: keep its columns, keep one tier per row from cheapest to strongest, and keep keywords as comma-separated words or short phrases (each also matches its -s, -es, -ed and -ing forms). A workflow the prompt names decides first: `superpowers:brainstorming` or `superpowers:writing-plans` means fable, `subagent-driven` means sonnet.

| Model | Effort | Use for | Keywords |
|---|---|---|---|
| haiku | | Mechanical sweeps, or a brief that already holds the complete code | rename, typo, reformat, bump, sort imports, replace all, find all, list all, move files |
| sonnet | high | Implementation: the default for writing and fixing code | implement, add, build, fix, write, create, wire, hook up, update, change, test |
| opus | xhigh | Risky or tangled work: debugging, migrations, refactors, the riskiest task in a plan; plan-vetting where the planner was Fable | debug, race, deadlock, leak, concurrency, migrate, migration, refactor, rewrite, optimise, optimize, performance, flaky, crash, intermittent |
| fable | xhigh | Brainstorming, specs, plans and reviews; drop to high once a plan is vetted | plan, planning, design, architect, architecture, brainstorm, review, audit, assess, evaluate, compare, trade-off, strategy, investigate, root cause, why does, how should, should we |
