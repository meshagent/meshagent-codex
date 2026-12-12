"""Apply the threaded WASI crate adapters to a disposable Codex source export."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

import prepare_registry_crates as registry

TARGET = "wasm32-wasip1-threads"
SOURCES = (
    (
        "crossterm",
        "https://github.com/openai-oss-forks/crossterm",
        "0.29.0",
        ("crossterm",),
        "vendor/crossterm",
        "",
        "",
    ),
    (
        "rust-sdk",
        "https://github.com/modelcontextprotocol/rust-sdk",
        "3.6.0",
        ("rmcp", "rmcp-macros"),
        "../vendor/rust-sdk",
        "/crates/rmcp",
        ', version = "=3.6.0", default-features = false',
    ),
)


def cached_repository(cargo_home, name, commit):
    for repository in sorted((cargo_home / "git/db").glob(f"{name}-*")):
        result = subprocess.run(
            ["git", "-C", str(repository), "cat-file", "-t", commit],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip() == "commit":
            return repository
    return None


def git_entries(lock_text, source):
    name, url, version, packages, _, _, _ = source
    entries = []
    for package in packages:
        matches = list(
            re.finditer(
                rf'(?m)^(name = "{package}"\nversion = "{re.escape(version)}"\n)'
                rf'source = "git\+{re.escape(url)}\?rev=([0-9a-f]{{40}})#\2"\n',
                lock_text,
            )
        )
        if len(matches) != 1:
            raise SystemExit(
                f"threaded WASI requires one locked {package} {version} commit"
            )
        entries.append(matches[0])
    commit = entries[0][2]
    if any(entry[2] != commit for entry in entries):
        raise SystemExit(f"the {name} Cargo.lock packages must share a commit")
    return entries, commit


def prepare_dependency(workspace, patches, source, cargo_home):
    name, url, _, packages, relative, subdir, options = source
    lock = workspace / "Cargo.lock"
    manifest = workspace / "Cargo.toml"
    lock_text = lock.read_text(encoding="utf-8")
    manifest_text = manifest.read_text(encoding="utf-8")
    entries, commit = git_entries(lock_text, source)
    dependency = f'{packages[0]} = {{ git = "{url}", rev = "{commit}"{options} }}'
    if manifest_text.count(dependency) != 1:
        raise SystemExit(f"the {name} Cargo.toml override must match Cargo.lock")
    repository = cached_repository(cargo_home, name, commit)
    if repository is None:
        raise SystemExit(
            f"Cargo's Git cache does not contain locked {name} commit {commit}"
        )

    archive = subprocess.check_output(["git", "-C", str(repository), "archive", commit])
    # Keep the SDK outside the Codex workspace so its crates inherit the SDK manifest.
    destination = workspace / relative
    destination.mkdir(parents=True)
    subprocess.run(
        ["tar", "-xf", "-", "-C", str(destination)], input=archive, check=True
    )
    subprocess.run(
        ["git", "apply", str(patches / f"{name}-wasi-threads.patch")],
        cwd=destination,
        check=True,
    )
    manifest.write_text(
        manifest_text.replace(
            dependency, f'{packages[0]} = {{ path = "{relative}{subdir}"{options} }}'
        ),
        encoding="utf-8",
    )
    for entry in sorted(entries, key=lambda entry: entry.start(), reverse=True):
        lock_text = lock_text[: entry.start()] + entry[1] + lock_text[entry.end() :]
    lock.write_text(lock_text, encoding="utf-8")


def prepare(workspace, patches, test_archive=False):
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    cache = cargo_home / "registry/cache"
    pins = registry.PINS | registry.TEST_PINS if test_archive else registry.PINS
    lock_text = (workspace / "Cargo.lock").read_text(encoding="utf-8")
    git_commits = [(source[0], git_entries(lock_text, source)[1]) for source in SOURCES]
    # Fetch from the untouched workspace, so Cargo can enforce the upstream lock.
    if not registry.cache_ready(cache, pins) or any(
        cached_repository(cargo_home, name, commit) is None
        for name, commit in git_commits
    ):
        subprocess.run(
            ["cargo", "fetch", "--locked", "--target", TARGET],
            cwd=workspace,
            stdout=sys.stderr,
            check=True,
        )
    registry.prepare(workspace, patches, cache, pins)
    for source in SOURCES:
        prepare_dependency(workspace, patches, source, cargo_home)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("patches", type=Path)
    parser.add_argument("--test-archive", action="store_true")
    arguments = parser.parse_args()
    prepare(
        arguments.workspace.resolve(),
        arguments.patches.resolve(),
        arguments.test_archive,
    )
