"""Skip a run started by GitHub's own schedule when the Cloudflare starter already ran recently (2026-12-17).

The starter Worker starts this workflow at :07 and :37 (workflow_dispatch). GitHub's schedule stays as a
backup, but it fires late (e.g. :41, :49, :58), so most hours ran three times, and every run writes to KV
(free plan: 1,000 writes a day). A scheduled run now goes ahead only if no starter run began in the last
25 minutes, i.e. the starter missed. Started any other way it always runs. Writes skip=true|false to
GITHUB_OUTPUT. Uses the workflow's own GITHUB_TOKEN (permissions: actions read).
"""
import datetime, json, os, urllib.request

WINDOW_MIN = 25


def recent_dispatch():
    repo = os.environ["GITHUB_REPOSITORY"]
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=WINDOW_MIN)).strftime("%Y-%m-%dT%H:%M:%SZ")
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/prices.yml/runs?event=workflow_dispatch&created=%3E%3D{since}&per_page=5",
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"})
    runs = json.load(urllib.request.urlopen(req, timeout=30)).get("workflow_runs") or []
    return [r for r in runs if r.get("conclusion") in (None, "success")]  # running, queued or done fine


def main():
    skip = False
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        try:
            runs = recent_dispatch()
            skip = bool(runs)
            print(f"scheduled run: {len(runs)} starter run(s) in the last {WINDOW_MIN} min -> {'skip' if skip else 'run'}")
        except Exception as e:  # can't tell: run, as before
            print(f"scheduled run: couldn't list runs ({type(e).__name__}) -> run")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write(f"skip={'true' if skip else 'false'}\n")


if __name__ == "__main__":
    main()
