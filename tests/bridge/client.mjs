// Exercise the JS client built from the same floating checkout as the Rust host.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const upstream = resolve(process.argv[2], "js/packages");
const { Context } = await import(pathToFileURL(resolve(upstream, "core/lib/index.js")));
const { Bridge } = await import(pathToFileURL(resolve(upstream, "bridge/lib/index.js")));
const host = spawn(process.argv[3], ["-m", "tests.bridge.stdio_host"], { stdio: ["pipe", "pipe", "inherit"] });
const closed = once(host, "close");
const pending = new Map();
let id = 0;
let onMessage;
createInterface({ input: host.stdout }).on("line", (line) => {
  const reply = JSON.parse(line);
  if ("message" in reply) return onMessage(reply.message);
  const call = pending.get(reply.id);
  pending.delete(reply.id);
  if (reply.error) call.reject(reply.error);
  else call.resolve(reply.ok);
});
function request(request) {
  const key = ++id;
  return new Promise((resolve, reject) => {
    pending.set(key, { resolve, reject });
    host.stdin.write(JSON.stringify({ id: key, request }) + "\n");
  });
}
const transport = {
  open(frame, listener) { onMessage = listener; return request(frame); },
  request,
};
async function until(attempt) {
  const end = Date.now() + 10000;
  while (true) {
    const result = await attempt();
    if (result) return result;
    if (Date.now() > end) throw Error("bridge condition timed out");
    await delay(10);
  }
}
const root = new Context();
try {
  root.plugin(Bridge, { transport, timeout: 2000 });
  const echo = await until(() => root.live("host.echo"));
  assert.deepEqual(await echo.call("echo", { answer: 42 }), { answer: 42 });
  await assert.rejects(echo.call("unknown"), (error) => error.type === "invalid");
  root.inject(["bridge"], (ctx) => {
    ctx.get("bridge").provide("client.prompt", { methods: { ask: (arg) => "answer " + arg } });
  });
  const answer = await until(() => echo.call("ask", "42").catch((err) => {
    if (err.type !== "unavailable") throw err;
  }));
  assert.equal(answer, "answer 42");
} finally {
  await root.fiber.dispose();
  await until(() => pending.size === 0);
  host.stdin.end();
  assert.equal((await closed)[0], 0);
}
