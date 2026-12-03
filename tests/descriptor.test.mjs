import { test } from "node:test";
import assert from "node:assert/strict";
import { parseDescriptor, allCollections, reportBytes } from "../host/descriptor.mjs";

const hex = (s) => Uint8Array.from(Buffer.from(s, "hex"));

test("the HSK receiver's config interface: one 64-byte feature report", () => {
  const [top, ...rest] = parseDescriptor(hex("06ffff0900a10109001500250175089540b102c0"));
  assert.equal(rest.length, 0);
  assert.equal(top.usagePage, 0xffff);
  assert.equal(top.usage, 0);
  assert.deepEqual(top.featureReports.map((r) => [r.reportId, reportBytes(r)]), [[0, 64]]);
});

test("reports belong to the innermost collection", () => {
  // Mouse application collection holding a physical Pointer collection with input report 1.
  const [top] = parseDescriptor(hex("05010902a1018501" + "0901a100" + "05091901290315002501950375018102" + "c0c0"));
  assert.equal(top.usagePage, 1);
  assert.equal(top.usage, 2);
  assert.equal(top.inputReports.length, 0);
  assert.equal(top.children[0].usage, 1);
  assert.deepEqual(top.children[0].inputReports.map((r) => [r.reportId, reportBytes(r)]), [[1, 3 / 8]]);
  assert.equal([...allCollections([top])].length, 2);
});

test("an extended usage carries its own page", () => {
  const [top] = parseDescriptor(hex("0b0100ffffa101c0"));
  assert.equal(top.usagePage, 0xffff);
  assert.equal(top.usage, 1);
});

test("truncated input does not throw", () => {
  assert.doesNotThrow(() => parseDescriptor(hex("06ff")));
  assert.doesNotThrow(() => parseDescriptor(hex("fe05")));
});
