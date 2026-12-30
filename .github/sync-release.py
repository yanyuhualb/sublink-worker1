"""Prepare an official Sublink release in the index, without executing its code."""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

UPSTREAM = "7Sageer/sublink-worker"
STATE = Path(".github/upstream.json")


def git(*args):
    return subprocess.check_output(["git", "--literal-pathspecs", *args])


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def version(tag):
    require(re.fullmatch(r"v\d+\.\d+\.\d+", tag), "Unexpected release tag")
    return tuple(map(int, tag[1:].split(".")))


def report(message, **values):
    print(message)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(message, file=summary)
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in values.items():
                print(f"{key}={value}", file=output)


def tree(ref):
    result = {}
    for record in git("ls-tree", "-rz", ref).split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            result[path.decode()] = meta
    return result


def prepare(base, head, tag):
    require(not git("status", "--porcelain"), "A clean checkout is required")
    git("merge-base", "--is-ancestor", base, head)
    old, new, local = tree(base), tree(head), tree("HEAD")
    changed = []
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) == new.get(path) or path.startswith(".github/"):
            continue
        if path == "wrangler.toml":
            require(False, "Upstream changed wrangler.toml. Review bindings before syncing.")
        if path.startswith(("wrangler.", ".env", ".dev.vars", ".git")) or path == ".npmrc":
            raise SystemExit(f"Review upstream configuration change: {path}")
        if local.get(path) == new.get(path):
            continue
        if path in new:
            require(new[path].startswith((b"100644 ", b"100755 ")), "Special files require review")
        if path != "package.json":
            require(local.get(path) == old.get(path), f"Local change preserved, review required: {path}")
        changed.append(path)

    manifest = Path("package.json")
    current = json.loads(manifest.read_bytes())
    original = json.loads(git("show", f"{base}:package.json"))
    incoming = json.loads(git("show", f"{head}:package.json"))
    original["name"] = incoming["name"] = current["name"]
    require(current in (original, incoming), "Local package.json changes need review")
    require(incoming["version"] == tag[1:], "Tag and package version disagree")
    if changed:
        git("restore", "--source", head, "--staged", "--worktree", "--", *changed)
    if "package.json" in changed:
        manifest.write_bytes((json.dumps(incoming, indent=2, ensure_ascii=False) + "\n").encode())
        git("add", "--", "package.json")
    STATE.write_bytes((json.dumps({"tag": tag, "commit": head}, indent=2) + "\n").encode())
    git("add", "--", STATE.as_posix())
    require(not git("diff", "--cached", "--name-only", "--", "wrangler.toml", ".github/workflows"),
            "Protected configuration changed")
    require(json.loads(manifest.read_bytes()) == incoming, "Unexpected project manifest")
    return git("write-tree").decode().strip()


def main():
    previous = json.loads(STATE.read_text())
    request = Request(f"https://api.github.com/repos/{UPSTREAM}/releases/latest",
                      headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"]})
    with urlopen(request, timeout=30) as response:
        release = json.load(response)
    tag = release["tag_name"]
    require(not release["draft"] and not release["prerelease"], "Not a stable release")
    if version(tag) <= version(previous["tag"]):
        require(not os.getenv("EXPECTED_TREE"), "Release changed during checks")
        report(f"Already synced to {previous['tag']}. No changes.", update="false")
        return
    git("fetch", "--no-tags", f"https://github.com/{UPSTREAM}.git", f"refs/tags/{tag}")
    head = git("rev-parse", "FETCH_HEAD^{commit}").decode().strip()
    candidate = prepare(previous["commit"], head, tag)
    require(os.environ.get("EXPECTED_TREE", candidate) == candidate, "Tested content changed")
    report(f"Prepared [{tag}](https://github.com/{UPSTREAM}/releases/tag/{tag}) at {head}.",
           update="true", tag=tag, tree=candidate)


if __name__ == "__main__":
    main()
