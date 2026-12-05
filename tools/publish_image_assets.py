"""Publish the public image bundle, then record exactly what the CDN serves."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from web import image_cdn, oss_cdn, static_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upload", action="store_true", help="Upload to goldbach-web, verify and update the release receipt")
    args = parser.parse_args()
    files = list(image_cdn.asset_files())
    if not image_cdn.PUBLIC_FILES.keys() <= {name for name, _, _ in files}:
        raise SystemExit("The release is missing a public asset.")
    hashes = {name: hashlib.sha256(body).hexdigest() for name, _, body in files}
    bundle = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    for name, mime, body in files:
        key = f"assets/site/{bundle}/{name}"
        if args.upload:
            oss_cdn.put(key, body, mime, immutable=True)
        oss_cdn.verify(key, body, mime)

    receipt = image_cdn.RECEIPT
    previous = json.loads(receipt.read_text()) if receipt.exists() else {}
    data = {"bundle": bundle, "files": hashes, "logos": previous.get("logos", [])}
    if args.upload and data != previous:
        static_release.atomic(receipt, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode())
    elif not args.upload and data != previous:
        raise SystemExit("The CDN is ready but the release receipt is out of date. Run with --upload.")
    print(f"Verified {len(files)} files at {image_cdn.ORIGIN}/assets/site/{bundle}/")


if __name__ == "__main__":
    main()
