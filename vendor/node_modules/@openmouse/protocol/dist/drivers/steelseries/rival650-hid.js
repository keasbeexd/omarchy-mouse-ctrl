import { RIVAL650_BUTTONS, RIVAL650_POLLING_RATES, STEELSERIES_PRODUCTS, STEELSERIES_VENDOR_ID, RIVAL650_REPORT_ID, steelseriesRival650BatteryQuery, steelseriesRival650ButtonsQuery, steelseriesRival650DecodeButtonsMapping, steelseriesRival650DecodeBattery, steelseriesRival650DpiOptions, steelseriesRival650EncodeButtonsMapping, steelseriesRival650EncodeLiftOffDistance, steelseriesRival650EncodePollingRate, steelseriesRival650EncodeSensitivity1, steelseriesRival650EncodeSleepTimer, steelseriesRival650SaveCommand, } from "@openmouse/protocol/steelseries";
/** rivalcfg's `command_approve_delay`, shared across every SteelSeries family. */
const COMMAND_DELAY_MS = 50;
/** rivalcfg reads input-report replies with a 200 ms timeout; allow slack. */
const RESPONSE_TIMEOUT_MS = 500;
/** rivalcfg profile default (`rival650.py`: `sensitivity1` default 800). */
const DEFAULT_DPI = 800;
const DEFAULT_POLLING_HZ = 1000;
function isBatteryReport(payload) {
    return payload.length >= 3 && !payload.subarray(3).some(Boolean);
}
function encodeCompleteButtonMap(mapping) {
    for (const name of Object.keys(RIVAL650_BUTTONS)) {
        if (!Object.hasOwn(mapping, name) || !mapping[name]) {
            throw new Error("A verified Rival 650 button map requires all seven assignments.");
        }
    }
    return steelseriesRival650EncodeButtonsMapping(mapping);
}
/**
 * SteelSeries Rival 650 Wireless WebHID control (`1038:172B` wired mode,
 * `1038:1726` 2.4 GHz wireless mode).
 *
 * DPI (two independent presets, `sensitivity1`/`sensitivity2` — this codec
 * exposes `setDpi` against preset 1 only, matching every other SteelSeries
 * family's single-`setDpi` surface), polling rate, lift-off distance,
 * and the sleep timer are write-only in this driver. The current button
 * mapping is read separately with 0x99. Unlike `SteelSeriesRival3WirelessHidClient`, this
 * device has **no firmware-query command** at all (`rival650.py` defines no
 * `firmware_version` block), so `readStatus` reports firmware as unknown
 * rather than probing for it. `battery_level` (`AA 01`) is readable and
 * doubles as this client's connectivity probe, same role it plays for the
 * Rival 3 Wireless. `readStatus` therefore has `valuesVerified: false`:
 * DPI, polling rate, and lift-off distance are the session's last-written
 * values (or rivalcfg's documented defaults before any write).
 *
 * The config channel is hidapi interface 0, per `rival650.py`'s
 * `"endpoint": 0` model entries (both PIDs); its WebHID collection shape has
 * not been captured yet, so the picker offers every interface and the wrong
 * ones fail the battery probe loudly.
 */
export class SteelSeriesRival650HidClient {
    device;
    queue = Promise.resolve();
    listenerAttached = false;
    inputWaiters = new Set();
    lastWritten = {
        dpi: null,
        pollingRateHz: null,
        liftOffDistance: null,
    };
    onInputReport = (event) => {
        if (event.reportId !== RIVAL650_REPORT_ID)
            return;
        const payload = new Uint8Array(event.data.buffer.slice(event.data.byteOffset, event.data.byteOffset + event.data.byteLength));
        for (const finish of [...this.inputWaiters])
            finish(payload);
    };
    constructor(device) {
        this.device = device;
    }
    static isSupported(device) {
        if (device.vendorId !== STEELSERIES_VENDOR_ID)
            return false;
        return STEELSERIES_PRODUCTS.get(device.productId)?.family === "rival650";
    }
    get pollIntervalMs() { return 30_000; }
    get supportedPollingRates() { return [...RIVAL650_POLLING_RATES]; }
    getDpiOptions() { return steelseriesRival650DpiOptions(); }
    async open() {
        if (!this.device.opened)
            await this.device.open();
        if (!this.listenerAttached) {
            this.device.addEventListener("inputreport", this.onInputReport);
            this.listenerAttached = true;
        }
    }
    async close() {
        if (this.listenerAttached) {
            this.device.removeEventListener("inputreport", this.onInputReport);
            this.listenerAttached = false;
        }
        if (this.device.opened)
            await this.device.close();
    }
    async readStatus() {
        return await this.run(async () => {
            await this.open();
            const battery = await this.probeBattery();
            const buttons = await this.readButtons().catch(() => null);
            const product = STEELSERIES_PRODUCTS.get(this.device.productId);
            const name = this.device.productName?.trim() || `SteelSeries ${product?.model ?? "Rival 650 Wireless"}`;
            return {
                brand: "SteelSeries",
                name,
                ui: {
                    family: "steelseries-rival650",
                    settingsReady: true,
                    valuesVerified: false,
                    hideUnsupportedPollingRates: true,
                    hideProcessingCard: true,
                    pollingNote: "The Rival 650 Wireless cannot report its current DPI, polling rate, or lift-off distance; values shown are the last written by this app, or assumed defaults.",
                    defaultDisplayName: "SteelSeries Rival 650 Wireless",
                },
                batteryPercent: battery.level,
                batteryState: battery.isCharging ? "Charging" : "Discharging",
                dpi: this.lastWritten.dpi ?? DEFAULT_DPI,
                pollingRateHz: this.lastWritten.pollingRateHz ?? DEFAULT_POLLING_HZ,
                supportedPollingRates: this.supportedPollingRates,
                activeProfile: null,
                connectionType: this.device.productId === 0x172b ? "Wired" : "Wireless",
                // `MouseStatus.liftOffDistance` is the shared three-stop Low/Medium/
                // High enum; this device's 1–8 mm scale does not map onto it cleanly
                // (same reason every sibling SteelSeries client reports null here),
                // so the raw last-written millimeter value stays internal to this
                // client (`this.lastWritten.liftOffDistance`) rather than surfaced.
                liftOffDistance: null,
                firmware: [],
                rival650ButtonMappings: buttons ? steelseriesRival650DecodeButtonsMapping(buttons) : undefined,
            };
        });
    }
    /** `15 01 <v>` — sensitivity preset 1. The device has no getter, so preset 2 is left untouched by this call. */
    async setDpi(dpi) {
        const report = steelseriesRival650EncodeSensitivity1(dpi);
        await this.run(async () => {
            await this.open();
            await this.write(report);
            await this.delay(COMMAND_DELAY_MS);
            await this.write(steelseriesRival650SaveCommand());
            this.lastWritten.dpi = dpi;
        });
        return dpi;
    }
    async setPollingRate(pollingRateHz) {
        const report = steelseriesRival650EncodePollingRate(pollingRateHz);
        await this.run(async () => {
            await this.open();
            await this.write(report);
            await this.delay(COMMAND_DELAY_MS);
            await this.write(steelseriesRival650SaveCommand());
            this.lastWritten.pollingRateHz = pollingRateHz;
        });
        return pollingRateHz;
    }
    /**
     * `20 01 <v>` — lift-off distance, 1–8 mm. Named distinctly from the
     * shared `setLiftOffDistance(lod: "Low" | "Medium" | "High")` surface
     * every other driver implements: the Rival 650's scale is a raw
     * millimeter range with no natural 3-way mapping onto that enum (see the
     * `readStatus` comment above), and giving it the same method name would
     * collapse `SupportedClient`'s intersected parameter type to `never` for
     * every driver, since TypeScript intersects the parameter types of a
     * union of function members. Not currently wired to any UI control.
     */
    async setLiftOffDistanceMm(millimeters) {
        const report = steelseriesRival650EncodeLiftOffDistance(millimeters);
        await this.run(async () => {
            await this.open();
            await this.write(report);
            await this.delay(COMMAND_DELAY_MS);
            await this.write(steelseriesRival650SaveCommand());
            this.lastWritten.liftOffDistance = millimeters;
        });
        return millimeters;
    }
    /** `2B 01 01 00 00 00 <v>` — idle minutes before sleep, 1–20. */
    async setSleepTimer(minutes) {
        const report = steelseriesRival650EncodeSleepTimer(minutes);
        await this.run(async () => {
            await this.open();
            await this.write(report);
            await this.delay(COMMAND_DELAY_MS);
            await this.write(steelseriesRival650SaveCommand());
        });
    }
    async setButtonsMapping(mapping) {
        const report = steelseriesRival650EncodeButtonsMapping(mapping);
        await this.run(async () => {
            await this.open();
            await this.writeAndSaveButtons(report);
        });
    }
    /** Writes a complete map, requests a save, and checks the immediate device report. */
    async setVerifiedButtonsMapping(mapping) {
        await this.run(async () => {
            await this.open();
            await this.writeVerifiedButtonReport(encodeCompleteButtonMap(mapping));
        });
    }
    /** Reads, merges and verifies an edit within the same queued operation. */
    async updateVerifiedButtonsMapping(edit) {
        await this.run(async () => {
            await this.open();
            const before = await this.readButtons({ requireUnambiguous: true });
            const current = before && steelseriesRival650DecodeButtonsMapping(before);
            if (!current)
                throw new Error("Could not read the current Rival 650 button assignments.");
            const report = encodeCompleteButtonMap(edit(current));
            // A previous attempt can have applied the map in RAM without saving it.
            await this.writeVerifiedButtonReport(report);
        });
    }
    async writeVerifiedButtonReport(report) {
        await this.writeAndSaveButtons(report);
        await this.delay(COMMAND_DELAY_MS);
        const actual = await this.readButtons();
        if (!actual)
            throw new Error("Could not read back the requested Rival 650 button assignments.");
        if (report.subarray(1).some((byte, index) => byte !== actual[index])) {
            throw new Error("The Rival 650 button readback does not match the requested assignments.");
        }
    }
    async writeAndSaveButtons(report) {
        await this.write(report);
        await this.delay(COMMAND_DELAY_MS);
        await this.write(steelseriesRival650SaveCommand());
    }
    async readButtons({ requireUnambiguous = false } = {}) {
        const read = async () => {
            const provisional = { sparse: null };
            const full = await this.awaitResponse(steelseriesRival650ButtonsQuery(), payload => {
                const mapping = steelseriesRival650DecodeButtonsMapping(payload);
                if (!mapping)
                    return false;
                if (payload.subarray(3).some(Boolean))
                    return true;
                if (mapping.button1.type !== "disabled" && mapping.button1.type !== "raw") {
                    provisional.sparse = payload;
                }
                return false;
            });
            return { full, sparse: provisional.sparse };
        };
        // A padded battery reply can look like a map with only the first button
        // enabled. Even repeated sparse replies can be stale battery telemetry.
        // Only an unambiguous read can supply the original fields for an edit.
        const first = await read();
        if (requireUnambiguous || first.full || !first.sparse)
            return first.full;
        // For display and explicit full-map readback, compare sparse replies
        // around a battery probe and reject a match with that probe.
        const battery = await this.awaitResponse(steelseriesRival650BatteryQuery(), isBatteryReport);
        const second = await read();
        if (second.full)
            return second.full;
        const confirmed = second.sparse;
        if (!confirmed || !battery || confirmed.subarray(0, 3).every((byte, index) => byte === battery[index])) {
            return null;
        }
        return first.sparse.every((byte, index) => byte === confirmed[index]) ? confirmed : null;
    }
    /**
     * `AA 01` — battery percentage and charging state. Doubles as the proof
     * that the granted interface is the config channel, same role it plays
     * for `SteelSeriesRival3WirelessHidClient`.
     */
    async probeBattery() {
        const payload = await this.awaitResponse(steelseriesRival650BatteryQuery(), isBatteryReport);
        if (!payload) {
            throw new Error("The Rival 650 Wireless did not answer on this interface. Close SteelSeries GG (and the SteelSeriesEngine service); if it still does not answer, add the device again and choose another entry.");
        }
        return steelseriesRival650DecodeBattery(payload);
    }
    async awaitResponse(query, accept) {
        let listener;
        let timer;
        const response = new Promise(resolve => {
            listener = payload => { if (accept(payload))
                resolve(payload); };
            timer = setTimeout(() => resolve(null), RESPONSE_TIMEOUT_MS);
            this.inputWaiters.add(listener);
        });
        try {
            await this.write(query);
            return await response;
        }
        finally {
            clearTimeout(timer);
            this.inputWaiters.delete(listener);
        }
    }
    async write(payload) {
        await this.device.sendReport(RIVAL650_REPORT_ID, payload.buffer);
    }
    delay(milliseconds) {
        return new Promise((resolve) => setTimeout(resolve, milliseconds));
    }
    async run(operation) {
        const result = this.queue.then(operation, operation);
        this.queue = result.then(() => undefined, () => undefined);
        return await result;
    }
}
//# sourceMappingURL=rival650-hid.js.map