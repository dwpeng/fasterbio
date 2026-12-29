# fasterbio

A curated table of bioinformatics tools that were recently rewritten or sped up, mostly with
AI, along with the original tools they derive from.

- [`tools.tsv`](tools.tsv) is the table, one row per tool.
- [`categories.tsv`](categories.tsv) defines the categories.
- [`AGENTS.md`](AGENTS.md) defines the columns and the curation rules, for people and AI agents.

Speedups and output parity are the authors' claims. They have not been tested here.

To add a tool, give an AI agent working in this repository a link to it, or run
`fasterbio.py` yourself:

```sh
python3 fasterbio.py look https://github.com/USER/REPO
python3 fasterbio.py add NAME https://github.com/USER/REPO Rewrite category=... derived_from=...
python3 fasterbio.py check
```
