"""Package the Rustdoc cases compiled by the threaded WASI archive producer."""

import json
from pathlib import Path
import re
import shutil
import sys


WASM_HEADER = b"\0asm\x01\0\0\0"
CASE_LOCATION = re.compile(r"(?P<path>.+?) - .*?\(line (?P<line>[0-9]+)\)$")
FENCE = re.compile(r"\s*(?://[/!]|\*)?\s*(?:```+|~~~+)(.*)$")


def case_source(workspace, name):
    location = CASE_LOCATION.fullmatch(name)
    if location is None:
        raise ValueError(f"Unrecognized Rustdoc source location: {name}")
    path = location["path"]
    line = int(location["line"])
    source = (workspace / path).resolve()
    if not source.is_relative_to(workspace):
        raise ValueError(f"Rustdoc source is outside the workspace: {name}")
    for directory in source.parents:
        if (directory / "Cargo.toml").is_file():
            return path, line, source, directory.relative_to(workspace)
        if directory == workspace:
            break
    raise ValueError(f"Rustdoc source has no crate directory: {name}")


def case_mode(source, line):
    lines = source.read_text(encoding="utf-8").splitlines()
    fence = FENCE.fullmatch(lines[line - 1]) if 1 <= line <= len(lines) else None
    if fence is None:
        raise ValueError(f"Cannot read Rustdoc fence at {source}:{line}")
    tags = set(re.split(r"[,\s]+", fence[1].strip()))
    if "compile_fail" in tags:
        return "compile_fail"
    if "no_run" in tags:
        return "no_run"
    if "should_panic" in tags:
        # A plain runner exit cannot identify an expected guest panic.
        raise ValueError(
            f"Rustdoc should_panic needs guest panic evidence at {source}:{line}"
        )
    return "run"


def package_doctests(workspace, compiled, report, output):
    results = []
    seen = set()
    binaries = set()
    output.mkdir()
    for record in map(json.loads, report.read_text(encoding="utf-8").splitlines()):
        if record["type"] != "test" or record["event"] not in ("ok", "ignored"):
            continue
        name = record["name"]
        if name in seen:
            raise ValueError(f"Duplicate Rustdoc case: {name}")
        seen.add(name)
        path, line, source, crate = case_source(workspace, name)
        mode = "ignored" if record["event"] == "ignored" else case_mode(source, line)
        case = {"name": name, "crate": crate.as_posix(), "mode": mode}
        if mode in ("run", "no_run"):
            # Rustdoc writes each unmerged executable below its source/line id.
            stem = re.sub(r"[^A-Za-z0-9]", "_", path)
            binary = compiled / f"{stem}_{line}_0" / "rust_out.wasm"
            with binary.open("rb") as executable:
                if executable.read(len(WASM_HEADER)) != WASM_HEADER:
                    raise ValueError(f"Rustdoc executable is not guest Wasm: {binary}")
            binaries.add(binary)
            case["binary"] = f"{len(results):04}.wasm"
            shutil.copy2(binary, output / case["binary"])
        results.append(case)
    if not results or binaries != set(compiled.rglob("*.wasm")):
        raise ValueError("Rustdoc report and compiled WebAssembly inventory differ")
    (output / "manifest.json").write_text(
        json.dumps({"schema": "flocker.codex-doctests.v1", "cases": results}, indent=2)
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    workspace_arg, compiled_arg, report_arg, output_arg = map(Path, sys.argv[1:])
    package_doctests(workspace_arg.resolve(), compiled_arg, report_arg, output_arg)
