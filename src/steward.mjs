// The steward: one short-lived process per ping, started by a branch shell when
// a command finishes (or stops at a question) while nobody is looking.
//
//   node steward.mjs done|waiting <branch-dir> <command-number>
//
// The facts (which command, exit status, duration) come from the shell. The
// model only adds a one-line note, and the ping goes out without it if the model
// is slow or unavailable. It has no tools: it can report, never act.
import net from "node:net";
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { color, stripAnsi } from "./box.mjs";
import { sockPath, daemonScript } from "./paths.mjs";

const NOTE_TIMEOUT_MS = Number(process.env.EH_STEWARD_TIMEOUT_MS || 10000);

const [kind, dir, seq] = process.argv.slice(2);
const read = (name) => {
  try {
    return fs.readFileSync(path.join(dir, name), "utf8").trimEnd();
  } catch {
    return "";
  }
};
// Everything shown comes from a command or a model: one line, no escapes.
const clean = (s, n = 160) => {
  const t = stripAnsi(String(s)).replace(/\s+/g, " ").trim();
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
};
const duration = (s) =>
  s >= 3600 ? `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m` : s >= 60 ? `${Math.floor(s / 60)}m${s % 60}s` : `${s}s`;

const n = process.env.EH_BR_N || "?";
const command = read(`${seq}.cmd`);
const output = read(`${seq}.out`).slice(-4000);
const [code, secs] = (read(`${seq}.status`) || "0 0").split(" ").map(Number);

function requestNote() {
  return new Promise((resolve) => {
    let conn;
    let spawned = false;
    let finished = false;
    const finish = (result) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      conn?.destroy();
      resolve(result);
    };
    const timer = setTimeout(() => finish({ note: "", error: "timed out" }), NOTE_TIMEOUT_MS);
    const connect = () => {
      if (finished) return;
      conn = net.connect(sockPath());
      conn.on("connect", () =>
        conn.write(
          JSON.stringify({
            type: "steward",
            term: process.env.EH_BR_PARENT,
            cwd: process.cwd(),
            command,
            status: code,
            output,
          }) + "\n"
        )
      );
      let buf = "";
      conn.on("data", (d) => {
        buf += d;
        const i = buf.indexOf("\n");
        if (i < 0) return;
        try {
          const reply = JSON.parse(buf.slice(0, i));
          finish({ note: reply.note || "", error: reply.error || "" });
        } catch {
          finish({ note: "", error: "unreadable reply" });
        }
      });
      conn.on("error", () => {
        if (!spawned) {
          spawned = true;
          spawn(process.execPath, [daemonScript], { detached: true, stdio: "ignore" }).unref();
        }
        setTimeout(connect, 500);
      });
    };
    connect();
  });
}

let head;
let note = "";
let noteError = "";
if (kind === "waiting") {
  head = `‖ branch ${n} is waiting for you: ${clean(command, 80)}`;
  note = clean(output);
} else {
  const mark = code === 0 ? "✓" : "✗";
  head = `${mark} branch ${n} ${code === 0 ? "done" : `failed (exit ${code})`} after ${duration(secs)}: ${clean(command, 80)}`;
  if (process.env.EH_STEWARD_AI !== "0") {
    const reply = await requestNote();
    note = clean(reply.note);
    if (!note) noteError = clean(reply.error || "empty reply", 70);
  }
  // No model answer: the last line the command printed is the next best thing.
  if (!note) note = clean(output.split("\n").filter((l) => l.trim()).at(-1) ?? "");
}

// Back in the branch while the note was being written: nothing left to say.
if (!fs.existsSync(path.join(dir, "unseen"))) process.exit(0);

if (process.env.EH_NOTIFY !== "0") {
  const markup = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const child = spawn("notify-send", ["-a", "e_harness", "--", head, markup(note)], { stdio: "ignore" });
  child.on("error", () => {});
}

const tint = kind === "waiting" ? color.yellow : code === 0 ? color.green : color.red;
const text = tint(head) + (note ? `\n  ${note}` : "") + (noteError ? `\n  ${color.dim(`(no agent note: ${noteError})`)}` : "") + `\n  ${color.dim(`\`ehb ${n}\` to look`)}`;
try {
  const file = path.join(dir, `ping-${seq}-${kind}`);
  fs.writeFileSync(file, text, { mode: 0o600 });
  // Non-blocking: if the parent terminal is gone there is no reader, and the
  // desktop notification above is the ping.
  const fd = fs.openSync(process.env.EH_BR_PING, fs.constants.O_WRONLY | fs.constants.O_NONBLOCK);
  fs.writeSync(fd, file + "\n");
  fs.closeSync(fd);
} catch (e) {
  console.error(`steward: no terminal to ping (${e.code ?? e.message})`);
}
