"""Apply lock-pinned Rust dependency patches in the temporary WASI export."""

import hashlib
import re
import subprocess

PINS = {
    "cap-fs-ext": "3.4.6",
    "cap-primitives": "3.4.6",
    "cap-std": "3.4.6",
    "file-id": "0.2.3",
    "fs-set-times": "0.20.3",
    "io-extras": "0.18.4",
    "libsqlite3-sys": "0.39.1",
    "opentelemetry-http": "0.31.0",
    "reqwest": "0.12.28",
    "hyper-util": "0.1.20",
    "mio": "1.2.4",
    "process-wrap": "10.0.0",
    "rama-dns": "0.3.0-alpha.4",
    "rama-net": "0.3.0-alpha.4",
    "rama-tcp": "0.3.0-alpha.4",
    "rama-udp": "0.3.0-alpha.4",
    "rustls-native-certs": "0.8.3",
    "tokio": "1.52.3",
    "tokio-graceful": "0.2.2",
    "tokio-util": "0.7.18",
    "tonic": "0.14.3",
    "which": "8.0.0",
}

TEST_PINS = {
    "assert_cmd": "2.1.2",
    "quinn@0.11.9": "0.11.9",
    "quinn-udp@0.5.16": "0.5.16",
    "quinn-udp@0.6.3": "0.6.3",
    "rtc-mdns@0.20.3": "0.20.3",
    "tempfile": "3.27.0",
    "webrtc@0.20.3": "0.20.3",
    "wiremock": "0.6.5",
}


def lock_entry(contents, name, version):
    entries = list(
        re.finditer(
            rf'(?m)^(name = "{name}"\nversion = "{re.escape(version)}"\n)'
            'source = "registry\\+https://github\\.com/rust-lang/crates\\.io-index"\n'
            'checksum = "([0-9a-f]{64})"\n',
            contents,
        )
    )
    if len(entries) != 1:
        raise SystemExit(
            f"threaded WASI requires registry {name} {version} in Cargo.lock"
        )
    return entries[0]


def archive_bytes(cache, name, version, digest):
    for archive in sorted(cache.glob(f"*/{name}-{version}.crate")):
        contents = archive.read_bytes()
        if hashlib.sha256(contents).hexdigest() == digest:
            return contents
    raise SystemExit(f"no cached {name} {version} archive matches Cargo.lock")


def registry_name(alias):
    return alias.partition("@")[0]


def cache_ready(cache, pins=PINS):
    return all(
        any(cache.glob(f"*/{registry_name(alias)}-{version}.crate"))
        for alias, version in pins.items()
    )


def prepare(workspace, patches, cache, pins=PINS):
    lock = workspace / "Cargo.lock"
    contents = lock.read_text(encoding="utf-8")
    entries = {
        alias: lock_entry(contents, registry_name(alias), version)
        for alias, version in pins.items()
    }

    for alias, version in pins.items():
        name = registry_name(alias)
        published = archive_bytes(cache, name, version, entries[alias][2])
        directory = alias.replace("@", "-")
        destination = workspace / "vendor" / directory
        destination.mkdir(parents=True)
        subprocess.run(
            ["tar", "-xzf", "-", "--strip-components", "1", "-C", str(destination)],
            input=published,
            check=True,
        )
        subprocess.run(
            ["git", "apply", str(patches / f"{directory}-wasi-threads.patch")],
            cwd=destination,
            check=True,
        )

    for entry in sorted(
        entries.values(), key=lambda entry: entry.start(), reverse=True
    ):
        contents = contents[: entry.start()] + entry[1] + contents[entry.end() :]
    lock.write_text(contents, encoding="utf-8")
