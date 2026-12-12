import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { componentize } from "@bytecodealliance/componentize-js";
import { _setPreopens } from "@bytecodealliance/preview2-shim/filesystem";

const directory = fileURLToPath(new URL("./", import.meta.url));
_setPreopens({ "/code-mode-build": directory });
const { component } = await componentize(
  await readFile(new URL("./cell.js", import.meta.url), "utf8"),
  {
    witPath: "/code-mode-build/wit",
    disableFeatures: ["stdio", "random", "http", "fetch-event"],
  },
);
await writeFile(new URL("./codex-code-mode-cell.wasm", import.meta.url), component);
