---
name: lab-merge
description: Use when the gains of several forks of a bench are to be put together: on your own as soon as two or more sub-agents' axes come back with accepted trials, or when asked ("merge the forks", "what do they give together"). Merges each fork's kept edit into the bench's files one at a time, measures each as a trial, resolves conflicts (asking the user when it is a choice of method) and reports what held.
disable-model-invocation: false
---

Each fork measured its edit alone, against the copy's own baseline. Nothing says the
edits add up: two can touch the same lines, one can take away what another gave (both cut
the same memory traffic, say). Only the merged code measured settles it. `lab_merge` puts
the edits together on the bench's files and has each one measured by the bench itself.

## What a fork brings

Its **kept** edit: the files of its baseline to the files of its best, read from the
bench's snapshots, never a branch tip (which may still hold a rejected attempt), so the
copy need not stand any more. A fork that kept nothing brings nothing and is named in the
plan's `refused`.

## When

Merging is your decision, not a request to wait for: as soon as two or more forks have
gains, plan and start it. What stays the user's: a choice of method in a conflict, and a
fork whose gain was lost in the merge.

## 1. Plan

`lab_merge(op='plan', name=<the bench>)` (every fork of it, or `benches=[...]`) is
read-only: each fork's gain alone and the files it changed, largest gain first, and
`overlapping`, the files two forks both changed. Tell the user what it found as you start.

## 2. Merge, one fork at a time

`lab_merge(op='start', name=..., benches=[...])` needs the bench's files to be its best's
(`bench_decide(action='revert')` first) and no trial running. Each step puts one fork's
edit on the files by a three-way merge and proposes `bench_try(note='merge: <fork> ...')`:
make that call, then `lab_merge(op='next')`, which reads its verdict. A fork whose merged
trial was not accepted is reverted and marked `lost_in_merge`.

### A conflict

`next` stops with each file's hunks (between `<<<<<<<` and `=======` what the bench holds,
after it the fork's). Decide what kind it is:

- **Trivial**: an import, neighbouring lines, a renamed variable, both sides with the
  same intent. Resolve it yourself in the files.
- **A choice of method**: two rewrites of one loop, two layouts of one array. Reason about
  what each buys and whether they combine, then ask the user with `ask_user_question`:
  both options, their cost, your recommendation. With no answer,
  `lab_merge(op='pause', question=...)` keeps the question; `next` goes on later.

Then `lab_merge(op='resolved', resolution=<how and why>)`, refused while a marker is
left, and measure as it proposes.

## 3. Report

The last `next`, or `lab_merge(op='report')`: each fork with its gain alone, its merged
trial's verdict, what was lost, and the bench's best. Give the user those figures. A fork
named in `warnings` lost its gain in the merge: reason about why, then ask whether to
drop it (`lab_merge(op='drop', benches=[...])` before its turn), keep it apart, or rework
that axis on the merged code. The merged code is in the user's files, uncommitted, for
them to review.

## Several combinations

When two forks are alternatives on the same kernel (the plan's `overlapping` foretells
it), measure each combination in a sub-agent's copy: fork the bench there and merge into
that fork. Compare their reports and say which you would keep.
