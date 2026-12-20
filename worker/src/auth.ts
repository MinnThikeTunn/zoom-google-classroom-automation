export function constantTimeEqual(a: string, b: string): boolean {
  const encoder = new TextEncoder();
  const aBytes = encoder.encode(a);
  const bBytes = encoder.encode(b);

  if (aBytes.length !== bBytes.length) {
    return false;
  }

  let diff = 0;
  for (let i = 0; i < aBytes.length; i += 1) {
    diff |= aBytes[i] ^ bBytes[i];
  }
  return diff === 0;
}

export function isAuthorizedInternal(request: Request, expectedToken: string): boolean {
  if (!expectedToken) {
    return false;
  }
  const authHeader = request.headers.get("Authorization");
  if (!authHeader) {
    return false;
  }
  const prefix = "Bearer ";
  if (!authHeader.startsWith(prefix)) {
    return false;
  }
  const providedToken = authHeader.slice(prefix.length);
  return constantTimeEqual(providedToken, expectedToken);
}
