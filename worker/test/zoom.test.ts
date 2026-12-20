import { describe, expect, it } from "vitest";
import {
  createZoomValidationResponse,
  hmacSha256Hex,
  verifyZoomWebhookSignature,
} from "../src/zoom";

describe("Zoom webhook crypto", () => {
  const secret = "test_zoom_webhook_secret_token";

  it("verifies a valid x-zm-signature within the replay window", async () => {
    const rawBody = JSON.stringify({ event: "recording.completed", payload: { object: { id: 123 } } });
    const now = 1700000000;
    const timestamp = String(now - 30);
    const digest = await hmacSha256Hex(secret, `v0:${timestamp}:${rawBody}`);
    const signature = `v0=${digest}`;

    const ok = await verifyZoomWebhookSignature(rawBody, timestamp, signature, secret, now);
    expect(ok).toBe(true);
  });

  it("rejects an invalid signature", async () => {
    const rawBody = JSON.stringify({ event: "recording.completed" });
    const now = 1700000000;
    const timestamp = String(now);

    const ok = await verifyZoomWebhookSignature(rawBody, timestamp, "v0=deadbeef", secret, now);
    expect(ok).toBe(false);
  });

  it("rejects a stale timestamp outside 300 seconds", async () => {
    const rawBody = JSON.stringify({ event: "recording.completed" });
    const now = 1700000000;
    const staleTimestamp = String(now - 301);
    const digest = await hmacSha256Hex(secret, `v0:${staleTimestamp}:${rawBody}`);

    const ok = await verifyZoomWebhookSignature(
      rawBody,
      staleTimestamp,
      `v0=${digest}`,
      secret,
      now,
    );
    expect(ok).toBe(false);
  });

  it("rejects missing or non-numeric timestamp headers", async () => {
    const rawBody = "{}";
    expect(await verifyZoomWebhookSignature(rawBody, null, "v0=abc", secret, 1700000000)).toBe(
      false,
    );
    expect(await verifyZoomWebhookSignature(rawBody, "not-a-num", "v0=abc", secret, 1700000000)).toBe(
      false,
    );
  });

  it("computes exact CRC validation response using HMAC-SHA256 of plainToken only", async () => {
    const plainToken = "qgg8vlvZRS6UYooatFL8Aw";
    const expectedEncrypted = await hmacSha256Hex(secret, plainToken);

    const response = await createZoomValidationResponse(plainToken, secret);
    expect(response).toEqual({
      plainToken,
      encryptedToken: expectedEncrypted,
    });
  });
});
