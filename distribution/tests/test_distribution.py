import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

OVERLAY = Path(__file__).resolve().parents[1]


class DistributionBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.overlay = OVERLAY
        self.source = self.root / "source checkout"
        self.source.mkdir()
        subprocess.run(["git", "init", "--quiet", str(self.source)], check=True)
        (self.source / "codex-rs").mkdir()
        lock = (OVERLAY / "upstream.lock").read_text()
        commit = re.search(r'^commit = "(.+)"$', lock, re.MULTILINE)[1]
        patchset = re.search(r"^patchset = (\d+)$", lock, re.MULTILINE)[1]
        digest_input = "series\n"
        for patch in (OVERLAY / "patches/series").read_text().splitlines():
            if not patch or patch.startswith("#"):
                continue
            digest = subprocess.check_output(
                ["git", "hash-object", str(OVERLAY / "patches" / patch)], text=True
            ).strip()
            digest_input += f"{patch} {digest}\n"
        digest = subprocess.check_output(
            ["git", "hash-object", "--stdin"], input=digest_input, text=True
        ).strip()
        (self.source / ".git/meshagent-codex-distribution-state").write_text(
            f"upstream={commit}\npatchset={patchset}\npatch_digest={digest}\n"
        )
        commands = self.root / "bin"
        commands.mkdir()
        cargo = commands / "cargo"
        cargo.write_text(
            """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "$CARGO_LOG"
if [[ "${1:-}" == fetch && -n "${COLD_ARCHIVE:-}" ]]; then
  cmp Cargo.lock "$FIXTURE_LOCK"
  cmp Cargo.toml "$FIXTURE_MANIFEST"
  cp "$COLD_ARCHIVE" "$CARGO_HOME/registry/cache/fixture/$(basename -- "$COLD_ARCHIVE")"
  printf 'fetch from pristine lock\\n' > "$CARGO_LOG.fetch"
  exit 0
fi
if [[ "${1:-}" == --config ]]; then
  cp Cargo.lock "$CARGO_LOG.lock"
  cp Cargo.toml "$CARGO_LOG.toml"
  test -f vendor/parking_lot_core/src/thread_parker/wasi_threads.rs
  grep -q 'target_env = "p1"' vendor/tokio/src/runtime/park.rs
  grep -qx 'Flocker HTTP connector' vendor/hyper-util/src/client/legacy/connect/http.rs
  grep -qx 'Flocker Tonic listener' vendor/tonic/src/transport/server/incoming.rs
  grep -qx 'Flocker wake pipe' vendor/mio/src/sys/wasip1/mod.rs
  grep -qx 'Flocker SQLite VFS' vendor/libsqlite3-sys/sqlite3/sqlite3.c
  grep -qx 'WASI certificate catalogue' vendor/rustls-native-certs/src/lib.rs
  grep -qx 'WASI terminal adapter' vendor/crossterm/README.md
fi
printf '%s\\n' "${CC_wasm32_wasip2:-}" "${CXX_wasm32_wasip2:-}" \
  "${AR_wasm32_wasip2:-}" > "$CARGO_ENV_LOG"
printf '%s\\n' "${CC_wasm32_wasip1_threads:-}" "${CXX_wasm32_wasip1_threads:-}" \
  "${AR_wasm32_wasip1_threads:-}" > "$CARGO_ENV_LOG.threads"
if [[ "${FAIL_BUILD:-0}" == 1 ]]; then exit 42; fi
target_root="${CARGO_TARGET_DIR:-$PWD/target}"
args=("$@")
while [[ $# -gt 0 ]]; do
  if [[ "$1" == --target ]]; then
    shift
    target_root="$target_root/$1"
  fi
  shift
done
set -- "${args[@]}"
mkdir -p "$target_root/release"
suffix="${BINARY_NAME#codex}"
while [[ $# -gt 0 ]]; do
  if [[ "$1" == --bin ]]; then
    shift
    if [[ "$1" != codex-code-mode-host || "${OMIT_HOST:-0}" != 1 ]]; then
      printf '#!/usr/bin/env bash\\n# fixture %s\\nexit 0\\n' "$1" > "$target_root/release/$1$suffix"
    fi
  fi
  shift
done
"""
        )
        cargo.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
            "MESHAGENT_CODEX_WORKTREE": str(self.source),
            "CARGO_TARGET_DIR": str(self.root / "cargo target"),
            "CARGO_BUILD_TARGET": "",
            "CARGO_LOG": str(self.root / "cargo.log"),
            "CARGO_ENV_LOG": str(self.root / "cargo-env.log"),
            "WASI_SDK_PATH": str(self.root / "WASI SDK"),
            "CC_wasm32_wasip2": "",
            "CXX_wasm32_wasip2": "",
            "AR_wasm32_wasip2": "",
            "CC_wasm32_wasip1_threads": "",
            "CXX_wasm32_wasip1_threads": "",
            "AR_wasm32_wasip1_threads": "",
            "BINARY_NAME": "codex",
        }

    def run_helper(self, *args):
        return subprocess.run(
            ["bash", str(self.overlay / "codex-distribution"), *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_invalid_patch_prevents_build_and_materialization_marker(self):
        fixture = self.root / "upstream"
        fixture.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=fixture, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Distribution Test",
                "-c",
                "user.email=distribution-test@example.invalid",
                "commit",
                "--allow-empty",
                "--quiet",
                "-m",
                "Upstream fixture",
            ],
            cwd=fixture,
            check=True,
        )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=fixture, text=True
        ).strip()
        subprocess.run(["git", "tag", "fixture"], cwd=fixture, check=True)
        self.overlay = self.root / "overlay"
        (self.overlay / "patches").mkdir(parents=True)
        shutil.copy2(OVERLAY / "codex-distribution", self.overlay)
        (self.overlay / "upstream.lock").write_text(
            f'repository = "{fixture}"\ntag = "fixture"\ncommit = "{commit}"\n'
            'distribution_version = "0.0.0"\npatchset = 1\n'
        )
        (self.overlay / "patches/series").write_text("invalid.patch\n")
        (self.overlay / "patches/invalid.patch").write_text("unrecognized patch\n")
        destination = self.root / "broken checkout"
        self.env["MESHAGENT_CODEX_WORKTREE"] = str(destination)

        result = self.run_helper("build", "--cli-only")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "failed to apply distribution patch: invalid.patch", result.stderr
        )
        self.assertFalse(
            (destination / ".git/meshagent-codex-distribution-state").exists()
        )
        self.assertFalse((self.root / "cargo.log").exists())

    def test_default_build_stages_cli_and_host_from_external_target_directory(self):
        result = self.run_helper("build")
        self.assertEqual(result.returncode, 0, result.stderr)
        staged = Path(result.stdout.strip())
        self.assertEqual(staged, self.source / "dist/codex")
        self.assertEqual(
            staged.read_bytes(),
            (Path(self.env["CARGO_TARGET_DIR"]) / "release/codex").read_bytes(),
        )
        self.assertTrue(os.access(staged, os.X_OK))
        self.assertEqual(
            (self.root / "cargo-env.log").read_text().splitlines(), ["", "", ""]
        )
        host = self.source / "dist/codex-code-mode-host"
        self.assertEqual(
            host.read_bytes(),
            (
                Path(self.env["CARGO_TARGET_DIR"]) / "release/codex-code-mode-host"
            ).read_bytes(),
        )
        self.assertTrue(os.access(host, os.X_OK))
        self.assertEqual(
            (self.root / "cargo.log").read_text().splitlines(),
            [
                "build",
                "--locked",
                "--release",
                "-p",
                "codex-cli",
                "--bin",
                "codex",
                "-p",
                "codex-code-mode-host",
                "--bin",
                "codex-code-mode-host",
            ],
        )

    def test_cli_only_build_skips_host(self):
        result = self.run_helper("build", "--cli-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), self.source / "dist/codex")
        self.assertTrue((self.source / "dist/codex").is_file())
        self.assertFalse((self.source / "dist/codex-code-mode-host").exists())
        self.assertEqual(
            (self.root / "cargo.log").read_text().splitlines(),
            ["build", "--locked", "--release", "-p", "codex-cli", "--bin", "codex"],
        )

    def test_wasi_build_stages_component_from_target_directory(self):
        self.env.update(
            BINARY_NAME="codex.wasm", OMIT_HOST="1", CC_wasm32_wasip2="custom-clang"
        )
        result = self.run_helper("build", "--cli-only", "--target", "wasm32-wasip2")
        self.assertEqual(result.returncode, 0, result.stderr)
        staged = self.source / "dist/codex.wasm"
        self.assertEqual(Path(result.stdout.strip()), staged)
        component = (
            Path(self.env["CARGO_TARGET_DIR"]) / "wasm32-wasip2/release/codex.wasm"
        )
        self.assertEqual(staged.read_bytes(), component.read_bytes())
        sdk = Path(self.env["WASI_SDK_PATH"])
        self.assertEqual(
            (self.root / "cargo-env.log").read_text().splitlines(),
            ["custom-clang", str(sdk / "bin/clang++"), str(sdk / "bin/llvm-ar")],
        )
        self.assertTrue(os.access(staged, os.X_OK))
        self.assertEqual(
            (self.root / "cargo.log").read_text().splitlines(),
            [
                "build",
                "--locked",
                "--release",
                "-p",
                "codex-cli",
                "--bin",
                "codex",
                "--target",
                "wasm32-wasip2",
            ],
        )

    def test_threaded_wasi_build_uses_its_own_toolchain_and_artifact(self):
        self.env.update(
            BINARY_NAME="codex.wasm",
            OMIT_HOST="1",
            CXX_wasm32_wasip1_threads="custom-clang++",
        )
        target = "wasm32-wasip1-threads"
        lock_patch = (OVERLAY / "wasi/Cargo.lock.patch").read_text()
        hunks = [hunk.splitlines()[1:] for hunk in lock_patch.split("\n@@ ")[1:]]
        parking_lot_hunk = next(
            hunk for hunk in hunks if ' name = "parking_lot_core"' in hunk
        )
        fixture_lock = self.source / "codex-rs/Cargo.lock"
        cargo_home = self.root / "cargo home"
        self.env["CARGO_HOME"] = str(cargo_home)
        self.overlay = self.root / "overlay"
        shutil.copytree(OVERLAY, self.overlay)
        crossterm = cargo_home / "git/db/crossterm-fixture"
        crossterm.mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet"], cwd=crossterm, check=True)
        (crossterm / "README.md").write_text("Pinned terminal source\n")
        subprocess.run(["git", "add", "README.md"], cwd=crossterm, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Codex Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "Pinned terminal source",
            ],
            cwd=crossterm,
            check=True,
        )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=crossterm, text=True
        ).strip()
        (crossterm / "README.md").write_text("WASI terminal adapter\n")
        (self.overlay / "wasi/crossterm-wasi-threads.patch").write_bytes(
            subprocess.check_output(["git", "diff"], cwd=crossterm)
        )
        repository = "https://github.com/openai-oss-forks/crossterm"
        fixture_manifest = self.source / "codex-rs/Cargo.toml"
        native_manifest = f'[patch.crates-io]\ncrossterm = {{ git = "{repository}", rev = "{commit}" }}\n'
        sdk_repository = "https://github.com/modelcontextprotocol/rust-sdk"
        shutil.copytree(crossterm, cargo_home / "git/db/rust-sdk-fixture")
        shutil.copyfile(
            self.overlay / "wasi/crossterm-wasi-threads.patch",
            self.overlay / "wasi/rust-sdk-wasi-threads.patch",
        )
        sdk_options = ', version = "=3.6.0", default-features = false'
        native_manifest = (
            f'[workspace.dependencies]\nrmcp = {{ git = "{sdk_repository}", rev = "{commit}"{sdk_options} }}\n'
            + native_manifest
        )
        fixture_manifest.write_text(native_manifest)
        # Apply a fixture patch to exercise the guest-process overlay step
        # against this synthetic source checkout.
        (self.overlay / "wasi/guest-process-wasi.patch").write_text(
            "--- a/codex-rs/Cargo.toml\n+++ b/codex-rs/Cargo.toml\n"
            "@@ -1 +1,2 @@\n+# Guest process adapter applied\n [workspace.dependencies]\n"
        )
        registry = cargo_home / "registry/cache/fixture"
        registry.mkdir(parents=True)
        pinned_crates = [
            ("cap-fs-ext", "3.4.6", "src/lib.rs", "Flocker WASI"),
            ("cap-primitives", "3.4.6", "src/lib.rs", "Flocker WASI"),
            ("cap-std", "3.4.6", "src/lib.rs", "Flocker WASI"),
            ("file-id", "0.2.3", "src/lib.rs", "Flocker WASI"),
            ("fs-set-times", "0.20.3", "src/lib.rs", "Flocker WASI"),
            ("io-extras", "0.18.4", "src/lib.rs", "Flocker WASI"),
            (
                "libsqlite3-sys",
                "0.39.1",
                "sqlite3/sqlite3.c",
                "Flocker SQLite VFS",
            ),
            ("opentelemetry-http", "0.31.0", "src/lib.rs", "Flocker WASI"),
            ("reqwest", "0.12.28", "src/lib.rs", "Flocker WASI"),
            ("tokio", "1.52.3", "src/runtime/park.rs", 'target_env = "p1"'),
            ("mio", "1.2.4", "src/sys/wasip1/mod.rs", "Flocker wake pipe"),
            (
                "hyper-util",
                "0.1.20",
                "src/client/legacy/connect/http.rs",
                "Flocker HTTP connector",
            ),
            (
                "rustls-native-certs",
                "0.8.3",
                "src/lib.rs",
                "WASI certificate catalogue",
            ),
            (
                "tonic",
                "0.14.3",
                "src/transport/server/incoming.rs",
                "Flocker Tonic listener",
            ),
            ("process-wrap", "10.0.0", "src/tokio/core.rs", "Flocker child status"),
            ("rama-dns", "0.3.0-alpha.4", "src/global.rs", "Flocker WASI"),
            ("rama-net", "0.3.0-alpha.4", "src/socket/mod.rs", "Flocker WASI"),
            ("rama-tcp", "0.3.0-alpha.4", "src/client/connect.rs", "Flocker WASI"),
            ("rama-udp", "0.3.0-alpha.4", "src/socket.rs", "Flocker WASI"),
            ("tokio-graceful", "0.2.2", "src/shutdown.rs", "Flocker WASI"),
            ("tokio-util", "0.7.18", "src/lib.rs", "Flocker WASI"),
            ("which", "8.0.0", "src/sys.rs", "Flocker WASI"),
        ]
        registry_lock = ""
        for name, version, path, new_line in pinned_crates:
            crate = registry / f"{name}-{version}.crate"
            original = b"Published dependency source\n"
            with tarfile.open(crate, "w:gz") as archive:
                member = tarfile.TarInfo(f"{name}-{version}/{path}")
                member.size = len(original)
                archive.addfile(member, io.BytesIO(original))
            digest = hashlib.sha256(crate.read_bytes()).hexdigest()
            registry_lock += (
                f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
                'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                f'checksum = "{digest}"\n'
            )
            if name == "cap-fs-ext":
                registry_lock += (
                    'dependencies = [\n "cap-primitives",\n "cap-std",\n "io-lifetimes",\n'
                    ' "windows-sys 0.59.0",\n]\n'
                )
            if name == "cap-primitives":
                registry_lock += (
                    'dependencies = [\n "maybe-owned",\n "rustix 1.1.4",\n'
                    ' "rustix-linux-procfs",\n "windows-sys 0.59.0",\n "winx",\n]\n'
                )
            if name == "fs-set-times":
                registry_lock += (
                    'dependencies = [\n "io-lifetimes",\n "rustix 1.1.4",\n'
                    ' "windows-sys 0.59.0",\n]\n'
                )
            if name == "io-extras":
                registry_lock += (
                    'dependencies = [\n "io-lifetimes",\n "windows-sys 0.59.0",\n]\n'
                )
            if name == "rustls-native-certs":
                registry_lock += (
                    'dependencies = [\n "openssl-probe 0.2.1",\n "rustls-pki-types",\n'
                    ' "schannel",\n "security-framework 3.5.1",\n]\n'
                )
            (self.overlay / f"wasi/{name}-wasi-threads.patch").write_text(
                f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n"
                f"-{original.decode()}+{new_line}\n"
            )
        fixture_lock.write_text(
            "".join(
                line[1:] + "\n"
                for line in parking_lot_hunk
                if line.startswith((" ", "-"))
            )
            + registry_lock
            + '\n[[package]]\nname = "codex-login"\nversion = "0.0.0"\n'
            + 'dependencies = [\n "anyhow",\n "base64 0.22.1",\n "chrono",\n'
            + ' "codex-agent-identity",\n "codex-config",\n]\n'
            + '\n[[package]]\nname = "crossterm"\nversion = "0.29.0"\n'
            + f'source = "git+{repository}?rev={commit}#{commit}"\n'
            + "".join(
                f'\n[[package]]\nname = "{name}"\nversion = "3.6.0"\n'
                f'source = "git+{sdk_repository}?rev={commit}#{commit}"\n'
                for name in ("rmcp", "rmcp-macros")
            )
        )
        native_lock = fixture_lock.read_bytes()
        subprocess.run(["git", "add", "codex-rs"], cwd=self.source, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Codex Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "Record the locked dependency",
            ],
            cwd=self.source,
            check=True,
        )
        result = self.run_helper("build", "--cli-only", "--target", target)
        self.assertEqual(result.returncode, 0, result.stderr)
        staged = self.source / "dist/codex.wasm"
        artifact = Path(self.env["CARGO_TARGET_DIR"]) / target / "release/codex.wasm"
        self.assertEqual(Path(result.stdout.strip()), staged)
        self.assertEqual(staged.read_bytes(), artifact.read_bytes())
        self.assertTrue(os.access(staged, os.X_OK))
        self.assertEqual(
            (self.root / "cargo.log").read_text().splitlines(),
            [
                "--config",
                'patch.crates-io.parking_lot_core.path="vendor/parking_lot_core"',
                "--config",
                'patch.crates-io.cap-fs-ext.path="vendor/cap-fs-ext"',
                "--config",
                'patch.crates-io.cap-primitives.path="vendor/cap-primitives"',
                "--config",
                'patch.crates-io.cap-std.path="vendor/cap-std"',
                "--config",
                'patch.crates-io.file-id.path="vendor/file-id"',
                "--config",
                'patch.crates-io.fs-set-times.path="vendor/fs-set-times"',
                "--config",
                'patch.crates-io.io-extras.path="vendor/io-extras"',
                "--config",
                'patch.crates-io.libsqlite3-sys.path="vendor/libsqlite3-sys"',
                "--config",
                'patch.crates-io.opentelemetry-http.path="vendor/opentelemetry-http"',
                "--config",
                'patch.crates-io.reqwest.path="vendor/reqwest"',
                "--config",
                'patch.crates-io.hyper-util.path="vendor/hyper-util"',
                "--config",
                'patch.crates-io.mio.path="vendor/mio"',
                "--config",
                'patch.crates-io.process-wrap.path="vendor/process-wrap"',
                "--config",
                'patch.crates-io.rama-dns.path="vendor/rama-dns"',
                "--config",
                'patch.crates-io.rama-net.path="vendor/rama-net"',
                "--config",
                'patch.crates-io.rama-tcp.path="vendor/rama-tcp"',
                "--config",
                'patch.crates-io.rama-udp.path="vendor/rama-udp"',
                "--config",
                'patch.crates-io.rustls-native-certs.path="vendor/rustls-native-certs"',
                "--config",
                'patch.crates-io.tokio.path="vendor/tokio"',
                "--config",
                'patch.crates-io.tokio-graceful.path="vendor/tokio-graceful"',
                "--config",
                'patch.crates-io.tokio-util.path="vendor/tokio-util"',
                "--config",
                'patch.crates-io.tonic.path="vendor/tonic"',
                "--config",
                'patch.crates-io.which.path="vendor/which"',
                "build",
                "--locked",
                "--release",
                "-p",
                "codex-cli",
                "--bin",
                "codex",
                "--target",
                target,
            ],
        )
        sdk = Path(self.env["WASI_SDK_PATH"])
        self.assertEqual(
            (self.root / "cargo-env.log.threads").read_text().splitlines(),
            [str(sdk / "bin/clang"), "custom-clang++", str(sdk / "bin/llvm-ar")],
        )
        self.assertEqual(
            (self.root / "cargo-env.log").read_text().splitlines(), ["", "", ""]
        )
        self.assertEqual(fixture_lock.read_bytes(), native_lock)
        self.assertEqual(fixture_manifest.read_text(), native_manifest)
        wasi_lock = (self.root / "cargo.log.lock").read_text()
        self.assertIn('name = "parking_lot_core"', wasi_lock)
        self.assertNotIn("2621685985a2ebf1c", wasi_lock)
        for name, version, _, _ in pinned_crates:
            self.assertIn(f'name = "{name}"\nversion = "{version}"', wasi_lock)
            crate = registry / f"{name}-{version}.crate"
            self.assertNotIn(hashlib.sha256(crate.read_bytes()).hexdigest(), wasi_lock)
        self.assertIn('name = "crossterm"\nversion = "0.29.0"', wasi_lock)
        self.assertNotIn(commit, wasi_lock)
        self.assertIn(' "security-framework 3.5.1",\n "webpki-root-certs",', wasi_lock)
        self.assertEqual(
            (self.root / "cargo.log.toml").read_text(),
            "# Guest process adapter applied\n"
            f'[workspace.dependencies]\nrmcp = {{ path = "../vendor/rust-sdk/crates/rmcp"{sdk_options} }}\n'
            '[patch.crates-io]\ncrossterm = { path = "vendor/crossterm" }\n',
        )

        self.env.pop("OMIT_HOST")
        component = b"\x00asm\x0d\x00\x01\x00fixture"
        fixture_component = self.root / "cell.wasm"
        fixture_component.write_bytes(component)
        self.env["FIXTURE_CELL"] = str(fixture_component)
        (self.overlay / "wasi/code-mode/build.sh").write_text(
            '#!/usr/bin/env bash\ncp "$FIXTURE_CELL" "$1"\n'
        )
        full = self.run_helper("build", "--target", target)
        self.assertEqual(full.returncode, 0, full.stderr)
        host = self.source / "dist/codex-code-mode-host"
        self.assertEqual(
            host.read_bytes(),
            artifact.with_name("codex-code-mode-host.wasm").read_bytes(),
        )
        cell = self.source / "dist/codex-code-mode-cell.wasm"
        self.assertEqual(cell.read_bytes(), component)
        self.assertTrue(os.access(host, os.X_OK))
        self.assertTrue(os.access(cell, os.X_OK))

        archive = registry / "tokio-1.52.3.crate"
        uncached = self.root / archive.name
        archive.rename(uncached)
        self.env.update(
            COLD_ARCHIVE=str(uncached),
            FIXTURE_LOCK=str(fixture_lock),
            FIXTURE_MANIFEST=str(fixture_manifest),
        )
        rebuilt = self.run_helper("build", "--cli-only", "--target", target)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr)
        self.assertEqual(
            (self.root / "cargo.log.fetch").read_text(), "fetch from pristine lock\n"
        )
        self.assertEqual(archive.read_bytes(), uncached.read_bytes())

        for name, version, _, _ in pinned_crates:
            with self.subTest(crate=name):
                crate = registry / f"{name}-{version}.crate"
                original = crate.read_bytes()
                crate.write_bytes(b"invalid publisher archive")
                rejected = self.run_helper("build", "--cli-only", "--target", target)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn(
                    f"no cached {name} {version} archive matches Cargo.lock",
                    rejected.stderr,
                )
                self.assertEqual(fixture_lock.read_bytes(), native_lock)
                crate.write_bytes(original)

    def test_wasip2_build_requires_cli_only_before_running_cargo(self):
        self.env["CARGO_BUILD_TARGET"] = "wasm32-wasip2"
        result = self.run_helper("build")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("wasm32-wasip2 requires --cli-only", result.stderr)
        self.assertFalse((self.root / "cargo.log").exists())

    def test_cross_build_stages_target_binaries_instead_of_stale_native_binaries(self):
        for target, native_target, suffix in (
            ("x86_64-apple-darwin", "aarch64-apple-darwin", ""),
            ("x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc", ".exe"),
        ):
            for cargo_target_dir, environment_target, args in (
                (str(self.root / "cargo target"), "", ["--target", target]),
                ("relative target", target, []),
                ("relative target", native_target, ["--target", target]),
            ):
                with self.subTest(
                    target=target,
                    target_dir=cargo_target_dir,
                    environment=environment_target,
                ):
                    self.env.update(
                        BINARY_NAME=f"codex{suffix}",
                        CARGO_TARGET_DIR=cargo_target_dir,
                        CARGO_BUILD_TARGET=environment_target,
                    )
                    target_root = self.source / "codex-rs" / cargo_target_dir
                    native = target_root / "release"
                    native.mkdir(parents=True, exist_ok=True)
                    names = [
                        f"{name}{suffix}" for name in ("codex", "codex-code-mode-host")
                    ]
                    for name in names:
                        (native / name).write_bytes(b"stale native executable")
                    result = self.run_helper("build", *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        Path(result.stdout.strip()), self.source / f"dist/codex{suffix}"
                    )
                    for name in names:
                        staged = self.source / "dist" / name
                        self.assertEqual(
                            staged.read_bytes(),
                            (target_root / target / "release" / name).read_bytes(),
                        )
                        self.assertNotEqual(
                            staged.read_bytes(), (native / name).read_bytes()
                        )
                        self.assertTrue(os.access(staged, os.X_OK))
                    self.assertEqual(
                        (self.root / "cargo.log").read_text().splitlines()[-2:],
                        ["--target", target],
                    )

    def test_missing_cross_target_does_not_start_cargo(self):
        result = self.run_helper("build", "--target")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--target requires a Rust target triple", result.stderr)
        self.assertFalse((self.root / "cargo.log").exists())

    def test_windows_autocrlf_checkout_preserves_build_inputs(self):
        repository = self.root / "overlay repository"
        shutil.copytree(
            OVERLAY, repository, ignore=shutil.ignore_patterns("__pycache__")
        )
        subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
        subprocess.run(
            ["git", "-C", str(repository), "-c", "core.autocrlf=false", "add", "."],
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "user.name=Distribution Test",
                "-c",
                "user.email=distribution-test@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "Fixture overlay",
            ],
            check=True,
        )
        checkout = self.root / "windows checkout"
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--no-local",
                "-c",
                "core.autocrlf=true",
                str(repository),
                str(checkout),
            ],
            check=True,
        )
        inputs = [
            checkout / "codex-distribution",
            checkout / "upstream.lock",
            checkout / "patches/series",
            *sorted((checkout / "patches").glob("*.patch")),
        ]
        for path in inputs:
            self.assertNotIn(b"\r\n", path.read_bytes(), str(path))
        result = subprocess.run(
            ["bash", str(checkout / "codex-distribution"), "build"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), self.source / "dist/codex")
        self.assertTrue((self.source / "dist/codex-code-mode-host").is_file())

    def test_windows_cli_and_host_install_from_relative_target_directory(self):
        self.env.update(BINARY_NAME="codex.exe", CARGO_TARGET_DIR="relative target")
        managed_home = self.root / "managed home"
        result = self.run_helper("install-managed", str(managed_home))
        self.assertEqual(result.returncode, 0, result.stderr)
        installed, host = map(Path, result.stdout.splitlines())
        self.assertEqual(
            installed, managed_home / "packages/standalone/current/codex.exe"
        )
        self.assertEqual(
            installed.read_bytes(),
            (self.source / "codex-rs/relative target/release/codex.exe").read_bytes(),
        )
        self.assertEqual(
            host,
            managed_home / "packages/standalone/current/codex-code-mode-host.exe",
        )
        self.assertEqual(
            host.read_bytes(),
            (
                self.source
                / "codex-rs/relative target/release/codex-code-mode-host.exe"
            ).read_bytes(),
        )
        self.assertTrue(os.access(host, os.X_OK))

    def test_failed_build_does_not_report_successful_install(self):
        self.env["FAIL_BUILD"] = "1"
        result = self.run_helper("install-managed", str(self.root / "managed"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed to build Codex distribution executables", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse((self.root / "managed").exists())

    def test_missing_host_prevents_managed_install(self):
        self.env["OMIT_HOST"] = "1"
        result = self.run_helper("install-managed", str(self.root / "managed"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed to stage Codex Code Mode host", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse((self.root / "managed").exists())

    def test_invalid_build_option_does_not_start_cargo(self):
        result = self.run_helper("build", "--cli-onyl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("usage: build [--cli-only]", result.stderr)
        self.assertFalse((self.root / "cargo.log").exists())

    def test_tests_cannot_change_shared_login_and_cleanup_after_failure(self):
        real_home = self.root / "developer home"
        settings = real_home / ".meshagent/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("saved login")
        commands = self.root / "bin"
        just = commands / "just"
        just.write_text(
            """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$HOME" "$USERPROFILE" "$MESHAGENT_CODEX_HOME" "$CARGO_HOME" "$RUSTUP_HOME" \\
  "${OPENAI_API_KEY:+present}${CODEX_API_KEY:+present}${MESHAGENT_API_URL:+present}" > "$TEST_ENV_LOG"
mkdir -p "$HOME/.meshagent"
printf 'logged out' > "$HOME/.meshagent/settings.json"
exit "${FAKE_TEST_EXIT:-0}"
"""
        )
        just.chmod(0o755)
        nextest = commands / "cargo-nextest"
        nextest.write_text("#!/usr/bin/env bash\nexit 0\n")
        nextest.chmod(0o755)
        self.env.update(
            HOME=str(real_home),
            USERPROFILE=str(real_home),
            TMPDIR=str(self.root),
            CARGO_HOME=str(self.root / "cargo cache"),
            RUSTUP_HOME=str(self.root / "rustup cache"),
            OPENAI_API_KEY="fixture-key",
            CODEX_API_KEY="fixture-key",
            MESHAGENT_API_URL="https://api.example.invalid",
            TEST_ENV_LOG=str(self.root / "test-env.log"),
        )
        for exit_code in (0, 42):
            with self.subTest(exit_code=exit_code):
                self.env["FAKE_TEST_EXIT"] = str(exit_code)
                result = self.run_helper("test", "-p", "codex-login")
                self.assertEqual(result.returncode, exit_code, result.stderr)
                self.assertEqual(settings.read_text(), "saved login")
                home, profile, codex_home, cargo_home, rustup_home, credentials = (
                    (self.root / "test-env.log").read_text().splitlines()
                )
                self.assertEqual(home, profile)
                self.assertNotEqual(Path(home), real_home)
                self.assertEqual(Path(cargo_home), Path(self.env["CARGO_HOME"]))
                self.assertEqual(Path(rustup_home), Path(self.env["RUSTUP_HOME"]))
                self.assertEqual(credentials, "")
                self.assertFalse(Path(home).exists())
                self.assertFalse(Path(codex_home).exists())


class PackageManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.version = "0.52.2-meshagent.0.153.4"
        self.cli_version = "0.153.4-meshagent.1"
        self.base_url = (
            "https://storage.googleapis.com/meshagent-enterprise-codex-builds/0.52.2"
        )

    def generate(self, format_name, output, *extra_args):
        return subprocess.run(
            [
                sys.executable,
                str(OVERLAY / "package-manifests.py"),
                format_name,
                "--version",
                self.version,
                "--base-url",
                self.base_url,
                "--artifacts",
                str(self.root),
                "--output",
                str(output),
                *extra_args,
                *(
                    ["--cli-version", self.cli_version]
                    if format_name == "homebrew"
                    else []
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_homebrew_maps_each_platform_to_its_artifact_checksum(self):
        expected = {}
        for platform in (
            "macos-arm64",
            "macos-x86_64",
            "linux-arm64",
            "linux-x86_64",
        ):
            filename = f"enterprise-codex-{self.version}-{platform}.tar.gz"
            payload = os.urandom(1024)
            (self.root / filename).write_bytes(payload)
            expected[f"{self.base_url}/{filename}"] = hashlib.sha256(
                payload
            ).hexdigest()
        for name, class_name, extra_args in (
            ("enterprise-codex", "EnterpriseCodex", []),
            (
                "enterprise-codex@0.52.2",
                "EnterpriseCodexAT0522",
                ["--homebrew-version", "0.52.2"],
            ),
        ):
            with self.subTest(formula=name):
                output = self.root / f"Formula/{name}.rb"
                result = self.generate("homebrew", output, *extra_args)
                self.assertEqual(result.returncode, 0, result.stderr)
                formula = output.read_text()
                pairs = re.findall(r'url "([^"]+)"\s+sha256 "([^"]+)"', formula)
                self.assertEqual(dict(pairs), expected)
                self.assertTrue(formula.startswith(f"class {class_name} < Formula\n"))
                self.assertEqual(
                    "keg_only :versioned_formula" in formula, bool(extra_args)
                )
                self.assertIn(f'version "{self.version}"', formula)
                self.assertIn(
                    f'assert_match "codex-cli {self.cli_version}", shell_output("#{{bin}}/codex --version")',
                    formula,
                )

    def test_versioned_homebrew_rejects_mislabeled_release(self):
        output = self.root / "Formula/enterprise-codex@0.52.1.rb"
        result = self.generate("homebrew", output, "--homebrew-version", "0.52.1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must match the MeshAgent release", result.stderr)
        self.assertFalse(output.exists())

    def test_winget_maps_architectures_to_public_archives_and_portable_codex(self):
        expected = {}
        for platform, architecture in (
            ("windows-x86_64", "x64"),
            ("windows-arm64", "arm64"),
        ):
            filename = f"enterprise-codex-{self.version}-{platform}.zip"
            payload = os.urandom(1024)
            (self.root / filename).write_bytes(payload)
            expected[architecture] = (
                f"{self.base_url}/{filename}",
                hashlib.sha256(payload).hexdigest().upper(),
            )
        output = self.root / "manifests"
        result = self.generate("winget", output)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = (output / "MeshAgent.EnterpriseCodex.installer.yaml").read_text()
        installers = re.findall(
            r"- Architecture: (\w+)\s+InstallerUrl: (.+)\s+InstallerSha256: (\w+)",
            manifest,
        )
        self.assertEqual(len(installers), 2)
        self.assertEqual(
            {
                architecture: (json.loads(url), sha256)
                for architecture, url, sha256 in installers
            },
            expected,
        )
        self.assertIn("NestedInstallerType: portable\n", manifest)
        self.assertIn("RelativeFilePath: codex.exe\n", manifest)
        self.assertIn("PortableCommandAlias: codex\n", manifest)
        self.assertEqual(len(list(output.glob("*.yaml"))), 3)
        for suffix, manifest_type in (
            (".yaml", "version"),
            (".installer.yaml", "installer"),
            (".locale.en-US.yaml", "defaultLocale"),
        ):
            with self.subTest(manifest_type=manifest_type):
                content = (output / f"MeshAgent.EnterpriseCodex{suffix}").read_text()
                self.assertIn(f'PackageVersion: "{self.version}"\n', content)
                self.assertEqual(
                    content.splitlines()[0],
                    "# yaml-language-server: $schema=https://aka.ms/"
                    f"winget-manifest.{manifest_type}.1.10.0.schema.json",
                )
                self.assertIn(f"ManifestType: {manifest_type}\n", content)
                self.assertIn("ManifestVersion: 1.10.0\n", content)

    def test_homebrew_can_test_one_os_without_other_os_archives(self):
        for operating_system, other_os in (("macos", "linux"), ("linux", "macos")):
            with self.subTest(operating_system=operating_system):
                artifacts = self.root / operating_system
                artifacts.mkdir()
                for architecture in ("arm64", "x86_64"):
                    (
                        artifacts
                        / f"enterprise-codex-{self.version}-{operating_system}-{architecture}.tar.gz"
                    ).write_bytes(b"archive fixture")
                output = artifacts / "enterprise-codex.rb"
                result = self.generate(
                    "homebrew",
                    output,
                    "--artifacts",
                    str(artifacts),
                    "--homebrew-os",
                    operating_system,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                formula = output.read_text()
                self.assertIn(f"on_{operating_system} do", formula)
                self.assertNotIn(f"on_{other_os} do", formula)
                self.assertIn(hashlib.sha256(b"archive fixture").hexdigest(), formula)

    def test_homebrew_can_test_intel_only_latest_and_versioned_formulas(self):
        filename = f"enterprise-codex-{self.version}-macos-x86_64.tar.gz"
        payload = b"Intel archive fixture"
        (self.root / filename).write_bytes(payload)
        for formula_version in (None, "0.52.2"):
            with self.subTest(formula_version=formula_version):
                name = "enterprise-codex"
                args = ["--homebrew-platform", "macos-x86_64"]
                if formula_version:
                    name += f"@{formula_version}"
                    args += ["--homebrew-version", formula_version]
                output = self.root / f"{name}.rb"
                result = self.generate("homebrew", output, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                formula = output.read_text()
                self.assertIn("on_macos do\n    on_intel do", formula)
                self.assertNotIn("on_arm do", formula)
                self.assertNotIn("on_linux", formula)
                self.assertEqual(
                    re.findall(r'url "([^"]+)"\s+sha256 "([^"]+)"', formula),
                    [
                        (
                            f"{self.base_url}/{filename}",
                            hashlib.sha256(payload).hexdigest(),
                        )
                    ],
                )
                self.assertEqual(
                    "keg_only :versioned_formula" in formula, bool(formula_version)
                )

    def test_missing_arm64_archive_prevents_winget_manifest_creation(self):
        (self.root / f"enterprise-codex-{self.version}-windows-x86_64.zip").write_bytes(
            b"x64 archive"
        )
        output = self.root / "manifests"
        result = self.generate("winget", output)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("windows-arm64.zip", result.stderr)
        self.assertFalse(output.exists())

    def test_missing_artifact_prevents_formula_creation(self):
        output = self.root / "Formula/enterprise-codex.rb"
        result = self.generate("homebrew", output)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
