#!/usr/bin/env python3
"""Powerwall night-charge helper.

Sets the Powerwall backup reserve to 100% during the Octopus cheap-rate
window (so the batteries fill from the grid) and back to a low reserve in
the morning. Uses Tesla's official Fleet API. Standard library only.

Commands:
  register            one-off: register this website with Tesla
  authorise CODE      one-off: swap the code from the Tesla login for tokens
  run [auto|night|day]  set the reserve (auto picks from UK local time)
  wait                if a switch time is near, sleep until exactly then

Secrets (from GitHub Actions): TESLA_CLIENT_ID, TESLA_CLIENT_SECRET.
The rotating Tesla login token is kept encrypted in state/token.enc,
locked with the client secret.
"""
import json
import os
import subprocess
import sys
import time as clock
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# ---- settings -------------------------------------------------------------
NIGHT_START = time(23, 30)   # cheap rate starts (UK time)
NIGHT_END = time(5, 28)      # switch back just before cheap rate ends at 05:30 (UK time)
MAX_WAIT_MINUTES = 120       # a run this close to the next switch waits for it
NIGHT_RESERVE = 100          # % during the cheap rate
DAY_RESERVE = 5              # % the rest of the day
DOMAIN = "jpmymy.github.io"
REDIRECT_URI = f"https://{DOMAIN}/callback.html"
# ---------------------------------------------------------------------------

AUTH_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
API = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
SCOPES = "openid offline_access energy_device_data energy_cmds"
TZ = ZoneInfo("Europe/London")
TOKEN_FILE = Path(__file__).resolve().parent.parent / "state" / "token.enc"


def env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Missing secret {name}. Add it under Settings > Secrets and variables > Actions.")
    return value


def http(method, url, data=None, token=None, form=False):
    headers = {"Accept": "application/json"}
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        sys.exit(f"Tesla said no ({e.code}) for {url}: {detail}")


# ---- encrypted token store -------------------------------------------------
def save_refresh_token(refresh_token):
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt",
         "-a", "-A", "-pass", "env:TESLA_CLIENT_SECRET", "-out", str(TOKEN_FILE)],
        input=refresh_token.encode(), check=True)


def load_refresh_token():
    if not TOKEN_FILE.exists():
        sys.exit("Not connected to Tesla yet. Run the 'Connect to Tesla' step first.")
    out = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
         "-a", "-A", "-pass", "env:TESLA_CLIENT_SECRET", "-in", str(TOKEN_FILE)],
        capture_output=True, check=True)
    return out.stdout.decode().strip()


# ---- commands --------------------------------------------------------------
def register():
    tok = http("POST", AUTH_URL, form=True, data={
        "grant_type": "client_credentials",
        "client_id": env("TESLA_CLIENT_ID"),
        "client_secret": env("TESLA_CLIENT_SECRET"),
        "scope": "openid energy_device_data energy_cmds",
        "audience": API,
    })["access_token"]
    result = http("POST", f"{API}/api/1/partner_accounts", data={"domain": DOMAIN}, token=tok)
    print("Registered with Tesla:", json.dumps(result.get("response", result))[:300])


def authorise(code):
    code = code.strip()
    if code.startswith("http"):
        code = urllib.parse.parse_qs(urllib.parse.urlparse(code).query).get("code", [""])[0]
    print(f"::add-mask::{code}")
    tokens = http("POST", AUTH_URL, form=True, data={
        "grant_type": "authorization_code",
        "client_id": env("TESLA_CLIENT_ID"),
        "client_secret": env("TESLA_CLIENT_SECRET"),
        "code": code,
        "audience": API,
        "redirect_uri": REDIRECT_URI,
    })
    save_refresh_token(tokens["refresh_token"])
    site_id = find_site(tokens["access_token"])
    print(f"Connected. Found your Powerwall site ({site_id}).")


def access_token():
    tokens = http("POST", AUTH_URL, form=True, data={
        "grant_type": "refresh_token",
        "client_id": env("TESLA_CLIENT_ID"),
        "refresh_token": load_refresh_token(),
    })
    save_refresh_token(tokens["refresh_token"])  # Tesla refresh tokens are single use
    return tokens["access_token"]


def find_site(tok):
    products = http("GET", f"{API}/api/1/products", token=tok).get("response", [])
    sites = [p for p in products if "energy_site_id" in p]
    if not sites:
        sys.exit("No Powerwall found on this Tesla account.")
    return sites[0]["energy_site_id"]


def wanted_mode(now=None):
    t = (now or datetime.now(TZ)).time()
    return "night" if (t >= NIGHT_START or t < NIGHT_END) else "day"


def seconds_to_next_switch(now=None):
    now = now or datetime.now(TZ)
    gaps = []
    for day in (0, 1):
        for t in (NIGHT_START, NIGHT_END):
            at = datetime.combine(now.date() + timedelta(days=day), t, tzinfo=TZ)
            gaps.append((at.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds())
    return min(g for g in gaps if g > 0)


def wait():
    gap = seconds_to_next_switch()
    waited = gap <= MAX_WAIT_MINUTES * 60
    if waited:
        print(f"Waiting {gap / 60:.0f} minutes for the next switch.", flush=True)
        clock.sleep(gap + 2)
    else:
        print(f"Next switch is {gap / 3600:.1f} hours away. Not waiting.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"waited={'true' if waited else 'false'}\n")


def run_with_retries(mode="auto", tries=4):
    for attempt in range(1, tries + 1):
        try:
            return run(mode)
        except (SystemExit, OSError) as e:
            if attempt == tries:
                raise
            print(f"Attempt {attempt} failed ({e}). Trying again in 20 seconds.", flush=True)
            clock.sleep(20)


def run(mode="auto"):
    if mode == "auto":
        mode = wanted_mode()
    target = NIGHT_RESERVE if mode == "night" else DAY_RESERVE
    tok = access_token()
    site = find_site(tok)
    info = http("GET", f"{API}/api/1/energy_sites/{site}/site_info", token=tok).get("response", {})
    current = info.get("backup_reserve_percent")
    now = datetime.now(TZ).strftime("%H:%M")
    if current == target:
        print(f"{now} UK: reserve already {target}% ({mode}). Nothing to do.")
        return
    http("POST", f"{API}/api/1/energy_sites/{site}/backup",
         data={"backup_reserve_percent": target}, token=tok)
    print(f"{now} UK: reserve changed {current}% -> {target}% ({mode}).")


if __name__ == "__main__":
    args = sys.argv[1:] or ["run"]
    if args[0] == "register":
        register()
    elif args[0] == "authorise":
        authorise(args[1] if len(args) > 1 else "")
    elif args[0] == "run":
        run_with_retries(args[1] if len(args) > 1 else "auto")
    elif args[0] == "wait":
        wait()
    else:
        sys.exit(__doc__)
