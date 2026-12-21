// Shows Al-Maktaba ingestion swarm status in the omp status line.
// Install/copy to ~/.omp/agent/extensions/maktaba-swarm.js.
import fs from "node:fs";

const STATS_FILE = "/data/maktaba/queue-stats.json";

function readSummary() {
  try {
    const s = JSON.parse(fs.readFileSync(STATS_FILE, "utf8"));
    const c = s.counts || {};
    const w = s.workers || {};
    const q = Number(c.queued || 0);
    const done = Number(c.done || 0);
    const skip = Number(c.skipped || 0);
    const active = Number(w.active || 0);
    const working = Number(w.working || 0);
    return `swarm: ${q} queued · ${working}/${active} workers · ${done} done · ${skip} skipped`;
  } catch {
    return "swarm: unavailable";
  }
}

export default function maktabaSwarm(pi) {
  let timer = null;
  let timerCtx = null;

  const update = (ctx) => {
    if (!ctx || !ctx.ui || typeof ctx.ui.setStatus !== "function") return;
    try {
      ctx.ui.setStatus("maktaba-swarm", readSummary());
    } catch {
      ctx.ui.setStatus("maktaba-swarm", "swarm: ?");
    }
  };

  pi.setLabel("Maktaba ingest swarm");

  pi.on("session_start", async (_event, ctx) => {
    if (ctx.agent && ctx.agent.kind === "sub") return;
    if (timer && timerCtx && typeof timerCtx.clearTimer === "function") {
      try { timerCtx.clearTimer(timer); } catch { /* ignore */ }
    }
    timer = null;
    timerCtx = null;
    update(ctx);
    if (typeof ctx.setInterval === "function") {
      timerCtx = ctx;
      timer = ctx.setInterval(() => update(timerCtx), 15000);
    }
  });

  pi.on("session_shutdown", async () => {
    if (timer && timerCtx && typeof timerCtx.clearTimer === "function") {
      try { timerCtx.clearTimer(timer); } catch { /* ignore */ }
    }
    timer = null;
    timerCtx = null;
  });
}
