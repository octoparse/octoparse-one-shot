import { CompactEncrypt, importJWK } from "jose";

globalThis.encryptReceipt = async (jwk, kid, value) => {
  const publicKey = await importJWK(jwk, "RSA-OAEP-256");
  const bytes = new TextEncoder().encode(value);
  try {
    return await new CompactEncrypt(bytes)
      .setProtectedHeader({ alg: "RSA-OAEP-256", enc: "A256GCM", kid })
      .encrypt(publicKey);
  } finally {
    bytes.fill(0);
  }
};
