"""What a sub-agent is told about its task: how to explore, how to work in its copy, and
the clock it holds open."""
from __future__ import annotations


# What an explorer owes back. Its own mode prompt already asks for cited prose; this
# says the part that is about the *parent*: a conclusion costs the caller a paragraph
# of context, the file contents it read would cost the window they were meant to save.
EXPLORE_BRIEF = (
    "You are an exploration sub-agent. Answer the question below by reading the code, "
    "and return a CONCLUSION: what you found, with the concrete file paths, symbols and "
    "line numbers that back each claim. Do not paste the file contents you read — the "
    "caller wants your finding, not your reading. Say plainly what you could not "
    "establish rather than guessing. You own the breadth of the sweep: search widely "
    "enough to be sure, then stop."
)

# Said to a child working in a copy of its own. Three facts it cannot infer: where it
# is, that its starting point is the last commit rather than the caller's current files,
# and that its work is kept by the commit MIMIR makes for it — not by the directory,
# which is reclaimed once newer copies need the room.
COPY_BRIEF = (
    "\n\nYou work in your OWN copy of the repository at {path}, on branch {branch}. It "
    "starts from the last commit, so uncommitted changes elsewhere are not here. Other "
    "sub-agents work on other copies at the same time: what you build, run and measure "
    "is yours alone, and nothing you do touches their files. When you finish, your "
    "changes are committed to your branch for you and this directory is later reclaimed "
    "— so leave the work in the files, and say in your answer what you changed and what "
    "it measured. If this task works an axis of a bench, fork it here first — "
    "lab_fork(name=<the bench>, axis=<your axis>) sets it up again for THIS copy — then "
    "measure the copy's start with the bench_setup call it proposes and work the axis "
    "with bench_try; your caller merges what you kept. An axis of a proxy's optimisation "
    "session forks likewise with proxy_manage(op='fork', name=<the session>, "
    "axis=<your axis>, confirm=True), references and suite shared."
)

# In place of COPY_BRIEF for a child that takes over another's copy: the copy does not
# start from the last commit, and what is already in it is the point.
CONTINUE_BRIEF = (
    "\n\nYou CONTINUE the work of sub-agent {previous}, which stopped as {state}. You "
    "work in its copy of the repository at {path}, on its branch {branch}: its changes "
    "are already here. Before changing anything, read what it did — `git status` and "
    "`git diff HEAD` for what it left uncommitted, `git log --oneline {base}..HEAD` for "
    "what it committed — and pick up where it stopped rather than starting again. Its "
    "checklist, if it kept one, is your todo list now. Other sub-agents work on other "
    "copies at the same time and nothing you do touches their files. When you finish, "
    "your changes are committed to {branch} for you, so leave the work in the files and "
    "say in your answer what you changed and what it measured, its part included. If "
    "it forked a bench here (lab_fork) or an optimisation session (proxy_manage(op='fork')), "
    "that fork is yours to go on with.\n\nIts task was:\n{task}\n\nWhat it handed back:\n{answer}"
)

# Added for a child that may submit to the cluster. Its jobs run from its copy, so it
# must know whether the compute nodes can see that copy at all.
SLURM_BRIEF = (
    "\n\nYou may submit Slurm jobs; each submission is put to the user first. Run them "
    "from THIS copy, with their output in it, so they cannot touch another sub-agent's "
    "files; the copy is kept while a job of yours is still running. A job you leave "
    "running when you finish is handed to your caller, so name it in your handoff."
)
SLURM_LOCAL_COPY_BRIEF = (
    " Your copy is on this machine's local disk ({path}), which compute nodes usually "
    "cannot read: a job that needs its files there will fail. Say so in your handoff "
    "rather than submitting one; the user can set `mimir.subagents.copiesDir` to a "
    "shared directory."
)

# What a working child owes back. It has its own todo list and its own scratchpad, and
# it may be one of several axes running at once — so what the caller needs from it is
# not only the result but the state: enough to carry the axis on with a fresh child
# rather than from the beginning.
WORK_BRIEF = (
    "You are a working sub-agent: one self-contained piece of a larger task, with your "
    "own context and your own todo list. Only the tools listed for you are available — "
    "nothing else is connected, so plan within them and say so if the task truly needs "
    "more. Take as many tool-call steps as the work needs; what bounds you is the "
    "clock, and you have {budget}. Well before it runs out, STOP and finish with a "
    "HANDOFF — what you established and how you verified it, what is left, and where it "
    "is (files, branch, scratchpad). A caller who gets your handoff can carry the work "
    "on; a caller who gets nothing pays for it twice."
)
