// Private helper. Its input and output are pipes owned by the Python runtime.
import { compactDecrypt, decodeProtectedHeader, exportJWK, generateKeyPair, importJWK } from "jose";
import { readFileSync } from "node:fs";

async function run(input) {
  if (Number(process.versions.node.split(".")[0]) < 22) throw Error();
  if (input.action === "prepare") {
    const pair = await generateKeyPair("RSA-OAEP-256", { extractable: true, modulusLength: 3072 });
    return { publicKey: await exportJWK(pair.publicKey), privateKey: await exportJWK(pair.privateKey) };
  }
  if (input.action !== "open") throw Error();
  const header = decodeProtectedHeader(input.receipt);
  if (header.alg !== "RSA-OAEP-256" || header.enc !== "A256GCM" ||
      header.kid !== input.kid || Object.keys(header).length !== 3) throw Error();
  const key = await importJWK(input.privateKey, "RSA-OAEP-256");
  const { plaintext } = await compactDecrypt(input.receipt, key, {
    keyManagementAlgorithms: ["RSA-OAEP-256"], contentEncryptionAlgorithms: ["A256GCM"]
  });
  return { value: new TextDecoder("utf-8", { fatal: true }).decode(plaintext) };
}

try {
  const input = JSON.parse(readFileSync(0, "utf8"));
  process.stdout.write(JSON.stringify(await run(input)));
} catch {
  process.exitCode = 1;
}
