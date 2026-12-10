---
name: lab-map
description: Use when a request about a bench comes from the code map or the user names one (R3), or when asked to record an idea to study or try on a bench's code: records it with lab_map, studies or tries it with each variant measured from the same start and tagged in the trial's note, and closes it with what was found.
disable-model-invocation: false
---

A request is an idea put to you on a bench's code: what to look at or try (`idea`), on
which code (`targets`: files, or a file with a symbol and a line), of which `kind`
(method, algorithm, external, parallel, layout, precision, refactor, other), to `study`
or to `try`, maybe in several `variants`. Its record is what ties the trials to it.

## Record it first

`lab_map(op='open', name=<bench>, mode=..., kind=..., idea=..., targets=[...],
variants=[...])` numbers it (`R<n>`) and records the best's trial it starts from. A
request already open is `lab_map(op='get', request='R3')`, with the trials tagged for it.

## Study

Read the targets and what they call, profile them (`lab_profile(name, level='function',
focus=<file>)`), and change no file. Answer with what you found and what you would try,
then `lab_map(op='update', request='R3', status='proposed', summary=...)`. A study the
user wants tried becomes a try.

## Try

Every variant starts from the same code: `bench_decide(action='revert')` before each, so
the files are the best's. Tag each trial's note with the request, and the variant when
there are several: `bench_try(note='[R3] tile by 64')`, `[R3.2] ...` for the second. A
trial so tagged belongs to the request, and the map draws it there.

Each variant is judged as any trial is; keep what is accepted, revert the rest. An
external code (a library to install, a repository to clone) is asked of the user first.

## Close it

`lab_map(op='update', request='R3', status='done', summary=<what was tried and what each
measured>, conclusion=<what it means for the code>)`, or `status='dropped'` with why.
Say the same to the user in a few lines.
