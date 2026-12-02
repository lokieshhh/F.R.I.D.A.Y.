import { WebSocket } from "ws";

const WS_URL = process.env.FRIDAY_WS_URL || "ws://127.0.0.1:8765";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const ws = new WebSocket(WS_URL);

ws.on("open", async () => {
  console.log("Connected to", WS_URL);

  for (let i = 0; i < 16; i += 1) {
    const vol = Number((0.2 + 0.6 * Math.abs(Math.sin(i * 0.45))).toFixed(2));
    ws.send(JSON.stringify({ state: "listening", volume: vol, text: "Listening" }));
    await sleep(140);
  }

  ws.send(JSON.stringify({ state: "thinking", text: "Thinking" }));
  await sleep(2200);

  ws.send(JSON.stringify({ state: "speaking", text: "Right away, Sir." }));
  await sleep(2400);

  ws.send(JSON.stringify({ state: "idle" }));
  await sleep(400);
  ws.close();
});

ws.on("error", (err) => {
  console.error("WebSocket error:", err.message);
  process.exit(1);
});
