#!/usr/bin/env python3
"""Build the plugin catalog this instance serves, from a plugin's git repo.

Upstream's catalog is built by an indexer outside Securo (ADR 0026): it finds
plugins by their GitHub topic, pins each to the released commit, and copies the
manifest, the README and the source tarball next to one `index.json`. This
instance runs one plugin of its own and is not in that index, so the same few
files are built here and served from the app's own `/plugins/` path.

The output is what `app/plugins/index.py` reads, and it has to be exact:

    v1/index.json                 the entries
    v1/manifests/<id>.json        a copy of each manifest, by sha256
    v1/readme/<id>.md             a copy of each README, by sha256
    v1/archives/<id>-<v>.tar      the source tarball at the pinned commit

Every path is relative to the index, because Securo refuses a manifest or an
archive that is not on the catalog's own host, and every copy is fetched by its
sha256: a copy that changed under the same name is a refusal, not a surprise
install.

The tarball comes from `git archive`, so it holds the tree at that commit and
nothing from the working directory, and it carries one top-level folder that
the runner strips when it unpacks. It is left uncompressed on purpose: the
frontend's static handler treats any `.gz` file as a pre-compressed copy of the
file beside it and answers `Content-Encoding: gzip`, so a `.tar.gz` arrives at
Securo already decompressed and fails its own checksum. The runner accepts any
of `tarfile`'s formats, and 60 KB is not worth that argument.

    scripts/build_plugin_catalog.py ../securo-akahu
    scripts/build_plugin_catalog.py ../securo-akahu --ref v1.0.0 --out /tmp/cat/v1

Then point PLUGINS_INDEX_URL at `<served>/v1/index.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

#: Where the frontend serves the catalog from: `frontend/public` is the root of
#: the dev server and of the built app, so this path is `/plugins/v1/...`.
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "frontend" / "public" / "plugins" / "v1"

#: The runner refuses a bigger source tarball, and a catalog entry is no place
#: for a large binary either way.
ARCHIVE_LIMIT = 20 << 20


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def resolve_commit(repo: Path, ref: str) -> str:
    """The full commit `ref` names, so the catalog pins the tree and not a name."""
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


def archive_at(repo: Path, commit: str, folder: str) -> bytes:
    """The tree at `commit` as a tarball under one top-level folder."""
    return subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", "--prefix", f"{folder}/", commit],
        check=True,
        capture_output=True,
    ).stdout


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return sha256(data)


def build(plugin: Path, ref: str, out: Path, release: str | None) -> dict:
    """One catalog entry, its copies written under `out`, and the index written."""
    commit = resolve_commit(plugin, ref)
    manifest_bytes = subprocess.run(
        ["git", "-C", str(plugin), "show", f"{commit}:securo-plugin.json"],
        check=True,
        capture_output=True,
    ).stdout
    manifest = json.loads(manifest_bytes)
    plugin_id = manifest["id"]
    slug = plugin_id.replace("/", "--")
    version = manifest["version"]

    # Copies are named by the plugin and version, never by the branch: a name
    # that changed meaning between two installs is what the sha256 is for.
    manifest_path = f"manifests/{slug}.json"
    archive_path = f"archives/{slug}-{version}.tar"
    # A rebuild leaves the previous name behind, and a catalog entry pointing at
    # a file nothing references is how a stale archive ships by accident.
    for stale in (out / "archives").glob(f"{slug}-*"):
        stale.unlink()

    entry = {
        "id": plugin_id,
        "repository": manifest["repository"],
        "release": release or f"v{version}",
        "commit": commit,
        "manifest": manifest_path,
        "manifest_sha256": write(out / manifest_path, manifest_bytes),
        "archive": archive_path,
        "archive_sha256": write(out / archive_path, archive_at(plugin, commit, f"{plugin.name}-{commit}")),
        "name": manifest["name"],
        "description": manifest["description"],
        "version": version,
        "license": manifest["license"],
        "min_securo_version": manifest["min_securo_version"],
        # What the plugin brings, counted: the catalog shows the numbers, and
        # decides from them whether installing it needs the plugin runner.
        "contributes": {kind: len(items) for kind, items in manifest.get("contributes", {}).items() if items},
        "locales": manifest.get("locales") or ["en"],
        "topics": manifest.get("topics") or [],
        "workspaces": manifest.get("workspaces") or ["personal", "business"],
    }

    readme = subprocess.run(
        ["git", "-C", str(plugin), "show", f"{commit}:README.md"],
        capture_output=True,
    )
    if readme.returncode == 0 and readme.stdout:
        readme_path = f"readme/{slug}.md"
        entry["readme"] = readme_path
        entry["readme_sha256"] = write(out / readme_path, readme.stdout)

    if (out / archive_path).stat().st_size > ARCHIVE_LIMIT:
        raise SystemExit(f"{archive_path} is larger than {ARCHIVE_LIMIT} bytes; the runner would refuse it")

    (out / "index.json").write_text(json.dumps({"plugins": [entry]}, indent=2) + "\n")
    return entry


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plugin", type=Path, help="the plugin's git checkout (e.g. ../securo-akahu)")
    parser.add_argument("--ref", default="HEAD", help="the commit or tag to publish (default: HEAD)")
    parser.add_argument("--release", help="the release label the catalog shows (default: v<version>)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"the catalog folder (default: {DEFAULT_OUT})")
    args = parser.parse_args(argv)

    if not (args.plugin / ".git").exists():
        print(f"{args.plugin} is not a git checkout", file=sys.stderr)
        return 2
    if git(args.plugin, "status", "--porcelain"):
        print(f"warning: {args.plugin} has uncommitted changes; the catalog is built from the commit, not them", file=sys.stderr)

    entry = build(args.plugin, args.ref, args.out, args.release)
    print(f"{entry['id']} {entry['version']} at {entry['commit']}")
    print(f"  manifest {entry['manifest']} {entry['manifest_sha256']}")
    print(f"  archive  {entry['archive']} {entry['archive_sha256']}")
    print(f"  index    {args.out / 'index.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
