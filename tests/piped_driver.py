"""Run the real CLI in a subprocess against a fake Zoho, logging every write it attempts.

usage: python piped_driver.py <writes.log> <cli args...>      (stdin is whatever the test pipes in)
"""

import sys
from pathlib import Path

import httpx
import respx
from fake_zoho import ACCOUNTS, token_body

from copilot import cli
from copilot.demo.fakezoho import API, FakeOrg


def main() -> int:
    log, args = Path(sys.argv[1]), sys.argv[2:]
    fake = FakeOrg()
    fake.org_functions["count_hot"] = "fn-1"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            with log.open("a", encoding="utf-8") as f:
                f.write(f"{request.method} {request.url.path}\n")
            ok = {"code": "SUCCESS", "status": "success", "details": {"id": "1"}}
            if "/functions" in request.url.path:
                done = {"code": "success", "details": {"output": '{"status":"ok"}'}}
                return httpx.Response(200, json={"functions": [ok], **done})
            if request.method in ("PUT", "DELETE"):
                return httpx.Response(200, json={"data": [ok]})
        return fake.handle(request)

    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json=token_body())
        router.route(url__startswith=API).mock(side_effect=handle)
        return cli.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
