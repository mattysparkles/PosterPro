import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../posterpro-link.js", import.meta.url), "utf8");

function harness() {
  const listeners = {};
  const outbound = [];
  const runtimeMessages = [];
  let now = 1_800_000_000_000;
  class TestDate extends Date { static now() { return now; } }
  const context = {
    Date: TestDate,
    location: { origin: "https://posterpro.sparkleserver.site" },
    document: { addEventListener: (type, callback) => { listeners[`document:${type}`] = callback; } },
    window: {
      postMessage: (message, origin) => outbound.push({ message, origin }),
      addEventListener: (type, callback) => { listeners[`window:${type}`] = callback; },
    },
    chrome: {
      runtime: {
        getManifest: () => ({ version: "0.3.103" }),
        sendMessage: async (message) => {
          if (message.action === "get_connection_status") return { ok: true, device: { id: 7, browser: "Chrome", extension_version: "0.3.103" } };
          runtimeMessages.push(message);
          return { ok: true, device: { id: 12, name: "Chrome", user_id: 7 } };
        },
      },
    },
  };
  vm.runInNewContext(source, context);
  return { listeners, outbound, runtimeMessages, context, advance: (ms) => { now += ms; } };
}

test("PosterPro page detects the extension and one trusted authorize click pairs without exposing a device token", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(h.outbound[0].message.type, "PRESENCE");
  assert.equal(h.outbound[0].message.version, "0.3.103");
  assert.equal(h.outbound[0].message.device_id, 7);
  assert.equal(h.outbound[0].message.paired, true);
  h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  assert.equal(h.runtimeMessages.length, 0, "pairing without a trusted operator click is ignored");

  h.listeners["document:click"]({ isTrusted: true, target: { closest: () => ({}) } });
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  assert.equal(JSON.stringify(h.runtimeMessages), JSON.stringify([{ action: "pair_device", pairingCode: "x".repeat(32), deviceName: "PosterPro browser" }]));
  const authorized = h.outbound.at(-1).message;
  assert.equal(authorized.type, "AUTHORIZED");
  assert.equal(authorized.device.id, 12);
  assert.equal(JSON.stringify(h.outbound).includes("device_token"), false);
});

test("pairing reports a clear recovery action when extension runtime messaging is unavailable", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  h.context.chrome.runtime = undefined;
  h.listeners["document:click"]({ isTrusted: true, target: { closest: () => ({}) } });
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  const failure = h.outbound.at(-1).message;
  assert.equal(failure.type, "AUTHORIZATION_FAILED");
  assert.equal(failure.error_code, "EXTENSION_RUNTIME_UNAVAILABLE");
  assert.match(failure.error, /reload the extension.*refresh this PosterPro page/i);
});

test("pairing reports expiration instead of silently dropping a slow pairing-code response", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  h.listeners["document:click"]({ isTrusted: true, target: { closest: () => ({}) } });
  h.advance(60001);
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  assert.equal(h.runtimeMessages.length, 0);
  assert.equal(h.outbound.at(-1).message.type, "AUTHORIZATION_FAILED");
  assert.equal(h.outbound.at(-1).message.error_code, "PAIRING_AUTHORIZATION_EXPIRED");
  assert.match(h.outbound.at(-1).message.error, /click Pair this browser again/i);
});

test("pairing code without an operator click reports the required action", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  assert.equal(h.runtimeMessages.length, 0);
  assert.equal(h.outbound.at(-1).message.error_code, "TRUSTED_CLICK_REQUIRED");
});

test("Mercari local connect command opens through the paired extension without touching the hosted bridge", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "OPEN_MERCARI_SELL" },
  });
  assert.equal(JSON.stringify(h.runtimeMessages), JSON.stringify([{ action: "open_marketplace_tab", marketplace: "mercari" }]));
  assert.equal(h.outbound.at(-1).message.type, "MARKETPLACE_TAB_OPENED");
  assert.equal(h.outbound.at(-1).message.marketplace, "mercari");
});

test("ordinary eBay sold search is opened through the extension without page capture permissions", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "OPEN_EBAY_SOLD_RESEARCH", search_url: "https://www.ebay.com/sch/i.html?_nkw=keurig+K-Classic&LH_Sold=1&LH_Complete=1" },
  });
  assert.equal(JSON.stringify(h.runtimeMessages.at(-1)), JSON.stringify({ action: "open_ebay_sold_search", url: "https://www.ebay.com/sch/i.html?_nkw=keurig+K-Classic&LH_Sold=1&LH_Complete=1" }));
  assert.equal(h.outbound.at(-1).message.type, "EBAY_RESEARCH_TAB_OPENED");
  const manifest = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"));
  assert.equal((manifest.host_permissions || []).some((host) => host.includes("ebay.com")), false);
});

test("a stale page bridge requests one safe PosterPro page reload when extension runtime is gone", async () => {
  const h = harness();
  await new Promise((resolve) => setTimeout(resolve, 0));
  h.outbound.length = 0;
  h.context.chrome.runtime = undefined;
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: h.context.location.origin,
    data: { source: "posterpro-settings", type: "CHECK_EXTENSION" },
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(h.outbound.at(-1).message.type, "CONTEXT_INVALIDATED");
  assert.equal(h.outbound.at(-1).message.error_code, "EXTENSION_RUNTIME_UNAVAILABLE");
});

test("extension pairing bridge rejects foreign origins and untrusted clicks", async () => {
  const h = harness();
  h.listeners["document:click"]({ isTrusted: false, target: { closest: () => ({}) } });
  await h.listeners["window:message"]({
    source: h.context.window,
    origin: "https://evil.example",
    data: { source: "posterpro-settings", type: "PAIR_EXTENSION", pairing_code: "x".repeat(32) },
  });
  assert.equal(h.runtimeMessages.length, 0);
  await new Promise((resolve) => setTimeout(resolve, 0));
});

test("extension source and permissions do not read or transmit marketplace cookies", () => {
  const background = readFileSync(new URL("../background.js", import.meta.url), "utf8");
  const manifest = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"));
  assert.doesNotMatch(background, /chrome\.cookies|cookies_present/);
  assert.equal(manifest.permissions.includes("cookies"), false);
});
