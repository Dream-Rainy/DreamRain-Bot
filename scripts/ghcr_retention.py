"""Plan or apply retention for a GHCR image after publication."""

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import re
import subprocess


KEEP_RELEASES = 3
FLOATING_TAGS = frozenset({"latest", "next", "master", "nightly"})
OWNER_SCOPES = {"User": "users", "Organization": "orgs"}


@dataclass(frozen=True)
class Version:
    id: int
    digest: str
    created_at: datetime
    tags: frozenset[str]


def command_output(*command: str) -> str:
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE).stdout


def sha256_digest(value: str) -> str:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError(f"invalid image digest: {value!r}")
    return value


def versions_endpoint(repository: str) -> str:
    owner, name = repository.split("/")
    owner_type = command_output("gh", "api", f"/users/{owner}", "--jq", ".type").strip()
    if owner_type not in OWNER_SCOPES:
        raise ValueError(f"unknown owner type for {owner}: {owner_type!r}")
    return f"/{OWNER_SCOPES[owner_type]}/{owner}/packages/container/{name.lower()}/versions"


def list_versions(endpoint: str) -> list[Version]:
    lines = command_output("gh", "api", "--paginate", "--jq", ".[] | @json", f"{endpoint}?per_page=100")
    versions = []
    for line in lines.splitlines():
        row = json.loads(line)
        tags = row["metadata"]["container"]["tags"]
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise ValueError(f"invalid container tags for package version {row['id']}")
        versions.append(
            Version(
                id=row["id"],
                digest=sha256_digest(row["name"]),
                created_at=datetime.fromisoformat(row["created_at"]),
                tags=frozenset(tags),
            )
        )
    if len({version.id for version in versions}) != len(versions):
        raise ValueError("duplicate package version IDs in the paginated response")
    return versions


def releases_to_keep(versions: list[Version], published_digest: str) -> set[str]:
    tagged = sorted(
        (version for version in versions if version.tags),
        key=lambda version: (version.created_at, version.id),
        reverse=True,
    )
    digests = dict.fromkeys(version.digest for version in tagged)
    if published_digest not in digests:
        raise ValueError(f"published digest {published_digest} is missing from the tagged package versions")
    retained = set(list(digests)[:KEEP_RELEASES])
    retained.add(published_digest)
    retained.update(version.digest for version in tagged if version.tags & FLOATING_TAGS)
    return retained


def referenced_manifests(image: str, roots: set[str]) -> set[str]:
    retained = set()
    pending = sorted(roots)
    while pending:
        digest = pending.pop()
        if digest in retained:
            continue
        manifest = json.loads(command_output("docker", "buildx", "imagetools", "inspect", "--raw", f"{image}@{digest}"))
        if manifest["schemaVersion"] != 2:
            raise ValueError(f"unsupported manifest schema for {digest}")
        if "manifests" in manifest:
            descriptors = manifest["manifests"]
            if not isinstance(descriptors, list):
                raise ValueError(f"invalid manifest list for {digest}")
            pending.extend(sha256_digest(descriptor["digest"]) for descriptor in descriptors)
        elif "config" not in manifest or not isinstance(manifest.get("layers"), list):
            raise ValueError(f"unrecognized image manifest for {digest}")
        retained.add(digest)
    return retained


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="GitHub owner/repository")
    parser.add_argument("--published-digest", required=True, type=sha256_digest, help="Digest of the successful push")
    parser.add_argument("--apply", action="store_true", help="Delete the listed GHCR versions")
    args = parser.parse_args(argv)

    try:
        image = f"ghcr.io/{args.repository.lower()}"
        endpoint = versions_endpoint(args.repository)
        versions = list_versions(endpoint)
        releases = releases_to_keep(versions, args.published_digest)
        protected = referenced_manifests(image, releases)
        # Retire tagged releases first so a rejected deletion leaves their untagged children intact.
        expired = sorted(
            (version for version in versions if version.digest not in protected),
            key=lambda version: (not version.tags, version.created_at, version.id),
        )
        plan = {
            "image": image,
            "dry_run": not args.apply,
            "keep_releases": sorted(releases),
            "delete": [
                {"id": version.id, "digest": version.digest, "tags": sorted(version.tags)}
                for version in expired
            ],
        }
        print(json.dumps(plan, indent=2), flush=True)

        if args.apply:
            for version in expired:
                subprocess.run(("gh", "api", "--silent", "--method", "DELETE", f"{endpoint}/{version.id}"), check=True)
            print(f"Deleted {len(expired)} GHCR versions.")
    except (KeyError, OSError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"GHCR retention stopped: {error}\n")


if __name__ == "__main__":
    main()
