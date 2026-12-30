"""Local development only: serves the sponsored model names from an OpenRouter account.

The kit accepts any OpenAI-compatible proxy that serves the google-cloud model names (docs/models.md in
google-research/ple). This one forwards Chat Completions and nothing else. It is not part of the submitted harness.

  MODEL_PROXY_KEY=... OPENROUTER_API_KEY=... python scripts/openrouter_proxy.py    # port 4000
"""

import hmac
import json
import os
import ssl
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = {
    "gemini-4-argon": "google/gemini-4-argon", "gemini-4-carbon": "google/gemini-4-carbon",
    "gemini-4-neon": "google/gemini-4-neon", "gemini-4-hydrogen": "google/gemini-4-hydrogen",
    "gemini-helium": "google/gemini-helium", "gemini-3.8-flash": "google/gemini-3.8-flash",
    "gemini-3.1-pro-preview": "google/gemini-3.1-pro-preview", "claude-opus-5-5": "anthropic/claude-opus-5.5",
    "gpt-oss-120b": "openai/gpt-oss-120b", "glm-5.2": "z-ai/glm-5.2",
    "gemma-4-26b": os.environ.get("GEMMA_ROUTE", "google/gemma-4-26b-a4b-it"),
    "llama-4-maverick": "meta-llama/llama-4-maverick",
}
KEY = os.environ["MODEL_PROXY_KEY"]
UPSTREAM = "https://openrouter.ai/api/v1/chat/completions"


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  def answer(self, status, body, kind="application/json"):
    self.send_response(status)
    self.send_header("Content-Type", kind)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def fail(self, status, message):
    self.answer(status, json.dumps({"error": {"message": message}}).encode())

  def do_POST(self):  # pylint: disable=invalid-name
    raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
    if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {KEY}".encode()):
      return self.fail(401, "wrong proxy key")
    if self.path not in ("/v1/chat/completions", "/chat/completions"):
      return self.fail(400, "only Chat Completions is served")
    try:
      body = json.loads(raw)
      name = body["model"].removesuffix("-judge")
      body["model"] = MODELS[name]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
      return self.fail(400, f"bad request or unknown model: {exc}")
    if body.get("web_search_options") or any(t.get("type") != "function" for t in body.get("tools") or []):
      return self.fail(400, "provider-hosted tools are not allowed")
    # OpenRouter reads max_tokens
    if "max_completion_tokens" in body:
      body["max_tokens"] = body.pop("max_completion_tokens")
    request = urllib.request.Request(UPSTREAM, json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": f"Bearer {os.environ.get('OPENROUTER_API_KEY', 'none')}"})
    try:
      with urllib.request.urlopen(request, timeout=1800, context=ssl.create_default_context()) as reply:
        kind = reply.headers.get("Content-Type", "application/json")
        if "event-stream" not in kind:
          return self.answer(reply.status, reply.read(), kind)
        self.send_response(reply.status)
        self.send_header("Content-Type", kind)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        while chunk := reply.read1(65536):
          self.wfile.write(chunk)
          self.wfile.flush()
    except urllib.error.HTTPError as exc:
      self.answer(exc.code, exc.read())
    except (urllib.error.URLError, OSError) as exc:
      if not self.close_connection:
        self.fail(502, f"upstream: {exc}")


if __name__ == "__main__":
  ThreadingHTTPServer((os.environ.get("MODEL_PROXY_HOST", "0.0.0.0"),
                       int(os.environ.get("MODEL_PROXY_PORT", "4000"))), Handler).serve_forever()
