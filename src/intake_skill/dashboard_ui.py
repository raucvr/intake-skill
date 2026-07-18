"""Inline single-page dashboard UI served by dashboard.py."""

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Intake Skill Dashboard</title>
  <meta name="intake-dashboard-token" content="__DASHBOARD_TOKEN__">
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f8fb;
      --panel: #ffffff;
      --line: #d9e1ea;
      --text: #17212f;
      --muted: #627186;
      --ok: #18794e;
      --warn: #a15c00;
      --bad: #b42318;
      --blue: #1d5fd0;
      --shadow: 0 8px 28px rgba(23, 33, 47, 0.08);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      letter-spacing: 0;
    }
    header {
      padding: 28px 32px 18px;
      border-bottom: 1px solid var(--line);
      background: #ffffff;
    }
    h1 { margin: 0; font-size: 28px; line-height: 1.2; }
    .subhead { margin-top: 8px; color: var(--muted); font-size: 14px; }
    main { padding: 24px 32px 36px; max-width: 1320px; margin: 0 auto; }
    .grid { display: grid; gap: 16px; }
    .metrics { grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); }
    .columns { grid-template-columns: minmax(0, 1.2fr) minmax(360px, 0.8fr); align-items: start; margin-top: 16px; }
    section, .metric {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
    }
    .metric { padding: 18px; min-height: 118px; }
    .label { color: var(--muted); font-size: 13px; }
    .value { margin-top: 8px; font-size: 26px; line-height: 1.15; font-weight: 700; }
    .detail { margin-top: 10px; color: var(--muted); font-size: 13px; overflow-wrap: anywhere; }
    section { padding: 18px; }
    h2 { margin: 0 0 14px; font-size: 17px; }
    .status { display: inline-flex; align-items: center; gap: 8px; font-weight: 700; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--muted); flex: 0 0 auto; }
    .ok .dot { background: var(--ok); }
    .warn .dot { background: var(--warn); }
    .bad .dot { background: var(--bad); }
    table { width: 100%; border-collapse: collapse; font-size: 14px; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
    th { color: var(--muted); font-weight: 600; font-size: 12px; text-transform: uppercase; }
    code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    code { color: #29364a; overflow-wrap: anywhere; }
    pre {
      margin: 0;
      padding: 14px;
      max-height: 360px;
      overflow: auto;
      background: #101828;
      color: #e4e7ec;
      border-radius: 6px;
      font-size: 12px;
      line-height: 1.45;
      white-space: pre-wrap;
    }
    .stack { display: grid; gap: 16px; }
    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 24px;
      padding: 2px 8px;
      border: 1px solid var(--line);
      border-radius: 999px;
      font-size: 12px;
      color: var(--muted);
      background: #f9fbfd;
    }
    .paths { display: grid; gap: 8px; font-size: 13px; color: var(--muted); }
    .path-row { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 8px; }
    .button {
      appearance: none;
      border: 1px solid var(--line);
      background: #ffffff;
      border-radius: 6px;
      padding: 8px 10px;
      cursor: pointer;
      color: var(--text);
    }
    .button.primary {
      background: var(--blue);
      border-color: var(--blue);
      color: #ffffff;
    }
    .button.danger:hover { border-color: var(--bad); color: var(--bad); }
    .button:hover { border-color: var(--blue); }
    input[type="time"], input[type="text"] {
      min-height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 6px 8px;
      font: inherit;
    }
    .controls { display: grid; gap: 14px; }
    .control-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .control-label { min-width: 96px; color: var(--muted); font-size: 13px; }
    .message { color: var(--muted); font-size: 13px; min-height: 18px; }
    .section-note { color: var(--muted); font-size: 13px; margin: -6px 0 12px; }
    .mini { color: var(--muted); font-size: 12px; }
    a { color: var(--blue); text-decoration: none; }
    a:hover { text-decoration: underline; }
    @media (max-width: 980px) {
      header { padding: 22px 18px 16px; }
      main { padding: 18px; }
      .metrics, .columns { grid-template-columns: 1fr; }
      .path-row { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Intake Skill Dashboard</h1>
    <div class="subhead">Local monitor for Voice Memos sync, LaunchAgent automation, ASR output, reports, and logs. <button class="button" id="refresh">Refresh</button></div>
  </header>
  <main>
    <div class="grid metrics">
      <div class="metric"><div class="label">Automation</div><div class="value" id="cronValue">...</div><div class="detail" id="cronDetail"></div></div>
      <div class="metric"><div class="label">Last Run</div><div class="value" id="lastRunValue">...</div><div class="detail" id="lastRunDetail"></div></div>
      <div class="metric"><div class="label">Processed Audio</div><div class="value" id="audioValue">...</div><div class="detail" id="audioDetail"></div></div>
      <div class="metric"><div class="label">Archive</div><div class="value" id="archiveValue">...</div><div class="detail" id="archiveDetail"></div></div>
      <div class="metric"><div class="label">Generated Text</div><div class="value" id="textValue">...</div><div class="detail" id="textDetail"></div></div>
      <div class="metric"><div class="label">Today Queue</div><div class="value" id="syncValue">...</div><div class="detail" id="syncDetail"></div></div>
    </div>
    <div class="grid columns">
      <div class="stack">
        <section>
          <h2>Recent Days</h2>
          <div class="section-note">Processed data in <code>data/YYYYMMDD</code>. Reports open only when AI postprocess has generated HTML.</div>
          <table>
            <thead><tr><th>Day</th><th>Audio</th><th>Duration</th><th>Transcript</th><th>Generated Text</th><th>Reports</th><th>Updated</th></tr></thead>
            <tbody id="daysBody"></tbody>
          </table>
        </section>
        <section>
          <h2>Today Queue</h2>
          <div class="section-note">What Generate now would do with today's synced Voice Memos.</div>
          <table>
            <thead><tr><th>Action</th><th>Reason</th><th>Source</th></tr></thead>
            <tbody id="queueBody"></tbody>
          </table>
        </section>
        <section>
          <h2>Paths</h2>
          <div class="paths" id="paths"></div>
        </section>
      </div>
      <div class="stack">
        <section>
          <h2>Controls</h2>
          <div class="controls">
            <div class="control-row">
              <span class="control-label">Run today</span>
              <button class="button primary" id="runNow">Generate now</button>
            </div>
            <div class="control-row">
              <span class="control-label">Schedule</span>
              <input type="time" id="scheduleTime" value="03:00">
              <button class="button" id="setSchedule">Set schedule</button>
              <button class="button danger" id="disableCron">Disable cron</button>
            </div>
            <div class="control-row">
              <span class="control-label">Awake</span>
              <button class="button" id="awakeStart">Keep Mac awake</button>
              <button class="button" id="awakeStop">Stop awake mode</button>
              <span class="pill" id="awakeStatus">...</span>
            </div>
            <div class="control-row">
              <span class="control-label">Cleanup</span>
              <button class="button" id="cleanupTmp">Clean tmp</button>
              <button class="button" id="applyRetention">Apply retention</button>
              <span class="pill" id="tmpStatus">...</span>
            </div>
            <div class="control-row">
              <span class="control-label">Archive</span>
              <button class="button" id="openArchive">Open archive</button>
              <button class="button" id="openCleanupList">Open cleanup list</button>
              <span class="pill" id="cleanupStatus">...</span>
            </div>
            <div class="message" id="actionMessage"></div>
          </div>
        </section>
        <section>
          <h2>Operations</h2>
          <div class="paths" id="operations"></div>
        </section>
        <section>
          <h2>Process Snapshot</h2>
          <div id="processes"></div>
        </section>
        <section>
          <h2>Automation Log Tail</h2>
          <pre id="logTail">Loading...</pre>
        </section>
      </div>
    </div>
  </main>
  <script>
    const el = (id) => document.getElementById(id);
    const token = document.querySelector('meta[name="intake-dashboard-token"]').content;
    const fmt = (value) => value || "none";
    const plural = (count, label) => `${count} ${label}${count === 1 ? "" : "s"}`;
    const fmtDuration = (seconds) => {
      if (!seconds) return "0m";
      const total = Math.round(seconds);
      const hours = Math.floor(total / 3600);
      const minutes = Math.floor((total % 3600) / 60);
      const secs = total % 60;
      if (hours) return `${hours}h ${minutes}m`;
      if (minutes) return `${minutes}m ${secs}s`;
      return `${secs}s`;
    };
    const fmtChars = (chars) => chars >= 10000 ? `${Math.round(chars / 1000)}k chars` : `${chars} chars`;
    const fmtBytes = (bytes) => {
      if (!bytes) return "0 B";
      const units = ["B", "KB", "MB", "GB", "TB"];
      let value = bytes;
      let index = 0;
      while (value >= 1024 && index < units.length - 1) {
        value = value / 1024;
        index += 1;
      }
      return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[index]}`;
    };
    const clear = (node) => node.replaceChildren();
    const textNode = (tag, value, className = "") => {
      const node = document.createElement(tag);
      if (className) node.className = className;
      node.textContent = value;
      return node;
    };
    const codeNode = (value) => textNode("code", value);
    const cell = (value, tag = "td") => textNode(tag, value);
    const statusNode = (ok, value) => {
      const node = document.createElement("span");
      node.className = `status ${ok ? "ok" : "bad"}`;
      node.appendChild(textNode("span", "", "dot"));
      node.appendChild(document.createTextNode(value));
      return node;
    };
    const pill = (value) => textNode("span", value, "pill");
    const appendRow = (tbody, cells) => {
      const tr = document.createElement("tr");
      for (const item of cells) tr.appendChild(item);
      tbody.appendChild(tr);
    };
    async function postAction(path, body = {}) {
      const options = {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Intake-Dashboard-Token": token,
        },
        body: JSON.stringify(body),
      };
      const response = await fetch(path, options);
      const payload = await response.json();
      el("actionMessage").textContent = payload.ok ? "Action completed." : `Action failed: ${payload.error}`;
      await loadStatus();
      return payload;
    }
    async function loadStatus() {
      const response = await fetch("/api/status", { cache: "no-store" });
      const data = await response.json();
      const launchdActive = data.launchd && data.launchd.loaded;
      const launchdInstalled = data.launchd && data.launchd.installed;
      const cronActive = data.cron && data.cron.active;
      if (launchdActive) {
        el("cronValue").replaceChildren(statusNode(true, "LaunchAgent"));
        el("cronDetail").textContent = "03:00 processing, 08:00 email, wake catch-up enabled.";
      } else if (launchdInstalled) {
        el("cronValue").replaceChildren(statusNode(false, "LaunchAgent issue"));
        el("cronDetail").textContent = data.launchd.error || "LaunchAgent plist exists but is not loaded.";
      } else if (cronActive) {
        el("cronValue").replaceChildren(statusNode(false, "Legacy cron"));
        el("cronDetail").textContent = `Legacy cron at ${data.cron.schedule_time || "unknown"}; sleep can skip runs.`;
      } else {
        el("cronValue").replaceChildren(statusNode(false, "Not installed"));
        el("cronDetail").textContent = "No automation is installed.";
      }
      if (data.cron.schedule_time) el("scheduleTime").value = data.cron.schedule_time;
      el("lastRunValue").textContent = data.runtime.running ? "Running" : data.log.summary.status;
      el("lastRunDetail").textContent = data.log.summary.last_marker || data.log.latest_update || "No run log yet";
      el("audioValue").textContent = `${data.totals.audio_count}`;
      el("audioDetail").textContent = `${fmtDuration(data.totals.audio_duration_seconds)} across ${plural(data.totals.days, "day")}`;
      el("archiveValue").textContent = data.archive.exists ? `${data.archive.verified_days}` : "Missing";
      el("archiveDetail").textContent = data.archive.exists ? `${fmtBytes(data.archive.total_bytes)} verified, hot ${data.archive.hot_days}d, cloud ${data.archive.cloud_days}d` : "Archive root unavailable.";
      el("textValue").textContent = fmtChars(data.totals.total_text_chars);
      el("textDetail").textContent = `${data.totals.transcript_rows} transcript row(s), ${fmtChars(data.totals.generated_text_chars)} reports`;
      const counts = data.source.sync_preview.counts;
      el("syncValue").textContent = data.source.sync_preview.ok ? `${counts.copy + counts.convert} new` : "Blocked";
      el("syncDetail").textContent = data.source.sync_preview.ok ? `copy ${counts.copy}, convert ${counts.convert}, skip ${counts.skip}` : data.source.sync_preview.error;
      const daysBody = el("daysBody");
      clear(daysBody);
      if (data.days.length) {
        for (const day of data.days) {
          const dayCell = document.createElement("td");
          dayCell.appendChild(textNode("strong", day.day));
          const reportCell = document.createElement("td");
          if (day.daily_md_exists) reportCell.appendChild(document.createTextNode("Markdown "));
          if (day.daily_html_exists) {
            const link = document.createElement("a");
            link.href = `/reports/${encodeURIComponent(day.day)}/daily.html`;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = "HTML";
            reportCell.appendChild(link);
          }
          appendRow(daysBody, [
            dayCell,
            cell(String(day.audio_count)),
            cell(day.audio_duration_seconds ? fmtDuration(day.audio_duration_seconds) : "unknown"),
            cell(day.transcript.exists ? `${day.transcript.non_empty_rows}/${day.transcript.rows} rows, ${fmtChars(day.transcript.content_chars)}` : "missing"),
            cell(fmtChars(day.generated_text.total_chars)),
            reportCell,
            cell(fmt(day.latest_update)),
          ]);
        }
      } else {
        const empty = cell("No processed data yet.");
        empty.colSpan = 7;
        appendRow(daysBody, [empty]);
      }
      const queueBody = el("queueBody");
      clear(queueBody);
      if (data.source.sync_preview.items.length) {
        for (const item of data.source.sync_preview.items) {
          const actionCell = document.createElement("td");
          actionCell.appendChild(pill(item.action));
          const sourceCell = document.createElement("td");
          sourceCell.appendChild(codeNode(item.source.split("/").pop() || item.source));
          appendRow(queueBody, [actionCell, cell(item.reason), sourceCell]);
        }
      } else {
        const empty = cell("No Voice Memos found for today.");
        empty.colSpan = 3;
        appendRow(queueBody, [empty]);
      }
      const renderPairs = (target, pairs) => {
        clear(target);
        for (const [key, value] of pairs) {
          const row = textNode("div", "", "path-row");
          row.appendChild(textNode("span", key));
          row.appendChild(codeNode(value));
          target.appendChild(row);
        }
      };
      renderPairs(el("paths"), Object.entries(data.paths));
      renderPairs(el("operations"), [
        ["runtime", data.runtime.running ? "running" : "idle"],
        ["last_error", data.log.summary.last_error || "none"],
        ["launchd", data.launchd.loaded ? "loaded" : (data.launchd.installed ? "installed, not loaded" : "not installed")],
        ["scheduler_state", data.scheduler.state_exists ? `updated ${data.scheduler.updated_at || "unknown"}` : "missing"],
        ["awake", data.awake.active ? `on, pid ${data.awake.pid}` : "off"],
        ["archive", data.archive.exists ? `${data.archive.verified_days} verified days` : "missing"],
        ["cleanup_candidates", data.archive.cleanup_candidates.exists ? `${data.archive.cleanup_candidates.count} source files listed` : "none"],
        ["tmp", `${data.tmp.entries} entries, ${data.tmp.bytes} bytes`],
      ]);
      const processBox = el("processes");
      clear(processBox);
      if (data.runtime.processes.length) {
        for (const proc of data.runtime.processes) {
          processBox.appendChild(pill(`${proc.pid} ${proc.command}`));
          processBox.appendChild(document.createTextNode(" "));
        }
      } else {
        processBox.appendChild(pill("Idle: no intake, AI postprocess, or MLX process is currently running."));
      }
      el("awakeStatus").textContent = data.awake.active ? `Awake on, pid ${data.awake.pid}` : "Awake off";
      el("tmpStatus").textContent = `${data.tmp.entries} tmp entries`;
      el("cleanupStatus").textContent = data.archive.cleanup_candidates.exists ? `${data.archive.cleanup_candidates.count} Voice Memos candidates` : "No cleanup list";
      el("logTail").textContent = data.log.tail.length ? data.log.tail.join("\\n") : "No automation log exists yet. It will appear after the first scheduled run.";
    }
    el("refresh").addEventListener("click", loadStatus);
    el("runNow").addEventListener("click", () => postAction("/api/run-now"));
    el("setSchedule").addEventListener("click", () => postAction("/api/cron/schedule", { time: el("scheduleTime").value }));
    el("disableCron").addEventListener("click", () => postAction("/api/cron/disable"));
    el("awakeStart").addEventListener("click", () => postAction("/api/awake/start"));
    el("awakeStop").addEventListener("click", () => postAction("/api/awake/stop"));
    el("cleanupTmp").addEventListener("click", () => postAction("/api/tmp/cleanup"));
    el("applyRetention").addEventListener("click", () => postAction("/api/retention/apply"));
    el("openArchive").addEventListener("click", () => postAction("/api/archive/open"));
    el("openCleanupList").addEventListener("click", () => postAction("/api/cleanup-list/open"));
    loadStatus();
    setInterval(loadStatus, 15000);
  </script>
</body>
</html>
"""
