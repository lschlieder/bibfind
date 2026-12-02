# <span style="color:blue">Human written readme in blue</span>

<span style="color:blue">This is a small agent written tool in python to look up bibtex citations mostly for agent use to keep hallucinated entries and check DOIs etc.</span>

<span style="color:blue">Usage</span>

<span style="color:blue">`uv run bibfind "title/DOI"`</span>

<span style="color:blue">It should return either a matching paper, or multiple results, if the input was ambigous.</span>

<span style="color:blue">Known problems:</span>

- <span style="color:blue">The search is terrible when finding books</span>

# bibfind

Registry-grounded BibTeX. Given a paper, it fetches metadata from Crossref,
OpenAlex, DataCite (which also serves arXiv) or PubMed and renders BibTeX from
what those registries actually returned.

The rule the code enforces: **no field is written that no registry supplied.**
A missing volume is omitted, not guessed. A name that matches nothing returns
`not_found` and no entry at all, rather than a plausible-looking citation.

## Install

Requires Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/). From the repo
root:

```sh
uv tool install .
```

That puts both `bibfind` and `bibfind-mcp` on your PATH (in `~/.local/bin`).
To track a local working copy live, reinstall editable:

```sh
uv tool install --editable --force .
```

Remove with `uv tool uninstall bibfind`. Without uv, `pipx install .` works
too — the package has no runtime dependencies.

## Use

```sh
bibfind "Optuna: A Next-generation Hyperparameter Optimization Framework"
bibfind "10.1145/3292500.3330701"
bibfind "arXiv:1706.03762"
bibfind "PMID:43096077"
bibfind "optuna kdd 2019"           # ambiguous: lists candidates, asks
bibfind --json "attention is all you need"
bibfind --no-verify "10.1145/..."   # skip the second-source cross-check
bibfind --legacy "10.1145/..."      # transliterate for classic BibTeX
bibfind doctor                      # probe every registry from here
```

Output is either an entry, a ranked list of candidates, or a refusal. Exit
status is always 0; read `status` in `--json` output.

Set a contact address to join the Crossref/OpenAlex polite pools:

```sh
export BIBFIND_MAILTO="you@example.com"
```

## What it does not do

- It does not search the open web, Google Scholar, or publisher pages.
- It does not merge fields across registries silently. The only cross-source
  step is `--verify`, which compares title/author/year/venue and reports
  disagreement instead of resolving it.
- It does not invent entries for papers that do not exist in a registry.

## Sources

| Source | Used for | Note |
|---|---|---|
| Crossref | DOI records, journal metadata | primary for `10.*` except DataCite prefixes |
| OpenAlex | fuzzy search, cross-check, citation counts | no key needed |
| DataCite | datasets, software, Zenodo, **arXiv** | `10.48550/arXiv.*` |
| doi.org (CSL-JSON) | last-resort resolver | any registration agency |
| PubMed | `PMID:` lookups | resolves to a DOI, then Crossref |
| arXiv HTML | fallback when DataCite lacks a record | `citation_*` meta tags |

## MCP server

`bibfind-mcp` speaks MCP over stdio and exposes two tools: `resolve` and
`doctor`.

OpenCode is already wired (`opencode mcp add bibfind --global -- bibfind-mcp`):

```json
{
  "mcp": {
    "servers": {
      "bibfind": {
        "type": "local",
        "command": ["~/.local/bin/bibfind-mcp"]
      }
    }
  }
}
```

The agent lives in `~/.config/opencode/agents/bibtex.md`. It denies every
permission except `bibfind_*`, so it has no shell, no filesystem and no web
access — the resolver is its only view of the world.

```sh
opencode run --agent bibtex --model lmstudio/qwen/qwen3.8-27b \
  "BibTeX for the Optuna paper from KDD 2019"
```

LM Studio (`~/.lmstudio/mcp.json`, already wired):

```json
{
  "mcpServers": {
    "bibfind": { "command": "~/.local/bin/bibfind-mcp", "args": [] }
  }
}
```

Then create a preset and paste `prompts/lmstudio-system.md` into its system
prompt. LM Studio has no agent files, so the preset is the agent.

## Layout

```
src/bibfind/sources.py   fetch + normalize each registry into one Record
src/bibfind/bibtex.py    Record -> BibTeX (escaping, keys, entry types)
src/bibfind/cli.py       routing, verification, gap reporting, doctor
src/bibfind/mcp.py       MCP stdio wrapper
```
