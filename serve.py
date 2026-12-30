"""PLE-Sentinel entry point: a WebSocket server speaking the official serve protocol."""

import taskbridge
from sentinel.agent import solve

if __name__ == "__main__":
  taskbridge.run(solve)
