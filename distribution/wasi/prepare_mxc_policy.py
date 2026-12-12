"""Project the pinned MXC policy API into the WASI test export."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

MXC_URL = "https://github.com/microsoft/mxc"


def locked_commit(workspace):
    lock = tomllib.loads((workspace / "Cargo.lock").read_text(encoding="utf-8"))
    entries = [record for record in lock["package"] if record["name"] == "mxc-sdk"]
    if len(entries) != 1 or entries[0]["version"] != "1.1.0":
        raise ValueError("Expected the MXC SDK 1.1.0 policy API")
    source = entries[0]["source"]
    commit = source.rsplit("#", 1)[-1]
    if len(commit) != 40 or any(digit not in "0123456789abcdef" for digit in commit):
        raise ValueError("The MXC SDK needs a full Git commit in Cargo.lock")
    if source != f"git+{MXC_URL}?rev={commit}#{commit}":
        raise ValueError("The MXC SDK source must match its locked commit")
    return commit


def cached_repository(commit):
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    for repository in sorted((cargo_home / "git/db").glob("mxc-*")):
        result = subprocess.run(
            ["git", "-C", repository, "cat-file", "-t", commit],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode == 0 and result.stdout == b"commit\n":
            return repository
    return None


def pinned_file(repository, commit, path):
    return subprocess.check_output(
        ["git", "-C", repository, "show", f"{commit}:{path}"]
    )


def part(source, start, end):
    if source.count(start) != 1 or source.count(end) != 1:
        raise ValueError(f"The locked MXC SDK changed its policy API around {start!r}")
    return source[source.index(start) : source.index(end)]


def project_policy(workspace, repository, commit):
    # Include the original policy types and comparison algorithm. The only
    # platform adapter here obtains file identity from hosted WASI metadata.
    def from_pin(relative):
        return pinned_file(repository, commit, f"src/mxc-sdk/src/{relative}").decode()

    crate = workspace.parent / "mxc-policy-wasi"
    src = crate / "src"
    src.mkdir(parents=True)
    license_header = from_pin("policy/network.rs").split("//!", 1)[0]
    (crate / "LICENSE").write_bytes(pinned_file(repository, commit, "LICENSE.md"))
    (crate / "Cargo.toml").write_text("""[package]
name = "mxc-policy-wasi"
version = "1.1.0"
edition = "2024"
license = "MIT"

[dependencies]
serde = { version = "1", features = ["derive"] }
""")
    for leaf in (
        "configs.rs",
        "configs/lxc.rs",
        "configs/process_container.rs",
        "configs/seatbelt.rs",
        "configs/wslc.rs",
    ):
        destination = src / leaf
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(from_pin(leaf))
    (src / "network.rs").write_text(from_pin("policy/network.rs"))
    (src / "policy.rs").write_text(
        license_header
        + """use crate::configs::{ProcessContainerConfig, WslcConfig};
use crate::network::NetworkPolicy;

"""
        + part(
            from_pin("policy.rs"),
            "/// Clipboard access level, mirroring",
            "/// Internal normalized request consumed",
        )
    )
    common = src / "mxc_common"
    common.mkdir()
    (common / "cmdline.rs").write_text(from_pin("core/mxc_common/cmdline.rs"))
    (common / "models.rs").write_text(
        license_header
        + "use serde::{Deserialize, Serialize};\n\n"
        + part(
            from_pin("core/mxc_common/models.rs"),
            "/// Selects which containment backend",
            "impl ContainmentBackend {",
        )
    )
    identity = from_pin("core/mxc_common/filesystem_object.rs")
    (common / "filesystem_object.rs").write_text(
        license_header
        + """use std::io::ErrorKind;
use std::os::wasi::fs::MetadataExt;
use std::path::Path;

"""
        + part(
            identity,
            "#[cfg(unix)]\n#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]",
            "#[cfg(windows)]\n#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]",
        ).removeprefix("#[cfg(unix)]\n")
        + part(
            identity,
            "/// Outcome of resolving a policy path",
            "/// Why a filesystem policy was refused.",
        )
        + part(
            identity,
            "/// Result of comparing two paths",
            "/// Resolve a path to its filesystem-object identity",
        )
        + """fn resolve_object(path: &Path) -> PathResolution {
    match std::fs::metadata(path) {
        Ok(metadata) => PathResolution::Object(ObjectId {
            dev: metadata.dev(),
            ino: metadata.ino(),
        }),
        Err(error) => match error.kind() {
            ErrorKind::NotFound | ErrorKind::NotADirectory => PathResolution::Absent,
            ErrorKind::PermissionDenied => PathResolution::Inaccessible,
            _ => PathResolution::Unknown,
        },
    }
}

"""
        + part(
            identity,
            "/// Compare two paths by filesystem-object identity.",
            "pub fn normalize_object_conflicts(",
        )
    )
    (src / "lib.rs").write_text(
        license_header
        + """#![feature(wasi_ext)]

mod configs;
mod network;
mod policy;

pub mod mxc_common {
    pub mod cmdline;
    pub mod filesystem_object;
    mod models;
}

pub mod v1 {
    pub use crate::network::*;
    pub use crate::policy::{ClipboardPolicy, ContainerRequest, Containment, FilesystemPolicy, UiPolicy};

    pub mod configs {
        pub use crate::configs::*;
    }
}
"""
    )


def prepare(workspace):
    commit = locked_commit(workspace)
    repository = cached_repository(commit)
    if repository is not None:
        project_policy(workspace, repository, commit)
        return
    with tempfile.TemporaryDirectory(
        prefix="mxc-policy-fetch-", dir=workspace.parent
    ) as directory:
        repository = Path(directory)
        subprocess.run(["git", "init", "--bare", "--quiet", repository], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                repository,
                "fetch",
                "--quiet",
                "--no-tags",
                "--depth=1",
                MXC_URL,
                commit,
            ],
            check=True,
        )
        project_policy(workspace, repository, commit)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
