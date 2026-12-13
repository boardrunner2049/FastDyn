"""Browse captured helper calls and select proven call sites for a catalog."""

import json


def site_id(row):
    return f"{row['snapshot_id']}/{row['unit']}@{row['call_off']:#x}"


def read_rows(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


def describe(row):
    constants = " ".join(f"a{i}={v:#x}" for i, v in row["constants"].items())
    status = row.get("reason") or constants or row.get("model") or "no proven scalar binding"
    if not row.get("reason") and not row.get("selector"):
        status += f" ({row.get('selector_reason') or 'no exact site selector'})"
    count = row["site_calls"] if row["site_calls"] is not None else "?"
    return f"{site_id(row)}  {row['helper'] or '?'}  {count}  {status}"


def summarize(rows):
    """Count covered and provable calls per helper without loading the whole inventory."""
    groups = {}
    for row in rows:
        key = row["kind"], row["helper"]
        group = groups.setdefault(key, {"kind": key[0], "helper": key[1], "sites": 0,
                                        "proven_sites": 0, "site_calls": None})
        group["sites"] += 1
        group["proven_sites"] += not row.get("reason") and bool(row["constants"] or row.get("model"))
        if row["site_calls"] is not None:
            group["site_calls"] = (group["site_calls"] or 0) + row["site_calls"]
    return sorted(groups.values(), key=lambda g: (g["kind"], -g["sites"], g["helper"] or ""))


def resolve_sites(rows, requested):
    ids = {site_id(row) for row in rows}
    chosen = set()
    for name in requested:
        if name in ids:
            chosen.add(name)
            continue
        matches = [uid for uid in ids if uid.rsplit("/", 1)[-1] == name]
        if len(matches) != 1:
            why = "ambiguous" if matches else "unknown"
            raise ValueError(f"{why} site {name!r}. Use an ID from scopt helper-sites.")
        chosen.add(matches[0])
    return chosen


def interactive_sites(rows, initial=()):
    """Choose calls by displayed number. Keep browsing independent of LLVM."""
    import click

    chosen = set(initial)
    indexed = dict(enumerate(rows, start=1))
    matches = list(indexed)
    page_size, offset = 12, 0

    def page():
        for n in matches[offset:offset + page_size]:
            mark = "*" if site_id(indexed[n]) in chosen else " "
            click.echo(f"{mark}{n:5}  {describe(indexed[n])}")
        click.echo(f"{len(matches)} matching calls, {len(chosen)} selected")

    def number(arg):
        if not arg.isdecimal() or int(arg) not in indexed:
            raise ValueError("enter a displayed site number")
        return indexed[int(arg)]

    click.echo("Commands: list [helper], next, show N, add N, remove N, all, build, quit")
    page()
    while True:
        command, _, arg = click.prompt("helpers", prompt_suffix="> ").strip().partition(" ")
        arg = arg.strip()
        try:
            if command == "list":
                matches = [n for n, row in indexed.items() if arg in (row["helper"] or "")]
                offset = 0
                page()
            elif command == "next":
                offset = min(offset + page_size, max(0, ((len(matches) - 1) // page_size) * page_size))
                page()
            elif command == "show":
                click.echo(json.dumps(number(arg), indent=2))
            elif command in ("add", "remove"):
                row = number(arg)
                if command == "add":
                    if row.get("reason") or not row.get("selector"):
                        raise ValueError(row.get("reason") or row.get("selector_reason") or "no exact site selector")
                    chosen.add(site_id(row))
                else:
                    chosen.discard(site_id(row))
                click.echo(f"{len(chosen)} sites selected")
            elif command == "all":
                chosen.update(site_id(indexed[n]) for n in matches
                              if not indexed[n].get("reason") and indexed[n].get("selector"))
                click.echo(f"{len(chosen)} sites selected")
            elif command == "build":
                if not chosen:
                    raise ValueError("select a call first")
                return chosen
            elif command == "quit":
                raise click.Abort()
            else:
                click.echo("Use list, next, show, add, remove, all, build or quit.")
        except ValueError as exc:
            click.echo(str(exc))


def select_facts(inventory, facts, helpers, site_names, interactive, destination):
    """Select from this capture's proofs and bind explicit sites to portable TB coordinates."""
    requested = set(site_names)
    helper_filter = set(helpers)
    found_helpers = set()
    rows = []
    for row in read_rows(inventory):
        if helper_filter and row["helper"] not in helper_filter:
            continue
        found_helpers.add(row["helper"])
        if interactive:
            rows.append(row)
        elif requested:
            uid = site_id(row)
            if uid in requested or uid.rsplit("/", 1)[-1] in requested:
                rows.append(row)
    missing = helper_filter - found_helpers
    if missing:
        raise ValueError(f"unknown helpers: {', '.join(sorted(missing))}")
    exact = bool(site_names or interactive)
    chosen = resolve_sites(rows, site_names)
    if interactive:
        chosen = interactive_sites(rows, chosen)

    by_id = {site_id(r): r for r in rows}
    for uid in sorted(chosen):
        row = by_id[uid]
        if row.get("reason") or not row.get("selector"):
            raise ValueError(f"{uid}: {row.get('reason') or row.get('selector_reason') or 'no exact site selector'}")
    if exact:
        # Snapshot IDs and host offsets do not exist during retranslation. Reject
        # ambiguous selections when two captured sites share the same native key.
        keys = {tuple(sorted(by_id[uid]["selector"].items())) for uid in chosen}
        contexts = {tuple((k, v) for k, v in key if k != "ordinal") for key in keys}
        for row in read_rows(inventory):
            if (row.get("selector") and tuple(sorted(row["selector"].items())) in keys
                    and site_id(row) not in chosen):
                raise ValueError(f"same translation site also appears as {site_id(row)}; select both occurrences")
            if row.get("tb_context") and tuple(sorted(row["tb_context"].items())) in contexts:
                raise ValueError(f"cannot distinguish the selected TB from {site_id(row)} in another capture")

    selected = {}
    roots = set()
    with destination.open("w") as out:
        for fact in read_rows(facts):
            uid = site_id(fact)
            if (helper_filter and fact["helper"] not in helper_filter) or (exact and uid not in chosen):
                continue
            if exact:
                selected[uid] = by_id[uid]["selector"]
            roots.add(fact["helper"])
            out.write(json.dumps(fact, separators=(",", ":")) + "\n")
    if exact and selected.keys() != chosen:
        raise ValueError("some selected sites have no matching binding proof")
    return roots, selected if exact else None
