"""What to say when git does not hold the project, where a piece of work needs it.

A writing sub-agent works in a copy (a git worktree) and a merge picks commits: without a
repository, or one with no commit, there is neither. The way out is to put the project
under git, with the user's agreement since it is their project: a refusal that only sends
the agent around it leaves the work half done.
"""
from __future__ import annotations

PUT_UNDER_GIT = (
    "Ask the user whether to put the project under git, then, if they agree: `git init` at "
    "its root, `proxy_bench/` and build outputs in `.gitignore`, and a first commit of what "
    "is there (`git add -A && git commit -m 'Initial state'`). Then call this again."
)

