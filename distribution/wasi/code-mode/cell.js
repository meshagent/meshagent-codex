import { exit as wasiExit } from "wasi:cli/exit@0.2.4";
import { getStdin } from "wasi:cli/stdin@0.2.4";
import { getStdout } from "wasi:cli/stdout@0.2.4";

const MAX_FRAME_BYTES = 64 * 1024 * 1024;
const PIPE_CHUNK = 4096;
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const parse = JSON.parse;
const stringify = JSON.stringify;
const encode = new TextEncoder().encode.bind(new TextEncoder());
const decode = new TextDecoder("utf-8", { fatal: true }).decode.bind(
  new TextDecoder("utf-8", { fatal: true }),
);
const defer = globalThis.setTimeout.bind(globalThis);
const PromiseConstructor = Promise;
const toString = String;
const defineProperty = Object.defineProperty;
const own = Object.hasOwn;
const objectEntries = Object.entries;
const EXIT = Object.freeze({});

function transport(input, output) {
  const read = input.blockingRead.bind(input);
  const write = output.blockingWriteAndFlush.bind(output);
  let buffer = new Uint8Array();
  return {
    read() {
      const parts = [];
      let size = 0;
      while (true) {
        if (buffer.length === 0) {
          buffer = read(BigInt(PIPE_CHUNK));
          if (buffer.length === 0) throw new Error("Code Mode host closed stdin");
        }
        const newline = buffer.indexOf(10);
        const count = newline < 0 ? buffer.length : newline;
        size += count;
        if (size > MAX_FRAME_BYTES) throw new Error("Code Mode cell message exceeds its size limit");
        parts.push(buffer.subarray(0, count));
        buffer = buffer.subarray(count + (newline >= 0 ? 1 : 0));
        if (newline >= 0) {
          const frame = new Uint8Array(size);
          let offset = 0;
          for (const part of parts) {
            frame.set(part, offset);
            offset += part.length;
          }
          return parse(decode(frame));
        }
      }
    },
    write(event) {
      const frame = encode(stringify(event) + "\n");
      if (frame.length > MAX_FRAME_BYTES + 1) throw new Error("Code Mode cell output exceeds its size limit");
      for (let offset = 0; offset < frame.length; offset += PIPE_CHUNK) {
        write(frame.subarray(offset, offset + PIPE_CHUNK));
      }
    },
  };
}

function describeError(error) {
  try {
    return toString(error).slice(0, 8192);
  } catch {
    return "JavaScript cell failed";
  }
}

async function execute(io, { source, tools, preloads, stored_values }) {
  const saved = Object.create(null);
  const writes = Object.create(null);
  const catalog = Object.create(null);
  const pending = new Map();
  const timers = new Map();
  let nextTimer = 1;
  let nextTool = 1;
  let finished = false;
  let error = null;
  let exitRequested = false;

  const write = message => {
    if (!finished && !exitRequested) io.write(message);
  };
  const output = item => write({ type: "output", item });
  const text = value => output({
    type: "input_text",
    text: typeof value === "string" ? value : (stringify(value) ?? toString(value)),
  });
  const content = item => {
    if (!item || !["input_text", "input_image", "input_audio"].includes(item.type)) {
      throw new TypeError("invalid Code Mode output content");
    }
    output(item);
  };
  const image = (value, detail) => {
    const imageUrl = typeof value === "string" ? value : value?.image_url ?? value?.url;
    if (typeof imageUrl !== "string") throw new TypeError("image requires an image URL");
    output({ type: "input_image", image_url: imageUrl, detail: detail ?? value?.detail });
  };

  for (const [key, value] of objectEntries(stored_values)) saved[key] = value;
  for (const [slot, tool] of tools.entries()) {
    defineProperty(catalog, tool.name, {
      enumerable: true,
      value(input) {
        if (finished || exitRequested) throw new Error("Code Mode cell has exited");
        const id = "tool-" + nextTool++;
        return new PromiseConstructor((resolve, reject) => {
          write({ type: "tool_call", slot, id, input });
          pending.set(id, { resolve, reject });
        });
      },
    });
  }

  const globals = {
    tools: catalog,
    ALL_TOOLS: tools,
    text,
    content,
    image,
    generatedImage(value) {
      image(value);
      if (typeof value?.output_hint === "string") text(value.output_hint);
    },
    audio(value) {
      content({ ...value, type: "input_audio" });
    },
    store(key, value) {
      const encoded = stringify(value);
      if (encoded === undefined) throw new TypeError("store requires a serializable value");
      writes[toString(key)] = parse(encoded);
    },
    load(key) {
      key = toString(key);
      const value = own(writes, key) ? writes[key] : saved[key];
      return value === undefined ? undefined : parse(stringify(value));
    },
    notify(value) {
      write({ type: "notify", text: toString(value) });
    },
    yield_control() {
      write({ type: "yield" });
    },
    exit() {
      exitRequested = true;
      throw EXIT;
    },
    setTimeout(callback, delay, ...args) {
      if (typeof callback !== "function") throw new TypeError("timer callback must be a function");
      if (timers.size >= 256) throw new RangeError("too many Code Mode timers");
      const id = nextTimer++;
      const delayMs = Math.min(2147483647, Math.max(0, Math.floor(Number(delay) || 0)));
      timers.set(id, () => callback(...args));
      write({ type: "schedule_timer", id, delay_ms: delayMs });
      return id;
    },
    clearTimeout(id) {
      if (timers.delete(id)) write({ type: "cancel_timer", id });
    },
  };
  for (const [name, value] of objectEntries(globals)) {
    defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }

  // The worker cannot open a file or socket. Keep model code away from the
  // engine's Web APIs and expose only Code Mode's callback and output helpers.
  for (const name of ["console", "fetch", "Atomics", "SharedArrayBuffer", "WebAssembly",
    "setInterval", "clearInterval", "Worker"]) {
    Reflect.deleteProperty(globalThis, name);
  }

  write({ type: "started" });
  try {
    for (const prelude of preloads) (0, eval)(prelude);
    const promise = new AsyncFunction('"use strict";\n' + source)();
    promise.then(
      () => { finished = true; },
      failure => {
        error = (failure === EXIT || exitRequested) ? null : describeError(failure);
        finished = true;
      },
    );
    while (!finished && !exitRequested) {
      // A timer task advances the SpiderMonkey job queue to quiescence before
      // handing the observation back to the Rust cell actor.
      await new PromiseConstructor(resolve => defer(resolve, 0));
      if (finished || exitRequested) break;
      write({ type: "pending" });
      const response = io.read();
      if (response.type === "timer_fired") {
        const timer = timers.get(response.id);
        timers.delete(response.id);
        if (timer) timer();
        continue;
      }
      const toolCall = pending.get(response.id);
      if (!toolCall) throw new Error("unknown Code Mode tool result");
      pending.delete(response.id);
      if (response.type === "tool_result") toolCall.resolve(response.value);
      else if (response.type === "tool_error") toolCall.reject(response.message);
      else throw new Error("invalid Code Mode host message");
    }
  } catch (failure) {
    if (failure !== EXIT && !exitRequested) error = describeError(failure);
  }
  return { type: "done", writes, error };
}

export const run = {
  async run() {
    const io = transport(getStdin(), getStdout());
    try {
      const start = io.read();
      if (start.type !== "start") throw new Error("first Code Mode message must start a cell");
      io.write(await execute(io, start));
    } catch (failure) {
      io.write({ type: "done", writes: {}, error: describeError(failure) });
    }
    // The result frame has been flushed. Retire this one-shot CLI process.
    wasiExit({ tag: "ok" });
  },
};
