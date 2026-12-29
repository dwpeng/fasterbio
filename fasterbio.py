#!/usr/bin/env python3
"""Maintain tools.tsv, the master table of rewritten and accelerated bioinformatics tools.

  fasterbio.py look URL                          show GitHub facts and matching rows (read-only)
  fasterbio.py add NAME URL TYPE [col=value ...] add a row
  fasterbio.py set ID col=value ...              change columns of a row
  fasterbio.py remove ID ...                     delete rows
  fasterbio.py update [--from ID | --missing | ID ...]   refresh GitHub columns
  fasterbio.py check                             validate the table

Columns and curation rules are defined in AGENTS.md. A GitHub token raises the limit from
60 to 5000 requests per hour. It is read from GITHUB_TOKEN or the file .github_token.
"""
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

DIR = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(DIR, "tools.tsv")
CATEGORIES = os.path.join(DIR, "categories.tsv")
TOKEN_FILE = os.path.join(DIR, ".github_token")  # ignored by git

COLUMNS = ["id", "name", "type", "category", "language", "url", "derived_from", "ai", "parity",
           "reference", "date_added", "gh_user", "gh_repo", "license", "first_commit",
           "last_commit", "commits", "stars", "description", "tags"]
FROZEN = {"id", "date_added"}  # written once by "add"
STATS = ["first_commit", "last_commit", "commits", "stars"]  # rewritten by "update"
TYPES = {"Original", "Rewrite", "Speedup"}
AI = {"yes", "no", "unknown"}
PARITY = {"identical", "near", "different", "unknown"}
TAGS = {  # allowed tag keys and the pattern of their values
    "agent": r"[a-z0-9-]+",
    "ai_src": r"readme|docs|commits|paper|blog",
    "speedup": r"\d+(\.\d+)?(-\d+(\.\d+)?)?x",
    "hw": r"gpu",
    "scope": r"partial",
    "status": r"superseded",
    "base": r"[0-9a-f]{7,40}",
}
MAX_DESC = 160

# Signs of a coding agent in a commit. "Claude" alone is also a human first name.
AGENTS = [
    ("claude", r"noreply@anthropic\.com|claude (code|opus|sonnet|haiku|fable)"),
    ("codex", r"\bcodex\b|noreply@openai\.com"),
    ("copilot", r"\bcopilot\b"),
    ("cursor", r"cursoragent|cursor agent"),
    ("gemini", r"gemini[- ](cli|code)|google-labs-jules"),
    ("devin", r"devin-ai"),
    ("aider", r"\baider\b"),
]


class Error(Exception):
    pass


class RateLimit(Error):
    pass


# ---------- GitHub ----------

_cache = {}


def token():
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"].strip()
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    return ""


def api(path):
    """GET a GitHub API path. Returns (json, number of the last page)."""
    if path in _cache:
        return _cache[path]
    req = urllib.request.Request("https://api.github.com" + path,
                                 headers={"Accept": "application/vnd.github+json"})
    if token():
        req.add_header("Authorization", "Bearer " + token())
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data, link = json.load(r), r.headers.get("Link") or ""
    except urllib.error.HTTPError as e:
        if e.code == 429 or (e.code == 403 and e.headers.get("x-ratelimit-remaining") == "0"):
            reset = e.headers.get("x-ratelimit-reset")
            when = datetime.datetime.fromtimestamp(int(reset)).strftime("%H:%M") if reset else "later"
            raise RateLimit(f"GitHub rate limit reached; resets at {when}") from None
        if e.code == 401:
            raise Error("GitHub rejected the token; it may be mistyped or expired") from None
        raise Error(f"GitHub returned {e.code} for {path}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise Error(f"cannot reach GitHub: {e}") from None
    m = re.search(r'[?&]page=(\d+)[^>]*>; rel="last"', link)
    _cache[path] = (data, int(m.group(1)) if m else 1)
    return _cache[path]


def parse_github(url):
    """Split a GitHub URL into (user, repo, branch or tag, directory); None if it is not a repo URL."""
    m = re.match(r"https?://(?:www\.)?github\.com/([^/]+)/([^/?#]+)(?:/tree/([^/?#]+)(?:/([^?#]+))?)?/?$", url)
    return m.groups() if m else None


def day(commit, who):
    return commit["commit"][who]["date"][:10]


def commits_path(full_name, branch, directory, per_page, page=1):
    q = {"sha": branch, "per_page": per_page, "page": page}
    if directory:
        q["path"] = directory
    return f"/repos/{full_name}/commits?" + urllib.parse.urlencode(q)


def own_commits(meta, base, per_page):
    """Compare a repo with the history it inherited: up to commit "base", or else its GitHub
    parent. The commits listed are the repo's own, oldest first."""
    if not base:
        p = meta["parent"]
        base = f'{p["owner"]["login"]}:{p["name"]}:{p["default_branch"]}'
    return api(f'/repos/{meta["full_name"]}/compare/{urllib.parse.quote(base)}...'
               f'{urllib.parse.quote(meta["ref"])}?per_page={per_page}')[0]


def github_stats(user, repo, url, own_only, base=None):
    """Return (repo metadata, stats). With own_only, commits inherited from a parent are not
    counted: those a GitHub fork shares with its parent, or those up to commit "base".
    History is read from the default branch, unless the URL names a branch or tag without a
    directory. The metadata returned has it as "ref"."""
    meta, _ = api(f"/repos/{user}/{repo}")
    gh = parse_github(url)
    directory = urllib.parse.unquote(gh[3]) if gh and gh[3] else None
    branch = urllib.parse.unquote(gh[2]) if gh and gh[2] and not directory else meta["default_branch"]
    meta, full = dict(meta, ref=branch), meta["full_name"]
    st = {"stars": str(meta["stargazers_count"]), "commits": "0", "first_commit": ".", "last_commit": "."}

    head, n = api(commits_path(full, branch, directory, 1))
    if not head:
        if directory:
            raise Error(f"no commits touch '{directory}' in {full}; is the URL right?")
        return meta, st
    if own_only and not directory and (base or meta["fork"]):
        cmp = own_commits(meta, base, 1)
        if base and cmp["behind_by"]:
            raise Error(f"commit {base} is not in the history of {full}, branch {branch}")
        n = cmp["ahead_by"]
        if n == 0:
            return meta, st
        first = cmp["commits"][0]
    else:
        first = api(commits_path(full, branch, directory, 1, n))[0][0] if n > 1 else head[0]
    st.update(commits=str(n), first_commit=day(first, "author"), last_commit=day(head[0], "committer"))
    return meta, st


def spdx(meta):
    s = (meta.get("license") or {}).get("spdx_id")
    return s if s and s != "NOASSERTION" else None


def language(meta):
    return {"Cuda": "CUDA"}.get(meta["language"], meta["language"])


def agent_commits(meta, directory, n, base=None):
    """Count agent marks in the oldest and latest commits, up to 100 each, of the n that belong
    to the tool. The oldest matter most, because a rewrite is mostly written at the start.
    Returns [(which, commits seen, commits with marks, {agent: commits})]."""
    def path(page=1):
        return commits_path(meta["full_name"], meta["ref"], directory, 100, page)

    samples = [("latest", api(path())[0][:n])]
    if n > 100:
        if not directory and (base or meta["fork"]):
            samples.append(("oldest", own_commits(meta, base, 100)["commits"]))
        else:
            last = (n + 99) // 100
            tail = api(path(last))[0]
            if len(tail) < 100:
                tail = api(path(last - 1))[0] + tail
            samples.append(("oldest", tail[-100:]))
    result = []
    for which, commits in samples:
        marked, by = 0, {}
        for c in commits:
            c = c["commit"]
            text = [f'{c["author"]["name"]} <{c["author"]["email"]}>']
            text += re.findall(r"(?im)^.*(?:co-authored-by|generated (?:with|by)|assisted-by).*$", c["message"])
            text = "\n".join(text)
            found = [name for name, pat in AGENTS if re.search(pat, text, re.I)]
            marked += bool(found)
            for name in found:
                by[name] = by.get(name, 0) + 1
        result.append((which, len(commits), marked, by))
    return result


# ---------- table ----------

def load():
    if not os.path.exists(TABLE):
        return []
    with open(TABLE, encoding="utf-8", newline="") as f:
        lines = f.read().split("\n")
    if lines[-1] == "":
        lines.pop()
    if not lines or lines[0].split("\t") != COLUMNS:
        raise Error("tools.tsv: the header does not match the expected columns")
    rows, bad = [], []
    for i, line in enumerate(lines[1:], 2):
        f = line.split("\t")
        if len(f) != len(COLUMNS):
            bad.append(f"line {i}: {len(f)} fields instead of {len(COLUMNS)}")
        rows.append(dict(zip(COLUMNS, f)))
    if bad:
        raise Error("tools.tsv: " + "; ".join(bad))
    return rows


def save(rows):
    """Validate, then replace the table in one step, so a refused change leaves it untouched."""
    errors = validate(rows)
    if errors:
        raise Error("table not changed:\n  " + "\n  ".join(errors))
    rows.sort(key=lambda r: (r["id"].casefold(), r["id"]))
    tmp = TABLE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("\t".join(COLUMNS) + "\n")
        for r in rows:
            f.write("\t".join(r[c] for c in COLUMNS) + "\n")
    os.replace(tmp, TABLE)


def categories():
    with open(CATEGORIES, encoding="utf-8") as f:
        return {line.split("\t")[0] for line in f.read().splitlines()[1:] if line}


def split(value):
    return [] if value == "." else value.split(",")


def tag(row, key):
    return next((t.partition(":")[2] for t in split(row["tags"]) if t.startswith(key + ":")), None)


def row_stats(row):
    return github_stats(row["gh_user"], row["gh_repo"], row["url"], row["type"] != "Original", tag(row, "base"))


def is_date(s):
    try:
        return bool(re.fullmatch(r"\d{4}-\d\d-\d\d", s) and datetime.date.fromisoformat(s))
    except ValueError:
        return False


def validate(rows):
    errors, vocab = [], categories()
    parents, seen_id, seen_tool = {}, set(), set()
    for r in rows:
        parents[r["id"]] = split(r["derived_from"])

    for r in rows:
        def err(msg):
            errors.append(f'{r["id"]}: {msg}')

        for c in COLUMNS:
            if r[c] == "" or r[c] != r[c].strip() or re.search(r"[\t\r\n]", r[c]):
                err(f"{c} is empty or has stray whitespace (use '.' for missing)")
        for c in ("category", "language", "derived_from", "reference", "tags"):
            v = split(r[c])
            if any(x == "" or x != x.strip() for x in v) or len(set(v)) != len(v):
                err(f"{c} has an empty, padded or repeated list item")

        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", r["name"]):
            err("name may only contain letters, digits and . _ + -")
        if not re.fullmatch(r".+-[0-9a-f]{6}", r["id"]):
            err("id is not name-xxxxxx")
        if r["id"] in seen_id:
            err("duplicate id")
        seen_id.add(r["id"])
        tool = (r["name"].casefold(), r["url"].casefold())
        if tool in seen_tool:
            err("duplicate (name, url)")
        seen_tool.add(tool)

        if r["type"] not in TYPES:
            err(f"type must be one of {sorted(TYPES)}")
        if r["ai"] not in AI:
            err(f"ai must be one of {sorted(AI)}")
        cats = split(r["category"])
        if not 1 <= len(cats) <= 2:
            err("category needs one or two values")
        for c in cats:
            if c not in vocab:
                err(f"category '{c}' is not in categories.tsv")
        if not re.fullmatch(r"https?://[^\s,]+", r["url"]):
            err("url is not a web address, or contains a comma (write it as %2C)")
        for x in split(r["reference"]):
            if not re.fullmatch(r"https?://\S+|10\.\d{4,9}/\S+", x):
                err(f"reference '{x}' is neither a URL nor a DOI like 10.1093/...")
        for c in ("date_added", "first_commit", "last_commit"):
            if r[c] != "." and not is_date(r[c]):
                err(f"{c} is not a YYYY-MM-DD date")
        if r["date_added"] == ".":
            err("date_added is missing")
        for c in ("commits", "stars"):
            if r[c] != "." and not r[c].isdigit():
                err(f"{c} is not a number")
        if (r["gh_user"] == ".") != (r["gh_repo"] == "."):
            err("gh_user and gh_repo must be set together")
        if len(r["description"]) > MAX_DESC:
            err(f"description is longer than {MAX_DESC} characters")

        keys = []
        for t in split(r["tags"]):
            k, _, v = t.partition(":")
            keys.append(k)
            if k not in TAGS:
                err(f"unknown tag key '{k}' (allowed: {', '.join(TAGS)})")
            elif not re.fullmatch(TAGS[k], v):
                err(f"tag '{t}' has an invalid value")
        if "base" in keys and (r["type"] == "Original" or (parse_github(r["url"]) or [None] * 4)[3]):
            err("tag base does not apply to an Original or to a tool in a directory")
        if r["ai"] == "yes" and "ai_src" not in keys:
            err("ai is yes, so tags needs ai_src:... to say where the evidence is")

        if r["type"] == "Original":
            if parents[r["id"]] != [r["id"]]:
                err("an Original must have its own id in derived_from")
            if r["parity"] != ".":
                err("an Original must have parity '.'")
        else:
            if not parents[r["id"]] or r["id"] in parents[r["id"]]:
                err(f'a {r["type"]} needs the ids of its parents, not its own, in derived_from')
            if r["parity"] not in PARITY:
                err(f"parity must be one of {sorted(PARITY)}")
            for p in parents[r["id"]]:
                if p not in parents:
                    err(f"parent '{p}' has no row; add it first")

    # A cycle is left over when rows whose parents are all resolved are removed repeatedly.
    left = {k: {p for p in v if p != k and p in parents} for k, v in parents.items()}
    while True:
        done = [k for k, v in left.items() if not v & left.keys()]
        if not done:
            break
        for k in done:
            del left[k]
    if left:
        errors.append("derived_from has a cycle involving: " + ", ".join(sorted(left)))
    return errors


# ---------- commands ----------

def clean_url(url):
    url = re.sub(r"\.git$", "", url.strip().rstrip("/"))
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise Error(f"'{url}' is not a web address")
    host = p.netloc.lower()
    if host in ("github.com", "www.github.com"):
        url = urllib.parse.urlunsplit(("https", "github.com", p.path.rstrip("/"), "", ""))
        if not parse_github(url):
            raise Error(f"'{url}' is not a GitHub repo, or a branch, tag or directory in one (.../tree/BRANCH/DIR)")
        return url
    return urllib.parse.urlunsplit((p.scheme, host, p.path, p.query, p.fragment))


def assign(row, args, allowed):
    for a in args:
        c, eq, v = a.partition("=")
        if not eq or c not in COLUMNS:
            raise Error(f"'{a}' is not col=value with a known column")
        if c not in allowed:
            raise Error(f"column '{c}' cannot be set here")
        row[c] = v.strip() or "."


def find(rows, id_):
    for r in rows:
        if r["id"] == id_:
            return r
    raise Error(f"no row with id '{id_}'")


def fill_github(row, meta, stats):
    """Copy GitHub values into a row. Values set by hand win over GitHub's guesses."""
    row.update(stats)
    whole_repo = not (parse_github(row["url"]) or [None] * 4)[2]  # a directory or old version can differ
    if whole_repo and spdx(meta):
        if row["license"] == ".":
            row["license"] = spdx(meta)
        elif row["license"] != spdx(meta):
            print(f'warning: {row["id"]}: license is {row["license"]} here but {spdx(meta)} on GitHub', file=sys.stderr)
    if whole_repo and row["language"] == "." and language(meta):
        row["language"] = language(meta)
    if meta["full_name"].casefold() != f'{row["gh_user"]}/{row["gh_repo"]}'.casefold():
        print(f'warning: {row["id"]}: repo has moved to {meta["full_name"]}', file=sys.stderr)


def cmd_look(args):
    if len(args) != 1:
        raise Error("usage: look URL")
    url, rows = clean_url(args[0]), load()
    gh = parse_github(url)
    names = {(gh[1] if gh and not gh[3] else url.split("/")[-1]).casefold()}
    hits = [r for r in rows if r["url"].casefold() == url.casefold() or r["name"].casefold() in names
            or (gh and (r["gh_user"].casefold(), r["gh_repo"].casefold()) == (gh[0].casefold(), gh[1].casefold()))]
    print("Rows with the same URL, repo or name:", "" if hits else "none")
    for r in hits:
        print(f'  {r["id"]}\t{r["type"]}\t{r["url"]}')
    if not gh:
        print("Not a GitHub repo URL: fill in columns from the site itself")
        return
    user, repo, ref, directory = gh
    print(f'README:       https://raw.githubusercontent.com/{user}/{repo}/{ref or "HEAD"}/{directory + "/" if directory else ""}README.md')
    directory = urllib.parse.unquote(directory) if directory else None
    base = next((tag(r, "base") for r in hits if r["url"].casefold() == url.casefold()), None)
    meta, st = github_stats(user, repo, url, own_only=True, base=base)
    print(f'Repo:         {meta["full_name"]}' + (" (archived)" if meta["archived"] else ""))
    print(f'Description:  {meta["description"] or "."}')
    print(f'Homepage:     {meta["homepage"] or "."}')
    print(f'Language:     {language(meta) or "."} (main language of the whole repo)')
    print(f'License:      {spdx(meta) or "not recognized by GitHub; read the license file"}')
    if base:
        print(f"Base commit:  {base} (counts below exclude it and earlier commits)")
    elif meta["fork"]:
        print(f'Fork of:      {meta["parent"]["full_name"]} (counts below exclude inherited commits)')
    for c in STATS:
        print(f'{c + ":":<13} {st[c]}')
    samples = agent_commits(meta, directory, int(st["commits"]), base)
    for which, seen, marked, by in samples:
        detail = ", ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda x: -x[1]))
        print(f"Agent marks:  {marked} of the {which} {seen} commits" + (f" ({detail})" if detail else ""))
    if not any(marked for _, _, marked, _ in samples):
        print("              This does not show that AI was not used")


def cmd_add(args):
    if len(args) < 3 or any("=" in a for a in args[:2]):
        raise Error("usage: add NAME URL TYPE [col=value ...]")
    name, url, type_ = args[0], clean_url(args[1]), args[2]
    rows = load()
    row = dict.fromkeys(COLUMNS, ".")
    row.update(id=f"{name}-{hashlib.sha1(url.encode()).hexdigest()[:6]}", name=name, url=url, type=type_,
               date_added=datetime.date.today().isoformat(), ai="unknown")
    gh = parse_github(url)
    if gh:
        row["gh_user"], row["gh_repo"] = gh[:2]
    if type_ == "Original":
        row["derived_from"] = row["id"]
    else:
        row["parity"] = "unknown"
    assign(row, args[3:], set(COLUMNS) - FROZEN - {"name", "url", "type"})
    if any(r["id"] == row["id"] for r in rows):
        raise Error(f'{row["id"]} is already in the table; use "set" to change it')
    if row["gh_user"] != ".":
        try:
            fill_github(row, *row_stats(row))
        except RateLimit as e:
            print(f'warning: {e}; run "update --missing" then to fill the GitHub columns', file=sys.stderr)
    save(rows + [row])
    print("added", row["id"])
    print("  " + ", ".join(f"{c}={row[c]}" for c in ["language", "license"] + STATS))


def cmd_set(args):
    if len(args) < 2:
        raise Error("usage: set ID col=value ...")
    rows = load()
    row = find(rows, args[0])
    assign(row, args[1:], set(COLUMNS) - FROZEN)
    row["url"] = clean_url(row["url"])
    save(rows)
    print("changed", row["id"])


def cmd_remove(args):
    if not args:
        raise Error("usage: remove ID ...")
    rows = load()
    gone = {find(rows, a)["id"] for a in args}
    for r in rows:
        used = gone.intersection(split(r["derived_from"]))
        if used and r["id"] not in gone:
            raise Error(f'{r["id"]} derives from {", ".join(sorted(used))}; table not changed')
    save([r for r in rows if r["id"] not in gone])
    print("removed", ", ".join(sorted(gone)))


def cmd_update(args):
    rows = load()
    if args[:1] == ["--from"] and len(args) == 2:
        start = find(rows, args[1])
        todo = rows[rows.index(start):]
    elif args == ["--missing"]:
        todo = [r for r in rows if r["stars"] == "."]
    elif any(a.startswith("-") for a in args):
        raise Error("usage: update [--from ID | --missing | ID ...]")
    else:
        todo = [find(rows, a) for a in args] or rows
    todo = [r for r in todo if r["gh_user"] != "."]
    n, stopped = 0, None
    for r in todo:
        try:
            fill_github(r, *row_stats(r))
            n += 1
        except RateLimit as e:
            stopped = (e, r["id"])
            break
        except Error as e:
            print(f'warning: {r["id"]}: {e}; old values kept', file=sys.stderr)
    save(rows)
    print(f"updated {n} of {len(todo)} rows")
    if stopped:
        again = "--missing" if args == ["--missing"] else f"--from {stopped[1]}"
        raise RateLimit(f'{stopped[0]}. Then continue with "update {again}"')


def cmd_check(args):
    rows = load()
    errors = validate(rows)
    if errors:
        raise Error(f"{len(errors)} problem(s) in {len(rows)} rows:\n  " + "\n  ".join(errors))
    print(f"{len(rows)} rows, no problems")
    missing = [r["id"] for r in rows if r["gh_user"] != "." and r["stars"] == "."]
    if missing:
        print(f'{len(missing)} rows lack GitHub values; run "update --missing"')


def main():
    commands = {"look": cmd_look, "add": cmd_add, "set": cmd_set, "remove": cmd_remove,
                "update": cmd_update, "check": cmd_check}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__.strip())
    try:
        commands[sys.argv[1]](sys.argv[2:])
    except Error as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
