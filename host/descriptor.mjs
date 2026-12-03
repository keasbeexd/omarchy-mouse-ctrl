// HID report descriptor -> WebHID-shaped collections, for host.mjs.

// Reports belong to the innermost collection that declares them, as in
// Chromium's WebHID; top-level collections carry their children.

export function parseDescriptor(bytes) {
  const tops = [];
  const open = [];
  let usagePage = 0, reportSize = 0, reportCount = 0, reportId = 0;
  let usages = [];
  const globals = [];
  const add = (kind) => {
    const target = open[open.length - 1];
    if (!target) return;
    let report = target[kind].find((r) => r.reportId === reportId);
    if (!report) target[kind].push(report = { reportId, items: [] });
    report.items.push({ reportSize, reportCount });
  };
  for (let i = 0; i < bytes.length;) {
    const prefix = bytes[i];
    if (prefix === 0xfe) { i += 3 + (bytes[i + 1] ?? 0); continue; }
    const size = [0, 1, 2, 4][prefix & 3], type = (prefix >> 2) & 3, tag = prefix >> 4;
    let value = 0;
    for (let k = 0; k < size; k++) value += (bytes[i + 1 + k] ?? 0) * 2 ** (8 * k);
    i += 1 + size;
    if (type === 0) {
      if (tag === 0xa) {
        const usage = usages[0] ?? usagePage * 0x10000;
        const collection = {
          usagePage: Math.floor(usage / 0x10000),
          usage: usage % 0x10000,
          type: value,
          inputReports: [], outputReports: [], featureReports: [], children: [],
        };
        if (open.length) open[open.length - 1].children.push(collection);
        else tops.push(collection);
        open.push(collection);
      } else if (tag === 0xc) open.pop();
      else if (tag === 0x8) add("inputReports");
      else if (tag === 0x9) add("outputReports");
      else if (tag === 0xb) add("featureReports");
      usages = [];
    } else if (type === 1) {
      if (tag === 0) usagePage = value;
      else if (tag === 7) reportSize = value;
      else if (tag === 8) reportId = value;
      else if (tag === 9) reportCount = value;
      else if (tag === 0xa) globals.push([usagePage, reportSize, reportCount, reportId]);
      else if (tag === 0xb && globals.length) [usagePage, reportSize, reportCount, reportId] = globals.pop();
    } else if (type === 2 && tag === 0) {
      usages.push(size === 4 ? value : usagePage * 0x10000 + value);
    }
  }
  return tops;
}

export function* allCollections(list) {
  for (const c of list) { yield c; yield* allCollections(c.children); }
}

export const reportBytes = (report) => report.items.reduce((bits, it) => bits + it.reportSize * it.reportCount, 0) / 8;

