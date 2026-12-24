// This page has no server. The CLI alone can verify and store the credential.
const setup = {{offline_data}};
for (const copy of Object.values(messages)) {
  copy.emptyText = copy.replaceText = copy.offlineText;
  copy.save = copy.change = copy.download;
  copy.busy = copy.encrypting;
}
const download = document.createElement("a");
download.download = setup.filename;
download.textContent = setup.filename;
$("masked").replaceChildren(download);
let blobUrl;
function discard() {
  key.value = "";
  if (blobUrl) URL.revokeObjectURL(blobUrl);
  blobUrl = null;
}
window.addEventListener("pagehide", discard);
window.addEventListener("pageshow", event => {
  if (event.persisted) display("expired");
});
$("eye").onclick = () => reveal($("eye").getAttribute("aria-pressed") !== "true");
$("cancel").onclick = () => {
  discard();
  display("cancelled");
};
key.oninput = () => { error = $("error").textContent = ""; };
key.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    primary.click();
  }
});
primary.onclick = async () => {
  if (busy || Date.now() >= until) return;
  const value = key.value.trim();
  if (!/^[!-~]{1,4096}$/.test(value)) {
    error = value ? "invalid" : "required";
    return render();
  }
  busy = primary.disabled = key.disabled = true;
  key.value = error = "";
  reveal(false);
  render();
  try {
    const receipt = await encryptReceipt(setup.publicKey, setup.kid, value);
    if (view === "cancelled" || view === "expired") return;
    if (Date.now() >= until) return display("expired");
    blobUrl = URL.createObjectURL(new Blob([receipt], {type:"application/octet-stream"}));
    download.href = blobUrl;
    // display() clears the previous connection summary.
    display("downloaded");
    $("masked").replaceChildren(download);
    $("masked").hidden = false;
    download.click();
    timer = setInterval(() => {
      if (Date.now() >= until) {
        discard();
        display("expired");
      }
    }, 1000);
  } catch {
    discard();
    display("unsupported");
  }
};
if (location.protocol !== "file:" || window.top !== window || !window.isSecureContext ||
    !globalThis.crypto?.subtle || !("download" in download)) {
  display("unsupported");
} else {
  until = setup.expires * 1000;
  display(setup.replace ? "replace" : "empty");
  timer = setInterval(tick, 1000);
  tick();
}
