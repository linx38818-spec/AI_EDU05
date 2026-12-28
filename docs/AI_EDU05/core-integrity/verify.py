"""Compare fixed Git trees, or verify the public side from a public clone."""
import argparse
import csv
from hashlib import sha256
from pathlib import Path
import subprocess
from collections import Counter

RESEARCH = "c945ce098d58f080cc18674a1c0f62a78996f7d4"
PUBLIC = "40d2e3e4e76fa42e51b1225a38734da85e98b3ce"
SCOPES = ("apps/api", "apps/mcp", "packages", "migrations", "deploy/programming-sandbox")
CSV = Path(__file__).with_name("core-files-sha256.csv")
FIELDS = (
    "path", "research_size_bytes", "research_sha256",
    "public_size_bytes", "public_sha256", "status",
)


def snapshot(git, root, rev):
    def run(*args):
        return subprocess.check_output([git, "-C", str(root), *args])

    if run("rev-parse", f"{rev}^{{commit}}").decode().strip() != rev:
        raise SystemExit(f"Unexpected commit resolution: {rev}")
    result = {}
    for entry in run("ls-tree", "-r", "-z", rev, "--", *SCOPES).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, object_id = meta.decode("ascii").split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise SystemExit(f"Unexpected entry type: {name!r}")
        data = run("cat-file", "blob", object_id)
        result[name.decode("utf-8")] = (len(data), sha256(data).hexdigest())
    return result


def compare(private, public):
    rows = []
    for name in sorted(private.keys() | public.keys()):
        left, right = private.get(name), public.get(name)
        status = ("public_only" if left is None else "research_only" if right is None
                  else "identical" if left == right else "different")
        rows.append((name, *(left or ("", "")), *(right or ("", "")), status))
    return rows


def verify_public(public, manifest):
    stamped = {}
    with manifest.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise SystemExit("Unexpected manifest columns")
        names = set()
        for row in reader:
            name = row["path"]
            if name in names:
                raise SystemExit(f"Duplicate manifest path: {name}")
            names.add(name)
            if row["public_sha256"]:
                stamped[name] = (int(row["public_size_bytes"]), row["public_sha256"])
    issues = [name for name in sorted(public.keys() | stamped.keys())
              if public.get(name) != stamped.get(name)]
    for name in issues:
        print(f"public mismatch: {name}")
    print(f"Public Git blobs: {len(public)}; matching manifest entries: {len(public) - sum(name in public for name in issues)}; discrepancies: {len(issues)}")
    print("Public-only check. The research Git tree was not read.")
    return int(bool(issues))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("compare", "verify-public"))
    parser.add_argument("--public-repo", type=Path, default=Path.cwd())
    parser.add_argument("--research-repo", type=Path)
    parser.add_argument("--manifest", type=Path, default=CSV)
    parser.add_argument("--git", default="git")
    args = parser.parse_args()
    print(f"Public commit: {PUBLIC}")
    public = snapshot(args.git, args.public_repo, PUBLIC)
    if args.mode == "verify-public":
        return verify_public(public, args.manifest)
    if args.research_repo is None:
        parser.error("compare needs --research-repo")
    print(f"Research commit: {RESEARCH}")
    print("Scopes: " + ", ".join(SCOPES))
    private = snapshot(args.git, args.research_repo, RESEARCH)
    rows = compare(private, public)
    with args.manifest.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(FIELDS)
        writer.writerows(rows)
    counts = Counter(row[-1] for row in rows)
    for row in rows:
        print("\t".join(map(str, row)))
    print(f"Research Git blobs: {len(private)}; public Git blobs: {len(public)}")
    for status in ("identical", "research_only", "public_only", "different"):
        print(f"{status}: {counts[status]}")
    return int(counts["identical"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
