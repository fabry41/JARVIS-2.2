import { describe, expect, it } from "vitest";
import { pushSupport, urlBase64ToUint8Array } from "./push";
import { chatIdFromSearch } from "@/hooks/useOpenChatFromNotification";

const ok = { isSecureContext: true, hasServiceWorker: true, hasPushManager: true, isIos: false, standalone: false, permission: "default" };

describe("pushSupport", () => {
  it("tutto a posto → ok", () => expect(pushSupport(ok)).toEqual({ ok: true }));
  it("pagina non HTTPS → insecure (prima di ogni altro motivo)", () => {
    expect(pushSupport({ ...ok, isSecureContext: false, isIos: true })).toEqual({ ok: false, reason: "insecure" });
  });
  it("iPhone da Safari (non installata) → ios_not_installed", () => {
    expect(pushSupport({ ...ok, isIos: true, standalone: false })).toEqual({ ok: false, reason: "ios_not_installed" });
    expect(pushSupport({ ...ok, isIos: true, standalone: true })).toEqual({ ok: true });
  });
  it("senza service worker o PushManager → unsupported", () => {
    expect(pushSupport({ ...ok, hasPushManager: false })).toEqual({ ok: false, reason: "unsupported" });
    expect(pushSupport({ ...ok, hasServiceWorker: false })).toEqual({ ok: false, reason: "unsupported" });
  });
  it("permesso negato → denied", () => expect(pushSupport({ ...ok, permission: "denied" })).toEqual({ ok: false, reason: "denied" }));
});

describe("urlBase64ToUint8Array", () => {
  it("decodifica base64url con e senza padding", () => {
    expect(Array.from(urlBase64ToUint8Array("AQID"))).toEqual([1, 2, 3]);
    expect(Array.from(urlBase64ToUint8Array("-_8"))).toEqual([251, 255]);
  });
});

describe("chatIdFromSearch", () => {
  it("legge l'id", () => expect(chatIdFromSearch("?chat=abc-123_X")).toBe("abc-123_X"));
  it("rifiuta assenti e caratteri strani", () => {
    expect(chatIdFromSearch("")).toBeNull();
    expect(chatIdFromSearch("?chat=")).toBeNull();
    expect(chatIdFromSearch("?chat=../../x")).toBeNull();
    expect(chatIdFromSearch("?chat=" + "a".repeat(81))).toBeNull();
  });
});
