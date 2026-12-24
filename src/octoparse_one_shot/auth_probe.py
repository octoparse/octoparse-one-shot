"""Check the authorization route from a separate process without fetching its body."""

from http.client import HTTPConnection, HTTPException
import json
import re
import sys


def reachable(port: int, path: str) -> bool:
    if not 1 <= port <= 65535 or not re.fullmatch(r"/connect/[0-9a-f]{48}", path):
        return False
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("HEAD", path)
        response = connection.getresponse()
        return response.status == 200 and response.getheader("X-Octoparse-Setup") == "1"
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


if __name__ == "__main__":
    port, path = json.loads(sys.stdin.readline(256))
    sys.exit(0 if reachable(port, path) else 1)
