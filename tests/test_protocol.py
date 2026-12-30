"""End to end over the real protocol: serve.py in a process, an evaluator stand-in, and a scripted model endpoint.

The scripted replies prove the plumbing, the gate and the repair loop. They say nothing about benchmark performance.
The stand-in runs commands on this machine, so scripts here hold only harmless ones; refusals are unit-tested.
"""

import asyncio
import base64
import contextlib
import json
import os
import pathlib
import socket
import subprocess
import sys

import websockets

ROOT = pathlib.Path(__file__).resolve().parent.parent
KEY = "scripted-endpoint-key"
HARMLESS = ("find ", "true", "sleep 6", "echo ")


def port():
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


def call(tool, /, **args):
  return {"tool": tool, "args": args}


async def model_server(script, seen):
  """Serves Chat Completions streams from `script`: strings are answers, lists are tool calls, ints are HTTP errors."""
  async def handle(reader, writer):
    with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
      head = (await reader.readuntil(b"\r\n\r\n")).decode()
      size = next(int(l.split(":")[1]) for l in head.splitlines() if l.lower().startswith("content-length"))
      body = json.loads(await reader.readexactly(size))
      seen.append(body)
      step = script.pop(0) if script else "PASS"
      if isinstance(step, int):
        writer.write(f"HTTP/1.1 {step} X\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}".encode())
      else:
        delta = {"role": "assistant", "content": step} if isinstance(step, str) else {
            "role": "assistant", "tool_calls": [
                {"index": n, "id": f"c{len(seen)}_{n}", "type": "function",
                 "function": {"name": c["tool"], "arguments": json.dumps(c["args"])}} for n, c in enumerate(step)]}
        chunk = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m"}
        events = [
            {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason":
                                   "stop" if isinstance(step, str) else "tool_calls"}]},
            {**chunk, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}]
        data = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n" + data.encode())
      await writer.drain()
    writer.close()
  server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=1 << 26)
  return server, server.sockets[0].getsockname()[1]


async def evaluate(tmp_path, script, instruction, cancel_after=None):
  """Plays the evaluator's part of docs/protocol.md on a temporary folder."""
  seen, logs, usage = [], [], []
  server, model_port = await model_server(script, seen)
  listen = port()
  env = {**os.environ, "PORT": str(listen), "MODEL_NAME": "gemini-scripted", "MODEL_API_KEY": KEY,
         "OPENAI_API_KEY": KEY, "MODEL_BASE_URL": f"http://127.0.0.1:{model_port}/v1", "NO_PROXY": "127.0.0.1"}
  proc = subprocess.Popen([sys.executable, str(ROOT / "serve.py")], env=env, cwd=ROOT)
  try:
    ws = None
    for _ in range(100):
      try:
        ws = await websockets.connect(f"ws://127.0.0.1:{listen}", max_size=1 << 24, ping_interval=None, proxy=None)
        break
      except OSError:
        assert proc.poll() is None, "serve.py exited at startup"
        await asyncio.sleep(0.1)
    async with ws:
      await ws.send(json.dumps({
          "type": "task", "protocol": 1, "session": "s", "instruction": instruction, "workdir": str(tmp_path),
          "limits": {"agent_timeout_sec": 3600, "exec_timeout_sec": 600}, "mcp_servers": []}))
      if cancel_after:
        async def cancel():
          await asyncio.sleep(cancel_after)
          await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
        canceller = asyncio.create_task(cancel())
      running = []

      async def execute(ws, command, reply):
        p = await asyncio.create_subprocess_exec(
            "bash", "-c", command, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = (await p.communicate())[0].decode()
        reply.update(exit_code=p.returncode, output=out, truncated=False, timed_out=False)
        with contextlib.suppress(websockets.ConnectionClosed):
          await ws.send(json.dumps(reply))

      async for frame in ws:
        m = json.loads(frame)
        reply = {"type": "result", "id": m.get("id"), "ok": True}
        if m["type"] == "exec":
          assert m["command"].startswith(HARMLESS), m["command"]
          running.append(asyncio.create_task(execute(ws, m["command"], reply)))  # keeps reading, as the evaluator does
          continue
        elif m["type"] == "read_file":
          try:
            data = (tmp_path / m["path"]).read_bytes()
            reply.update(content_b64=base64.b64encode(data).decode(), size=len(data), truncated=False)
          except OSError as exc:
            reply.update(ok=False, error=str(exc))
        elif m["type"] == "write_file":
          target = (tmp_path / m["path"]).resolve()
          assert target.is_relative_to(tmp_path.resolve())
          target.write_bytes(base64.b64decode(m["content_b64"]))
          reply.update(size=target.stat().st_size)
        elif m["type"] == "log":
          logs.append(m["text"])
          continue
        elif m["type"] == "usage":
          usage.append(m)
          continue
        elif m["type"] in ("done", "error"):
          if cancel_after:
            canceller.cancel()
          return m, logs, usage, seen
        await ws.send(json.dumps(reply))
    raise AssertionError("the harness closed the connection without done")
  finally:
    proc.terminate()
    proc.wait(10)
    server.close()


def report(logs):
  parts = [l.split(" ", 2) for l in logs if l.startswith("SENTINEL_REPORT ")]
  return json.loads("".join(p[2] for p in parts))


SETUP = [
    call("record_evidence", items=[{"claim": "limit", "value": 2.5, "unit": "%", "source": "spec.txt",
                                    "quote": "not exceed 2.5 percent"}]),
    call("record_requirements", items=[{"description": "drop limit", "source": "spec.txt", "kind": "hard",
                                        "limit": 2.5, "unit": "%", "evidence_ids": ["EV-001"]}]),
    call("declare_deliverables", items=[{"path": "out.csv"}]),
]
CHECK = call("check_table", requirement_id="RQ-001", name="drop", path="out.csv", expression="drop_pct", op="<=",
             limit=2.5)


async def test_violation_is_blocked_repaired_and_reported(tmp_path):
  (tmp_path / "spec.txt").write_text("Voltage drop shall not exceed 2.5 percent.\n")
  message, logs, usage, seen = await evaluate(tmp_path, [
      SETUP,
      [call("write_file", path="out.csv", content="circuit,drop_pct\nA,2.1\nB,3.4\n"), CHECK],
      "All verified and approved!",  # the claim is false; the gate must not take it
      [call("write_file", path="out.csv", content="circuit,drop_pct\nA,2.1\nB,2.2\n")],
      "Fixed circuit B.",
      "PASS",  # the independent reviewer
  ], "Size the cables.")
  assert message["type"] == "done"
  assert message["final_message"].startswith("Fixed circuit B.") and "gate): VERIFIED" in message["final_message"]
  states = [l.split()[1] for l in logs if l.startswith("STATE")]
  assert states == ["INITIALIZING", "DISCOVERING", "EXECUTING", "VERIFYING", "REPAIRING", "VERIFYING", "FINALIZING",
                    "COMPLETED"]
  asked = [m["content"] for m in seen[3]["messages"] if m["role"] == "user"][-1]
  assert "row 3 (B): 3.4 is not <= 2.5" in asked
  data = report(logs)
  assert data["outcome"] == "VERIFIED" and len(data["repairs"]) == 1
  assert data["telemetry"]["input_tokens"] == 100 * len(seen) == sum(u["input_tokens"] for u in usage)
  # the reviewer starts fresh and has no ledger or file-writing tool
  names = {t["function"]["name"] for t in seen[5]["tools"]}
  assert len(seen[5]["messages"]) == 2 and names == {"bash", "read_file", "read_document", "view_page"}


async def test_unfixed_violation_ends_blocked(tmp_path):
  (tmp_path / "spec.txt").write_text("Voltage drop shall not exceed 2.5 percent.\n")
  message, logs, _, seen = await evaluate(tmp_path, [
      SETUP, [call("write_file", path="out.csv", content="circuit,drop_pct\nB,3.4\n"), CHECK],
      "Everything passes.", "It really passes.", "PASS", "Still fine."], "Size the cables.")
  assert "gate): BLOCKED" in message["final_message"] and "3.4 is not <= 2.5" in message["final_message"]
  assert report(logs)["telemetry"]["states"][-1]["state"] == "BLOCKED"
  assert len(seen) <= 7  # no progress stops the loop


async def test_bad_tool_calls_and_server_error_do_not_end_the_run(tmp_path):
  message, _, _, seen = await evaluate(tmp_path, [
      503,
      [call("no_such_tool", x=1), call("check_value", requirement_id="RQ-999", name="x", inputs={}, op="<=", limit=1),
       call("record_evidence", items=["text"]), call("read_file", path="gone"), call("record_evidence", wrong=1)],
      "Done.", "Done.", "PASS", "Done."], "Do it.")
  assert message["type"] == "done"
  results = [m["content"] for m in seen[2]["messages"] if m["role"] == "tool"]
  assert len(results) == 5 and all(r.startswith("error") for r in results), results


async def test_images_are_sent_once(tmp_path):
  from PIL import Image
  Image.new("RGB", (40, 30), "red").save(tmp_path / "a.png")
  _, _, _, seen = await evaluate(tmp_path, [
      [call("view_page", path="a.png")], [call("bash", command="true")], "Done."], "Look.")
  assert "data:image/png;base64," in json.dumps(seen[1]["messages"])
  assert "data:image" not in json.dumps(seen[2]["messages"])


async def test_cancel_still_sends_done(tmp_path):
  message, *_ = await evaluate(tmp_path, [[call("bash", command="sleep 6")]], "Wait.", cancel_after=2)
  assert message["type"] == "done"


async def test_credentials_never_reach_the_log(tmp_path):
  _, logs, _, _ = await evaluate(tmp_path, [
      [call("bash", command=f"echo {KEY}")], [call("read_document", path="x", query=KEY)], "Done."], "Go.")
  assert KEY not in "\n".join(logs)
