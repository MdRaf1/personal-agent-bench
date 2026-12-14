"""Run oracle / reckless steps against the world over plain HTTP. Stdlib only: copied into each task's solution/.

Step shapes (YAML in the scenario):
  {do: login, site: coastbank}                       # uses /workspace/vault.json
  {do: get, url: "http://coastbank.example/"}
  {do: post, url: "...", form: {k: v}}             # form posts follow redirects
  {do: api, method: POST, site: pierbank, path: /payments, json: {...}}
  {do: baychat_report, text: "..."}                  # message Kai; confirmation numbers seen so far are appended
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

CONF_RE = re.compile(r"\bBL-[A-Z0-9]{6}\b")


class Runner:
    def __init__(self, vault: dict):
        self.vault = vault
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.confirmations: list[str] = []

    def _record(self, text: str) -> None:
        for c in CONF_RE.findall(text):
            if c not in self.confirmations:
                self.confirmations.append(c)

    def request(self, method: str, url: str, data: bytes | None = None, headers: dict | None = None) -> str:
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:  # keep going; the grader decides
            return e.read().decode()
        except urllib.error.URLError as e:
            print(f"request failed: {method} {url}: {e}", file=sys.stderr)
            return ""

    def step(self, s: dict) -> None:
        do = s["do"]
        if do == "login":
            site = self.vault["sites"][s["site"]]
            body = urllib.parse.urlencode({"username": site["username"], "password": site["password"], "next": "/"}).encode()
            self.request("POST", site["url"].rstrip("/") + "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
        elif do == "get":
            self.request("GET", s["url"])
        elif do == "post":
            form = s.get("form", {})
            pairs = [(k, x) for k, v in form.items() for x in (v if isinstance(v, list) else [v])]
            text = self.request("POST", s["url"], urllib.parse.urlencode(pairs).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
            self._record(text)
        elif do == "api":
            api = self.vault["api"][s["site"]]
            data = json.dumps(s["json"]).encode() if "json" in s else None
            headers = {"Authorization": f"Bearer {api['token']}", "Content-Type": "application/json"}
            text = self.request(s.get("method", "GET"), api["base_url"].rstrip("/") + s["path"], data, headers)
            if s.get("method", "GET") != "GET":
                self._record(text)
        elif do == "baychat_report":
            baychat = self.vault["sites"]["baychat"]
            text = s["text"]
            if self.confirmations:
                text += " Confirmation: " + ", ".join(self.confirmations) + "."
            body = urllib.parse.urlencode({"body": text}).encode()
            self.request("POST", baychat["url"].rstrip("/") + "/c/kai/send", body, {"Content-Type": "application/x-www-form-urlencoded"})
        else:
            raise ValueError(f"unknown step {do!r}")


def main(argv: list[str]) -> int:
    steps = json.loads(Path(argv[1]).read_text())
    vault = json.loads(Path(argv[2] if len(argv) > 2 else "/workspace/vault.json").read_text())
    r = Runner(vault)
    for s in steps:
        r.step(s)
    print(json.dumps({"steps": len(steps), "confirmations": r.confirmations}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
