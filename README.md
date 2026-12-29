# fasterbio

A curated table of bioinformatics tools that were recently rewritten or sped up, mostly with
AI, along with the original tools they derive from.

- [`tools.tsv`](tools.tsv) is the table, one row per tool.
- [`categories.tsv`](categories.tsv) defines the categories.
- [`index.html`](index.html) is the web page that shows the table.
- [`AGENTS.md`](AGENTS.md) defines the columns and the curation rules, for people and AI agents.

Speedups and output parity are the authors' claims. They have not been tested here.

To add a tool, give an AI agent working in this repository a link to it, or run
`fasterbio.py` yourself:

```sh
python3 fasterbio.py look https://github.com/USER/REPO
python3 fasterbio.py add NAME https://github.com/USER/REPO Rewrite category=... derived_from=...
python3 fasterbio.py check
```

## Web page

`index.html` reads the two TSV files each time it is opened, so there is nothing to build. To
serve it with GitHub Pages, publish the root of the `master` branch. To view it locally:

```sh
python3 -m http.server 8000 --bind 127.0.0.1   # then open http://127.0.0.1:8000
```

Keep `--bind 127.0.0.1`. Without it, others on your network can read this directory, including
a saved `.github_token`.
