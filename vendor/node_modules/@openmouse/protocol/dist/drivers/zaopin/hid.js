import { LamzuAtlantisHidClient } from "../lamzu-atlantis/hid.js";
import { ZAOPIN_3950_LIFT_OFF_STOP_CODES, ZAOPIN_CID, ZAOPIN_HANDSHAKE_KEY, ZAOPIN_POLLING_RATES, zaopinDecodeHandshake, zaopinEncodeHandshake, zaopinMaxPollingHz, zaopinModelForMid, zaopinProduct, } from "@openmouse/protocol/zaopin";
const HANDSHAKE_COMMAND = 0x01;
/** How long an unanswered or empty handshake waits before a later full read asks again. */
const IDENTIFY_RETRY_MS = 30_000;
/**
 * Zaopin's CompX generation: the wired mouse (0x3554:0xf526) and its
 * receivers (0xf524, 0xf527). The Atlantis client does the talking — same
 * report-8 transport, flash fields and sealing — and the handshake's MID and
 * connection type fill in the sensor limits and the polling ceiling. Reads and
 * the inherited write-then-read-back setters are verified with a Z1 PRO on
 * 0xf524; the wired id, the 8K receiver and the PAW3950 models are not (see
 * docs/zaopin-testing.md).
 */
export class ZaopinHidClient extends LamzuAtlantisHidClient {
    /** A Zaopin (CID 7) of a known MID; null until the handshake names one. */
    identity = null;
    identitySettled = false;
    nextIdentifyAt = 0;
    /** Exposed so a test can retry without waiting. */
    identifyRetryMs = IDENTIFY_RETRY_MS;
    constructor(device) {
        super(device, zaopinProduct(device.vendorId, device.productId) ?? null);
    }
    /**
     * Every product id covers several models, so the handshake always runs. A
     * receiver whose mouse is asleep or unpaired answers CID 0 / MID 0, and a
     * silent one times out; both ask again after IDENTIFY_RETRY_MS. Any other
     * reply settles it: another maker's CID or an unknown MID stays unidentified.
     */
    async identify() {
        if (this.identitySettled || Date.now() < this.nextIdentifyAt)
            return;
        try {
            const reply = zaopinDecodeHandshake(await this.request(HANDSHAKE_COMMAND, 0, zaopinEncodeHandshake(ZAOPIN_HANDSHAKE_KEY)));
            if (!reply || (reply.cid === 0 && reply.mid === 0)) {
                this.nextIdentifyAt = Date.now() + this.identifyRetryMs;
                return;
            }
            this.identitySettled = true;
            const model = reply.cid === ZAOPIN_CID ? zaopinModelForMid(reply.mid) : undefined;
            if (model)
                this.identity = { ...reply, ...model };
        }
        catch {
            this.nextIdentifyAt = Date.now() + this.identifyRetryMs;
        }
    }
    /**
     * Before identity: the shared controls only. Once named: the sensor's DPI
     * ceiling and lift-off codes, and every CompX rate up to the type's ceiling.
     */
    product() {
        const catalog = super.product();
        if (!catalog || !this.identity)
            return catalog;
        const maxHz = zaopinMaxPollingHz(this.identity.type);
        return {
            ...catalog,
            maxDpi: this.identity.maxDpi,
            ...(maxHz ? { pollingRates: ZAOPIN_POLLING_RATES.filter((rate) => rate <= maxHz) } : {}),
            ...(this.identity.sensor === "PAW3950"
                ? { liftOffStopCodes: ZAOPIN_3950_LIFT_OFF_STOP_CODES }
                : { supportsLiftOffDistance: true }),
        };
    }
    displayName() {
        return this.identity ? `Zaopin ${this.identity.model}` : super.displayName();
    }
    static isSupported(device) {
        return zaopinProduct(device.vendorId, device.productId) !== undefined
            && LamzuAtlantisHidClient.hasConfigCollection(device);
    }
}
//# sourceMappingURL=hid.js.map