# Python dependencies

Two files list Thread's Python packages:

- `requirements.txt`: the packages that Thread uses directly and the range of versions allowed for each. Edit this one.
- `requirements-lock.txt`: the exact version, with checksums, of every package that gets installed, including those that our packages need. Do not edit this one by hand.

Our tests install from the lock file. A separate check fails if a locked version has a known vulnerability; it runs on each pull request and once a week. It covers the oldest and newest Python versions that we test with, because the lock file has different versions of some packages for each.

## Adding, removing or changing a package

1. Install [uv](https://docs.astral.sh/uv/), which creates the lock file.
2. Edit `requirements.txt`.
3. From the root of this project, update the lock file. This only changes the versions it needs to. `3.11.5` is the oldest version of Python that Thread supports, because the current versions of some packages need it:

```
uv pip compile requirements.txt --universal --python-version 3.11.5 --generate-hashes --no-annotate -o requirements-lock.txt
```

4. Install from it, run the tests and commit both files.

```
pip install --require-hashes -r requirements-lock.txt
```

## Updating versions

Add `--upgrade` to the command above to update everything, or `--upgrade-package <name>` to update one package. Do this when the vulnerability check fails, and regularly otherwise.

The audit tool is locked in the same way: `.github/audit-tool.in` and `.github/audit-tool-lock.txt` (with `--python-version 3.11`).

## PostgreSQL

`psycopg` is optional, so it is not in the lock file. See [the database page](database.md).
