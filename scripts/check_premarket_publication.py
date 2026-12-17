"""Only republish a changed report or a not-yet-live pre-open record.

This is one bounded read of the public static JSON, NOT a market API poll.
A locally persisted record that exists before opening must not wait for a
longer dashboard workflow to publish it.
"""
import datetime as dt
import json
import os
import time
import urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PUBLIC="https://volkone.github.io/global-risk-radar/taiwan_premarket_status.json"


def needed(report, changed, now, fetch):
    if changed:
        return True
    latest=report.get("latest") or {}
    if (latest.get("date")!=report.get("target_session")
            or latest.get("status") not in ("alert","clear")):
        return False
    if now>=dt.datetime.fromisoformat(latest["target_open_taipei"]):
        return False
    try:
        published=fetch()
        return published.get("latest")!=latest
    except (OSError,ValueError,TypeError,KeyError):
        return True


def public():
    with urllib.request.urlopen(PUBLIC+"?check="+str(time.time_ns()),timeout=8) as response:
        return json.load(response)


def main():
    report=json.loads((ROOT/"docs/taiwan_premarket_status.json").read_bytes())
    value=(os.getenv("GITHUB_EVENT_NAME")=="push" or
           needed(report,os.getenv("PREMARKET_CHANGED")=="true",dt.datetime.now(dt.timezone.utc),public))
    print("PREMARKET_PUBLICATION", "publish" if value else "skip",flush=True)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"],"a") as f: f.write("needed="+str(value).lower()+"\n")


if __name__=="__main__":
    main()
