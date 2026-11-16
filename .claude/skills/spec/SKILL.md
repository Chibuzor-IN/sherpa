---
name: spec
description: Write a new feature spec for Sherpa in specs/. Use when the user wants to spec, plan or design a feature, or says "let's write a spec", "new spec", "spec this out" or /spec. Talks the feature through, grills the user on blind spots, then writes the spec in the house style.
---

# Writing a spec for Sherpa

Sherpa is built spec first. A spec in `specs/` says what a feature does, the data involved and how to check it works. Coding agents implement against it and changes are reviewed against it. If code and spec disagree, the spec wins. So a spec must be complete enough to implement without asking, and short enough to read in one sitting.

The work has three stages. Do not write the spec file until stage 2 is finished.

## 1. Talk about the feature

1. Read every existing spec in `specs/` the feature touches, then the code it touches (`indexer/` for projects, entities, references, parsing and indexing tasks; `query/` for the agent; `evals/` for benchmarks). Know what exists before asking anything.
2. Let the user describe the feature. If they already did, restate it back in two or three sentences: what it builds and where it sits (indexing, reference finding, the query agent, the API, evals).
3. Say which earlier specs it will add to or override, and which files it will touch.

## 2. Grill on blind spots

Find what the user hasn't decided yet and ask about it before writing. This is the most valuable part of the process; don't rush it.

- Ask 2 to 4 questions at a time, most consequential first. Each question gets your recommended answer and one line of why, so the user can just say "yes".
- Never ask what the code or the existing specs already answer. Look it up.
- Keep going in rounds until nothing is open. Then say so and list the decisions made.
- Push back when a choice adds complexity the goals don't need. Simpler wins.

Blind spots to check, where they apply:

- **Scope.** What is explicitly not part of this? What is deferred to a later spec?
- **Data.** New models or fields, their types, who writes them, migrations. What happens on re-index or incremental update? Does it cascade when a project or entity is deleted?
- **Seams.** Which existing function, task, parser or agent tool does this replace or plug into? Is the default changing, or only behind a flag?
- **Languages.** Which languages does it cover (Python via stack graphs, others via LSP)? What happens for the rest?
- **Scale.** Does it hold up on a large project? Anything that runs per entity or per file needs a cost.
- **Failure.** What happens when an LLM call, parser, LSP server or task fails? Retries, statuses, what gets recorded.
- **Prompts and tools.** Exact text for any new prompt, and the schema for any structured output or agent tool.
- **Settings.** New settings, env vars and their defaults.
- **Dependencies.** New packages (`requirements.txt`, `make install`), and whether they're already installed transitively.
- **Checking it works.** The one or two tests that matter, and the eval run (e.g. contextbench) or manual check that proves the feature does its job.
- **Overrides.** Anything in an earlier spec this contradicts.

## 3. Write the spec

Name the file `specs/<topic>.md` in kebab case. If `specs/` has other specs, read two recent ones first and match them.

When it's written, give the user a short summary of the decisions and anything you assumed, and iterate on their feedback. Don't implement the feature and don't commit unless asked.

### Structure

Use these sections in this order. Leave out any that don't apply; a small spec can be 40 lines.

```markdown
# <Name>

One to three sentences: what this builds and how it works. Name the earlier specs it builds on or replaces.

## Goals

- Outcomes, each checkable

## Out of scope

- **Thing left out.** One line on why, or where it goes instead

## Overrides to earlier specs

This spec adds to and overrides the following. Where they disagree, this spec wins.

`<earlier-spec>.md`:
- What changes, exactly

## Layout

(file tree with a `#` comment per file; mark additions with `+` or `# new`)

## Settings (`webserver/settings/...`)

## Data model

## <Component> (`path/to/file.py`)

(one section per component)

## Tests

Keep tests minimal. ...

## Acceptance criteria

1. ...
```

### How to lay out the info

- **Data models** as tables: `| Field | Type | Notes |`, with the full Django type (`ForeignKey(Project, on_delete=CASCADE, related_name="entities")`). Choices and `Meta` options on their own lines below the table.
- **Signatures** as Python stubs ending in `...`, then prose or numbered steps for what they do. Match the repo's quote style (double quotes).
- **Flows** as numbered steps. **Lifecycles** as an ASCII diagram plus one bullet per state.
- **Prompts** in a `text` block headed `NAME (starting point; expect tuning)`, full text.
- **Commands** in a code block with their flags, then bullets for defaults and errors.
- **API endpoints** as method and path, then request and response JSON.
- Put the file path in the section heading, e.g. "## Reference finder (\`indexer/reference_finder.py\`)".
- Use Sherpa's own examples (a project, an entity, a reference, one of the sample projects), not foo/bar.

### How to write it

- **Always use super simple language with minimal jargon.** The readers are engineers, but it should be effortless to read. Prefer everyday words ("finds", "saves", "checks") over technical ones ("resolves", "persists", "validates"). When a technical term is the right word, just use it, without explaining it. Never use a term just because it sounds precise.
- State decisions as facts. "Retries are out of scope", not "we might consider retries".
- Exact names, paths, values and thresholds. Nothing left for the implementer to pick unless the spec says so ("first confirm the version you pick supports...").
- Give the why in one sentence where it isn't obvious, right next to the rule. No background essays.
- Short sentences, plain words. No filler, no marketing tone, no em dashes (use colons, commas or parentheses).
- Bullets don't end in full stops.
- **Tests**: start with "Keep tests minimal." and describe the one or two tests that matter concretely: setup, what's patched (e.g. the LLM call), the call, the expected result. "No new tests" is fine when the change is a prompt tweak; say what checks it instead.
- **Acceptance criteria**: numbered and checkable. Usually: the tests pass; `manage.py check` passes and `manage.py makemigrations --check` is clean; then the real-world check (an eval run, indexing a sample project, a question the agent must answer correctly).
