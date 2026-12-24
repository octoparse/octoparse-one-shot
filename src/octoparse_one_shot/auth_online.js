async function send(action, extra={}) {
  const response = await fetch("/session",{
    method:"POST", headers:{"Content-Type":"application/json","X-Session":token},
    body:JSON.stringify({action,...extra}),credentials:"omit",redirect:"error",keepalive:action==="cancel"
  });
  if (!response.ok) throw Error();
  return response.json();
}
$("eye").onclick = () => reveal($("eye").getAttribute("aria-pressed") !== "true");
key.oninput = () => {
  error = "";
  $("error").textContent = "";
};
window.addEventListener("pagehide",() => {
  key.value = "";
  if (token && cancelOnClose) send("cancel").catch(() => {});
});
$("remove").onclick = () => display("disconnect");
$("cancel").onclick = () => {
  if (view === "disconnect") return display("configured");
  send("cancel").then(r => display(r.status)).catch(() => { if (token) display("expired"); });
};
key.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    primary.click();
  }
});
primary.onclick = async () => {
  if (busy) return;
  if (view === "configured") return display("replace");
  const removing = view === "disconnect";
  if (!removing && !key.value.trim()) {
    error = "required";
    render();
    return;
  }
  $("cancel").disabled = removing;
  primary.disabled = busy = true;
  key.disabled = true;
  reveal(false);
  error = "";
  render();
  try {
    const {status} = await (removing ? send("disconnect",{confirmed:true}) : send("save",{key:key.value}));
    if (!token) return;
    if (["ready","cleared","expired"].includes(status)) return display(status);
    error = status;
    primary.disabled = busy = $("cancel").disabled = false;
    key.disabled = removing;
    render();
  } catch { if (token) display("expired"); }
};
async function init() {
  if (!token) return display("expired");
  try {
    const info = await send("info");
    cancelOnClose = !info.canReopen;
    if (info.status === "storage") return display("storage");
    $("masked").textContent = "••••••••" + info.suffix;
    until = Date.now() + info.seconds * 1000;
    display(info.status);
    timer = setInterval(tick,1000);
    tick();
  } catch { display("expired"); }
}
init();
