#!/usr/bin/env python3
"""The app's version number. Every change to the app gets a new one, however small.

  python3 .github/scripts/app_version.py 3.3.1 "What changed, in plain words" ["Another change"]
      writes the version into app.js, style.css, index.html and version.json, with the "What's new" notes
  python3 .github/scripts/app_version.py --check [BASE]
      fails if the four files disagree, or if the app changed since commit BASE without a new version
"""
import json
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs"
MARKS = {
    "app.js": r"(APP_VERSION = ')([\d.]+)(')",
    "style.css": r"(app-version: )([\d.]+)( )",
    "index.html": r'(name="app-version" content=")([\d.]+)(")',
}
WATCHED = [*MARKS, "sw.js", "manifest.webmanifest"]


def key(v):
    return tuple(int(x) for x in v.split("."))


def check(base):
    info = json.loads((DOCS / "version.json").read_text())
    seen = {f: re.search(rx, (DOCS / f).read_text())[2] for f, rx in MARKS.items()}
    seen["version.json"] = info["app"]
    seen["version.json log"] = info["log"][0]["v"]
    if len(set(seen.values())) != 1:
        sys.exit(f"Version numbers disagree: {seen}")
    if base:
        git = ["git", "-C", str(DOCS.parent)]
        changed = subprocess.run([*git, "diff", "--name-only", base, "HEAD", "--", *(f"docs/{f}" for f in WATCHED)],
                                 capture_output=True, text=True, check=True).stdout.split()
        old = json.loads(subprocess.run([*git, "show", f"{base}:docs/version.json"], capture_output=True, text=True, check=True).stdout)
        if changed and key(info["app"]) <= key(old.get("app", "0.0.0")):
            sys.exit(f"The app changed ({', '.join(changed)}) but the version is still {info['app']}.")
    print("App version", info["app"])


def bump(version, notes):
    path = DOCS / "version.json"
    info = json.loads(path.read_text())
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or key(version) <= key(info.get("app", "0.0.0")):
        sys.exit(f"{version} must look like 3.3.1 and be higher than {info.get('app')}.")
    if not notes:
        sys.exit("Say what changed: the app shows it under What's new.")
    for f, rx in MARKS.items():
        text, n = re.subn(rx, rf"\g<1>{version}\g<3>", (DOCS / f).read_text(), count=1)
        if n != 1:
            sys.exit(f"No version found in {f}.")
        (DOCS / f).write_text(text)
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    info["app"] = version
    info["log"] = [{"v": version, "date": today, "notes": notes}, *info.get("log", [])][:30]
    path.write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    check(None)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        check(sys.argv[2] if len(sys.argv) > 2 else None)
    elif len(sys.argv) > 1:
        bump(sys.argv[1], sys.argv[2:])
    else:
        sys.exit(__doc__)
