# Security

Please report suspected credential leaks or unsafe execution privately to the repository maintainer through GitHub's private vulnerability reporting feature. Do not post keys or affected data in public issues.

Prefer runtime injection of `OCTOPARSE_API_KEY` for CI. File-based setup stores a verified key in plaintext under the user configuration directory. Use a private local directory outside repositories and shared folders. Protect your account, the plugin source and runtime. Anyone with access to those files or the running user session may have access to the key.

The offline HTML setup page embeds a public key and no third-party network scripts. Open only the original locally generated file in a trusted browser. Do not upload HTML, private session data, receipts or keys. The encrypted receipt protects the handoff only. It does not authenticate the author or defend against a compromised host. Confirm the intended download before requesting import. Session keys are discarded at completion, cancellation or later cleanup after expiry. File removal does not guarantee physical erasure. Remove residual downloads. Terminal imports require a confidential input channel. The optional manual web manager uses a loopback listener and private URL.

Disconnecting removes the local file. Revoke an exposed key in [Octoparse API Keys](https://www.octoparse.com/console/open-platform/api-keys).
