"""Download the indicator files listed in orchard/iocs/sources.json into orchard/iocs/.

python tools/fetch_iocs.py            # refuse any file whose SHA-256 differs from the pinned value
python tools/fetch_iocs.py --latest   # take what is published now; record the new hashes in sources.lock.json

Run this deliberately, on a computer with internet access. Orchard itself never downloads indicators.
"""
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "orchard" / "iocs"


def main(argv):
    latest = "--latest" in argv
    src = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
    lock = {}
    bad = 0
    for f in src["files"]:
        dest = HERE / f["path"]
        print(f"{f['path']} ...", end=" ", flush=True)
        req = urllib.request.Request(f["url"], headers={"User-Agent": "Orchard-fetch-iocs"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != f["sha256"] and not latest:
            print(f"REFUSED: SHA-256 {digest} differs from the pinned {f['sha256']}")
            bad += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        lock[f["path"]] = digest
        print("ok" if digest == f["sha256"] else f"saved (new version, SHA-256 {digest})")
    if latest:
        (HERE / "sources.lock.json").write_text(json.dumps(lock, indent=2), encoding="utf-8")
    print(f"{len(lock)} file(s) saved in {HERE}" + (f", {bad} refused" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
