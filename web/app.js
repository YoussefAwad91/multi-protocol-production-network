// Operator HMI. Every visual state is derived from gateway events (WebSocket) or from
// a snapshot (GET /api/status). The page never simulates production or inspection itself.
(() => {
  const $ = (id) => document.getElementById(id);
  const parts = new Map();          // pid -> { status }
  let socket = null;
  let base = "";                    // "" = same origin as this page
  let latestSnapshot = null;

  function resolveBase() {
    const saved = localStorage.getItem("gateway") || "";
    $("server").value = saved;
    base = saved ? `http://${saved}` : "";
    return saved ? `ws://${saved}/ws` : `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;
  }

  function updateTransportControls() {
    if (!latestSnapshot) return;
    if (!$("b-transport") || !$("modbus-host") || !$("apply-transport")) return;
    const transport = latestSnapshot.transport || {};
    $("b-transport").disabled = latestSnapshot.state !== "Idle" || !!transport.pending;
    $("modbus-host").disabled = latestSnapshot.state !== "Idle" || !!transport.pending;
    $("apply-transport").disabled = latestSnapshot.state !== "Idle" || !!transport.pending ||
      !latestSnapshot.devices.B.connected ||
      ($("b-transport").value === "modbus" && !$("modbus-host").value.trim());
  }

  async function loadNetworkConfig() {
    try {
      const config = await api("GET", "/api/config");
      if ($("modbus-host")) $("modbus-host").value = config.network.modbus_host || "";
      updateTransportControls();
    } catch (e) {
      log(`cannot load network configuration: ${e.message}`, "warn");
    }
  }

  function log(text, cls = "") {
    const li = document.createElement("li");
    li.textContent = `${new Date().toLocaleTimeString()}  ${text}`;
    if (cls) li.className = cls;
    $("log").prepend(li);
    while ($("log").children.length > 300) $("log").lastChild.remove();
  }

  async function api(method, path, body) {
    const res = await fetch(base + path, {
      method, headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || data.detail || `HTTP ${res.status}`);
    return data;
  }

  function setFeedback(text, bad = false) {
    $("feedback").textContent = text;
    $("feedback").style.color = bad ? "var(--fault)" : "var(--warn)";
  }

  // ---------- rendering -------------------------------------------------
  function renderSnapshot(s) {
    latestSnapshot = s;
    $("state").textContent = s.state;
    $("state").className = `state ${s.state}`;
    const fault = s.fault;
    $("fault").classList.toggle("hidden", !fault);
    $("fault").textContent = fault ? `FAULT ${fault.code}: ${fault.detail || ""} (operator Resume or Stop)` : "";
    const b = s.batch;
    $("c-batch").textContent = b ? `${b.batch_id}${b.closing ? " (closing)" : ""}` : (s.last_report ? s.last_report.batch_id : "none");
    $("c-produced").textContent = b ? b.produced : (s.last_report ? s.last_report.produced : 0);
    $("c-accepted").textContent = b ? b.accepted : (s.last_report ? s.last_report.accepted : 0);
    $("c-rejected").textContent = b ? b.rejected : (s.last_report ? s.last_report.rejected : 0);
    $("c-cancelled").textContent = b ? b.cancelled : (s.last_report ? s.last_report.cancelled : 0);
    $("c-queue").textContent = `${s.queue.length} / ${s.queue.capacity}`;
    const target = b ? b.parameters.target : 0;
    $("progress-bar").style.width = target ? `${Math.min(100, (100 * (b.accepted + b.rejected + b.cancelled)) / target)}%` : "0%";
    $("backpressure").classList.toggle("hidden", !s.backpressure);
    $("st-a").classList.toggle("active", s.state === "Running" && !s.backpressure);
    $("st-b").classList.toggle("active", !!s.inflight);
    renderDevices(s.devices);
    renderMetrics(s.metrics);
    const transport = s.transport || { current: "tcp", pending: null };
    if ($("b-transport")) {
      $("b-transport").value = transport.pending || transport.current;
      $("transport-status").textContent = transport.pending
        ? `Switching ESP32 B to ${transport.pending.toUpperCase()}…`
        : `Current: ${transport.current.toUpperCase()}. Switch is allowed while idle and reboots ESP32 B.`;
      $("modbus-host-field").classList.toggle("hidden", $("b-transport").value !== "modbus");
      $("b-transport").disabled = s.state !== "Idle" || !!transport.pending;
      if ($("modbus-host")) $("modbus-host").disabled = s.state !== "Idle" || !!transport.pending;
    }
    updateTransportControls();
    parts.clear();
    for (const item of s.queue.items) parts.set(item.pid, { status: item.status });
    renderParts();
    setLink(true);
  }

  function renderDevices(devs) {
    $("devices").innerHTML = "";
    for (const [name, d] of Object.entries(devs)) {
      const li = document.createElement("li");
      const bTransport = $("b-transport")?.value?.toUpperCase() || "TCP";
      const label = name === "A" ? "ESP32 A (serial)" : `ESP32 B (${bTransport})`;
      li.textContent = `${label}: ${d.connected ? "connected" : "DISCONNECTED"}${d.hb_age_ms != null ? `, heartbeat ${d.hb_age_ms} ms ago` : ""}`;
      $("devices").appendChild(li);
      $(`net-${name.toLowerCase()}`).classList.toggle("ok", d.connected);
      $(`net-${name.toLowerCase()}`).classList.toggle("down", !d.connected);
    }
  }

  function renderMetrics(m) {
    $("m-messages").textContent = m.messages;
    $("m-retries").textContent = m.retries;
    $("m-refused").textContent = m.refused;
    $("m-failed").textContent = m.failed;
    $("m-invalid").textContent = m.invalid;
  }

  function renderParts() {
    const slots = $("queue-slots");
    slots.innerHTML = "";
    const passLane = $("lane-pass"), failLane = $("lane-fail");
    passLane.innerHTML = ""; failLane.innerHTML = "";
    for (const [pid, p] of parts) {
      if (p.status === "PASS" || p.status === "FAIL") {
        const chip = document.createElement("span");
        chip.className = `part ${p.status}`; chip.textContent = pid;
        (p.status === "PASS" ? passLane : failLane).appendChild(chip);
        continue;
      }
      if (p.status === "CANCELLED" || p.status === "UNRESOLVED") continue;
      const slot = document.createElement("div");
      slot.className = `slot${p.status === "DISPATCHED" || p.status === "DELIVERED" || p.status === "ACCEPTED" ? " inspecting" : ""}`;
      slot.textContent = pid.slice(1);
      slots.appendChild(slot);
    }
  }

  function setLink(up) {
    $("link").textContent = up ? "live" : "offline";
    $("link").className = `pill ${up ? "on" : "off"}`;
  }

  // ---------- event handling (backend truth only) ------------------------
  function onEvent(ev) {
    const d = ev.data || {};
    switch (ev.type) {
      case "state.changed":
        log(`state ${d.from} -> ${d.to}${d.pause_reason ? ` (${d.pause_reason})` : ""}`, d.to === "Fault" ? "fault" : "");
        refresh();
        break;
      case "part.produced": log(`part ${d.pid} produced`); parts.set(d.pid, { status: "QUEUED" }); renderParts(); break;
      case "job.sent": log(`job ${d.jid} sent for ${d.pid}`); setStatus(d.pid, "DISPATCHED"); break;
      case "job.delivered": log(`job ${d.jid} delivered (rcpt)`); setStatus(d.pid, "DELIVERED"); break;
      case "job.accepted": log(`job ${d.jid} accepted by ESP32 B`); setStatus(d.pid, "ACCEPTED"); break;
      case "job.completed":
        log(`verdict ${d.verdict} for ${d.pid}`, d.verdict === "FAIL" ? "warn" : "");
        setStatus(d.pid, d.verdict); refresh(); break;
      case "fault.raised": log(`FAULT ${d.code}: ${d.detail}`, "fault"); refresh(); break;
      case "backpressure": log(d.active ? "production blocked: queue full" : "production resumed: queue has space", d.active ? "warn" : ""); refresh(); break;
      case "device.status": log(`${d.name} ${d.connected ? "connected" : "disconnected"}`, d.connected ? "" : "warn"); refresh(); break;
      case "transport.switching":
        log(`switching ESP32 B to ${d.transport.toUpperCase()}; board will reboot`, "warn");
        refresh(); break;
      case "transport.changed":
        log(`ESP32 B protocol changed to ${d.transport.toUpperCase()}`);
        if (!$("feedback").textContent.startsWith("Protocol changed, but")) {
          setFeedback(`ESP32 B is now using ${d.transport.toUpperCase()}.`);
        }
        refresh(); break;
      case "transport.switch_failed":
        log(`protocol switch to ${d.transport.toUpperCase()} failed: ${d.reason}`, "fault");
        setFeedback(`Protocol switch failed: ${d.reason}`, true);
        refresh(); break;
      case "transport.persistence_failed":
        log(`protocol changed, but gateway config was not saved: ${d.detail}`, "fault");
        setFeedback(`Protocol changed, but gateway config could not be saved: ${d.detail}`, true);
        refresh(); break;
      case "batch.started": log(`batch ${d.batch_id} started`); parts.clear(); refresh(); break;
      case "batch.completed":
        log(`batch ${d.batch_id} ${d.status}: accepted ${d.accepted}, rejected ${d.rejected}, cancelled ${d.cancelled}`);
        refresh(); break;
      case "comm.metric": renderMetrics(d.counters); break;
      case "queue.update": renderQueue(d); break;
      default: break;
    }
  }

  function setStatus(pid, status) {
    if (parts.has(pid) || status) parts.set(pid, { status });
    renderParts();
  }

  function renderQueue(q) {
    $("c-queue").textContent = `${q.length} / ${q.capacity}`;
  }

  async function refresh() {
    try { renderSnapshot(await api("GET", "/api/status")); } catch (e) { setLink(false); }
  }

  // ---------- connection ------------------------------------------------
  function connect() {
    if (socket) socket.close();
    const url = resolveBase();
    socket = new WebSocket(url);
    socket.onopen = () => { setLink(true); log(`connected to ${url}`); loadNetworkConfig(); };
    socket.onmessage = (msg) => {
      const ev = JSON.parse(msg.data);
      if (ev.type === "snapshot") renderSnapshot(ev.data); else onEvent(ev);
    };
    socket.onclose = () => { setLink(false); setTimeout(connect, 2000); };
  }

  // ---------- operator controls ------------------------------------------
  function batchBody() {
    const f = $("batch-form");
    const body = {};
    for (const el of f.elements) if (el.name) body[el.name] = Number(el.value);
    return body;
  }

  async function command(path, body) {
    setFeedback("");
    try {
      const res = await api("POST", path, body);
      setFeedback(`accepted (${Object.keys(res).join(", ") || "ok"})`);
    } catch (e) { setFeedback(e.message, true); }
  }

  $("start").onclick = () => {
    const form = $("batch-form");
    if (!form.reportValidity()) return;
    command("/api/batch/start", batchBody());
  };
  $("pause").onclick = () => command("/api/batch/pause");
  $("resume").onclick = () => command("/api/batch/resume");
  $("stop").onclick = () => { if (confirm("Stop the batch? Queued parts will be cancelled.")) command("/api/batch/stop"); };
  if ($("b-transport")) {
    $("b-transport").onchange = () => {
      $("modbus-host-field").classList.toggle("hidden", $("b-transport").value !== "modbus");
      updateTransportControls();
    };
  }
  if ($("modbus-host")) $("modbus-host").oninput = updateTransportControls;
  if ($("apply-transport")) {
    $("apply-transport").onclick = () => {
      const transport = $("b-transport").value;
      if (confirm(`Switch ESP32 B to ${transport.toUpperCase()}? This is only allowed while idle and will reboot the board.`)) {
        const body = { transport };
        if (transport === "modbus") body.modbus_host = $("modbus-host").value.trim();
        command("/api/network/transport", body);
      }
    };
  }
  $("reconnect").onclick = () => {
    const value = $("server").value.trim();
    if (value) localStorage.setItem("gateway", value); else localStorage.removeItem("gateway");
    connect(); refresh();
  };

  document.querySelectorAll(".tab-button").forEach((button) => {
    button.onclick = () => {
      const selected = button.dataset.tab;
      document.querySelectorAll(".tab-button").forEach((item) => {
        item.classList.toggle("active", item === button);
      });
      $("overview-tab").classList.toggle("hidden", selected !== "overview");
      $("results-tab").classList.toggle("hidden", selected !== "results");
    };
  });

  resolveBase();
  connect();
  refresh();
})();
