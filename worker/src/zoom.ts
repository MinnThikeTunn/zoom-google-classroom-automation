import { constantTimeEqual } from "./auth";

const REPLAY_WINDOW_SECONDS = 300;

function bytesToHex(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let hex = "";
  for (let i = 0; i < bytes.length; i += 1) {
    hex += bytes[i].toString(16).padStart(2, "0");
  }
  return hex;
}

export async function hmacSha256Hex(secret: string, message: string): Promise<string> {
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, encoder.encode(message));
  return bytesToHex(signature);
}

export async function verifyZoomWebhookSignature(
  rawBody: string,
  timestampHeader: string | null,
  signatureHeader: string | null,
  secret: string,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): Promise<boolean> {
  if (!timestampHeader || !signatureHeader || !secret) {
    return false;
  }
  if (!/^\d+$/.test(timestampHeader)) {
    return false;
  }

  const timestamp = Number.parseInt(timestampHeader, 10);
  if (!Number.isFinite(timestamp) || Math.abs(nowSeconds - timestamp) > REPLAY_WINDOW_SECONDS) {
    return false;
  }

  const message = `v0:${timestampHeader}:${rawBody}`;
  const expectedDigest = await hmacSha256Hex(secret, message);
  const expectedSignature = `v0=${expectedDigest}`;
  return constantTimeEqual(signatureHeader, expectedSignature);
}

export async function createZoomValidationResponse(
  plainToken: string,
  secret: string,
): Promise<{ plainToken: string; encryptedToken: string }> {
  const encryptedToken = await hmacSha256Hex(secret, plainToken);
  return { plainToken, encryptedToken };
}
