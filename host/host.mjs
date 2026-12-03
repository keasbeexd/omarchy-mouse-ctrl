// Mouse CTRL's OpenMouse host: runs @openmouse/protocol drivers outside a
// browser. It has no device access of its own. The Python server starts it
// under Node's permission model (read access to host/ and vendor/ only: no
// writes, no network, no child processes), opens the hidraw nodes itself and
// answers this process's report requests over stdio.
//
// Framing: one JSON object per line, both ways, at most MAX_LINE bytes.
//
// Server -> host requests (each answered with {id, ok, ...} or {id, error}):
//   {id, op: "match", nodes: [NodeInfo]}        which node and driver, no I/O
//   {id, op: "open", nodes: [NodeInfo], node}   a session on one node
//   {id, op: "describe", session}               status, methods, option lists
//   {id, op: "call", session, method, args}     one set*/get* method
//   {id, op: "close", session}
// Host -> server report requests, only while a request above is running:
//   {hid, op: "open" | "get" | "set" | "write", node, rid?, len?, data?}
//   answered with {hid, ok, data?} or {hid, error}
// Server -> host events: {ev: "input", node, data}
//
// NodeInfo: {node: "hidrawN", vendorId, productId, name, descriptor: hex}
// Report data travels as lowercase hex.

import { createInterface } from "node:readline";
import { parseDescriptor, allCollections, reportBytes } from "./descriptor.mjs";

const MAX_LINE = 1 << 20;
const MAX_NODES = 16;
const MAX_ARGS = 4;
// The setters the server maps to capabilities (mousectrl/families/openmouse.py).
// Anything else a driver exposes (raw flash writes, link control, lighting,
// macros) is not reachable from here.
const SETTERS = new Set([
  "setDpi", "setDpiStageValue", "setDpiStageColor", "setDpiStageCount", "setActiveDpiStage",
  "setPollingRate", "setLiftOffDistance", "setMotionSync", "setAngleSnapping",
  "setRippleControl", "setTurboMode", "setPerformanceMode", "setSleepTimeout", "setDebounceTime",
  "setButtonMapping",
]);
const NODE_RE = /^hidraw[0-9]{1,4}$/;

globalThis.window = globalThis;

const { createSupportedClient, clientSupportScore, deviceBrand } =
  await import(new URL("../vendor/node_modules/@openmouse/protocol/dist/drivers/registry.js", import.meta.url));

// --- framing --------------------------------------------------------------

function send(obj) {
  const line = JSON.stringify(obj);
  if (line.length > MAX_LINE) throw new Error("reply too large");
  process.stdout.write(line + "\n");
}

let nextHid = 1;
const waiting = new Map(); // hid id -> {resolve, reject}

function hid(req) {
  const id = nextHid++;
  return new Promise((resolve, reject) => {
    waiting.set(id, { resolve, reject });
    send({ hid: id, ...req });
  });
}

const hex = (bytes) => Buffer.from(bytes).toString("hex");
const unhex = (text) => {
  if (typeof text !== "string" || text.length % 2 || !/^[0-9a-f]*$/.test(text)) throw new Error("bad hex");
  return Uint8Array.from(Buffer.from(text, "hex"));
};
const bytesOf = (data) => ArrayBuffer.isView(data)
  ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
  : new Uint8Array(data);

// --- WebHID-shaped device -------------------------------------------------

class HostDevice {
  constructor(info, { io }) {
    if (!info || !NODE_RE.test(info.node)) throw new Error("bad node");
    this.node = info.node;
    this.vendorId = info.vendorId & 0xffff;
    this.productId = info.productId & 0xffff;
    this.productName = String(info.name ?? "").slice(0, 128);
    this.collections = parseDescriptor(unhex(info.descriptor ?? ""));
    this.opened = false;
    this.io = io;
    this.listeners = new Set();
    const all = [...allCollections(this.collections)];
    this.numbered = all.some((c) => [...c.inputReports, ...c.outputReports, ...c.featureReports]
      .some((r) => r.reportId !== 0));
    this.featureLengths = new Map();
    for (const c of all) for (const r of c.featureReports) {
      this.featureLengths.set(r.reportId, Math.max(this.featureLengths.get(r.reportId) ?? 0, reportBytes(r)));
    }
  }
  guard() { if (!this.io) throw new DOMException("No device access while matching", "NotAllowedError"); }
  async open() {
    this.guard();
    if (!this.opened) { await hid({ op: "open", node: this.node }); this.opened = true; }
  }
  async close() { this.opened = false; }
  async forget() { this.opened = false; }
  async sendReport(reportId, data) {
    this.guard();
    await hid({ op: "write", node: this.node, data: hex([reportId & 0xff, ...bytesOf(data)]) });
  }
  async sendFeatureReport(reportId, data) {
    this.guard();
    await hid({ op: "set", node: this.node, data: hex([reportId & 0xff, ...bytesOf(data)]) });
  }
  async receiveFeatureReport(reportId) {
    this.guard();
    const length = (this.featureLengths.get(reportId) ?? Math.max(64, ...this.featureLengths.values())) + 1;
    const reply = await hid({ op: "get", node: this.node, rid: reportId & 0xff, len: length });
    const bytes = unhex(reply.data);
    return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  }
  deliver(bytes) {
    const reportId = this.numbered ? bytes[0] : 0;
    const body = this.numbered ? bytes.slice(1) : bytes;
    const event = { type: "inputreport", device: this, reportId, data: new DataView(body.buffer, body.byteOffset, body.byteLength) };
    for (const fn of this.listeners) {
      try { fn(event); } catch (err) { process.stderr.write(`input listener: ${String(err?.message ?? err).slice(0, 200)}\n`); }
    }
    if (typeof this.oninputreport === "function") this.oninputreport(event);
  }
  addEventListener(type, fn) { if (type === "inputreport") this.listeners.add(fn); }
  removeEventListener(type, fn) { if (type === "inputreport") this.listeners.delete(fn); }
}

// Sibling interfaces of open sessions, for drivers that look for them.
const devicesByNode = new Map();
Object.defineProperty(globalThis.navigator, "hid", {
  configurable: true,
  value: {
    getDevices: async () => [...devicesByNode.values()],
    requestDevice: async () => [],
    addEventListener() {},
    removeEventListener() {},
  },
});

// --- sessions -------------------------------------------------------------

const sessions = new Map();
let nextSession = 1;

function nodeList(nodes) {
  if (!Array.isArray(nodes) || !nodes.length || nodes.length > MAX_NODES) throw new Error("bad node list");
  return nodes;
}

function best(devices) {
  let found = null;
  for (const device of devices) {
    const score = clientSupportScore(device);
    if (score <= 0 || (found && found.score >= score)) continue;
    const client = createSupportedClient(device);
    if (client) found = { device, client, score };
  }
  return found;
}

function methodsOf(client) {
  const names = new Set();
  for (let proto = Object.getPrototypeOf(client); proto && proto !== Object.prototype; proto = Object.getPrototypeOf(proto)) {
    for (const name of Object.getOwnPropertyNames(proto)) {
      if (SETTERS.has(name) && typeof client[name] === "function") names.add(name);
    }
  }
  return [...names].sort();
}

const OPTION_GETTERS = {
  dpi: "getDpiOptions",
  sleep: "getSleepOptions",
  debounce: "getDebounceOptions",
  debounceMax: "getDebounceMaxMs",
  polling: "getSupportedPollingRates",
};

function options(client) {
  const out = {};
  for (const [key, name] of Object.entries(OPTION_GETTERS)) {
    if (typeof client[name] !== "function") continue;
    try {
      const value = client[name]();
      if (Array.isArray(value)) out[key] = value.filter(Number.isFinite).slice(0, 512);
      else if (Number.isFinite(value)) out[key] = value;
    } catch { /* getter needs state the device has not reported yet */ }
  }
  return out;
}

function session(id) {
  const s = sessions.get(id);
  if (!s) throw new Error(`no session ${id}`);
  return s;
}

const handlers = {
  match({ nodes }) {
    const devices = nodeList(nodes).map((info) => new HostDevice(info, { io: false }));
    const found = best(devices);
    if (!found) return { match: null };
    let brand = "";
    try { brand = String(deviceBrand(found.client) ?? "").slice(0, 32); } catch { /* unknown brand */ }
    return { match: { node: found.device.node, driver: found.client.constructor.name, brand, score: found.score } };
  },
  open({ nodes, node }) {
    const devices = nodeList(nodes).map((info) => new HostDevice(info, { io: true }));
    const device = devices.find((d) => d.node === node);
    if (!device) throw new Error(`${node} is not among the nodes`);
    const client = createSupportedClient(device);
    if (!client) throw new Error(`no OpenMouse driver for ${node}`);
    const id = nextSession++;
    for (const d of devices) devicesByNode.set(d.node, d);
    sessions.set(id, { client, devices });
    return { session: id, driver: client.constructor.name };
  },
  async describe({ session: id }) {
    const { client } = session(id);
    const status = await client.readStatus();
    return { status, methods: methodsOf(client), options: options(client) };
  },
  async call({ session: id, method, args }) {
    const { client } = session(id);
    if (typeof method !== "string" || !SETTERS.has(method) || typeof client[method] !== "function") {
      throw new Error(`no method ${String(method).slice(0, 48)}`);
    }
    if (!Array.isArray(args) || args.length > MAX_ARGS) throw new Error("bad arguments");
    return { result: (await client[method](...args)) ?? null };
  },
  async close({ session: id }) {
    const s = sessions.get(id);
    sessions.delete(id);
    if (s) {
      for (const d of s.devices) devicesByNode.delete(d.node);
      try { await s.client.close?.(); } catch { /* the server closes the descriptor regardless */ }
    }
    return {};
  },
};

// --- main loop ------------------------------------------------------------

const errorText = (err) => String(err?.message ?? err).replace(/[\u0000-\u001f\u007f]/g, " ").slice(0, 300);
let queue = Promise.resolve();

function dispatch(msg) {
  if (typeof msg.hid === "number") {
    const p = waiting.get(msg.hid);
    waiting.delete(msg.hid);
    if (!p) return;
    if (msg.error) p.reject(new DOMException(String(msg.error).slice(0, 300), "NetworkError"));
    else p.resolve(msg);
    return;
  }
  if (msg.ev === "input") {
    const device = devicesByNode.get(msg.node);
    if (device) { try { device.deliver(unhex(msg.data)); } catch { /* malformed event */ } }
    return;
  }
  const handler = Object.hasOwn(handlers, msg.op) ? handlers[msg.op] : null;
  // One request at a time; report replies and input events bypass the queue.
  queue = queue.then(async () => {
    try {
      if (!handler) throw new Error(`unknown op ${String(msg.op).slice(0, 32)}`);
      send({ id: msg.id, ok: true, ...(await handler(msg)) });
    } catch (err) {
      send({ id: msg.id, error: errorText(err) });
    }
  });
}

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  if (line.length > MAX_LINE) { process.stderr.write("line too long\n"); process.exit(3); }
  let msg;
  try { msg = JSON.parse(line); } catch { process.stderr.write("bad json\n"); return; }
  if (msg && typeof msg === "object") dispatch(msg);
});
rl.on("close", () => process.exit(0));
