"""Plan or apply retention for a GHCR image after publication."""

import argparse
from base64 import b64encode
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
import json
import os
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


KEEP_RELEASES = 3
KEEP_PR_RELEASES = 3
FLOATING_TAGS = frozenset({"latest", "next", "master", "nightly"})
PR_TAG_RE = re.compile(r"^pr-\d+(?:-.+)?$")
ACTIVE_PR_TAG_RE = re.compile(r"^pr-\d+$")
OWNER_SCOPES = {"User": "users", "Organization": "orgs"}
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
IMAGE_TYPES = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
MANIFEST_ACCEPT = ", ".join(INDEX_TYPES + IMAGE_TYPES)


class MissingContent(ValueError):
    """GHCR reported a missing manifest or blob."""


class RegistryRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if urlsplit(new_url).scheme != "https":
            raise ValueError("GHCR redirects must use HTTPS")
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if redirected is not None:
            # urllib otherwise turns a layer HEAD into a full download on redirect.
            redirected.method = request.get_method()
        return redirected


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


def is_attestation(descriptor: dict) -> bool:
    return descriptor.get("annotations", {}).get("vnd.docker.reference.type") == "attestation-manifest"


def is_linux_amd64(platform: dict) -> bool:
    return (platform["os"], platform["architecture"]) == ("linux", "amd64")


class Registry:
    def __init__(self, repository: str):
        self.opener = build_opener(RegistryRedirect())
        self.path = f"/v2/{repository}"
        self.manifests: dict[str, dict] = {}
        self.available_layers: set[str] = set()

        actor = os.environ.get("GITHUB_ACTOR") or command_output("gh", "api", "/user", "--jq", ".login").strip()
        github_token = command_output("gh", "auth", "token", "--hostname", "github.com").strip()
        credentials = b64encode(f"{actor}:{github_token}".encode()).decode()
        query = urlencode({"service": "ghcr.io", "scope": f"repository:{repository}:pull"})
        token = self.request(f"/token?{query}", authorization=f"Basic {credentials}")["token"]
        self.authorization = f"Bearer {token}"

    def request(self, path: str, *, method: str = "GET", authorization: str | None = None, accept: str | None = None):
        request = Request(f"https://ghcr.io{path}", method=method)
        request.add_unredirected_header("Authorization", authorization or self.authorization)
        if accept is not None:
            request.add_header("Accept", accept)

        try:
            with self.opener.open(request, timeout=15) as response:
                if response.status != 200:
                    raise ValueError(f"{method} {path}: HTTP {response.status}")
                if method == "HEAD":
                    return None
                document = json.load(response)
                if not isinstance(document, dict):
                    raise ValueError(f"{method} {path}: expected a JSON object")
                if accept is not None:
                    document.setdefault("mediaType", response.headers.get_content_type())
                return document
        except HTTPError as error:
            with error:
                if error.code == 404 and path.startswith(f"{self.path}/"):
                    raise MissingContent(f"{method} {path}: HTTP 404") from None
                raise ValueError(f"{method} {path}: HTTP {error.code}") from None
        except (URLError, TimeoutError, HTTPException, json.JSONDecodeError) as error:
            raise ValueError(f"{method} {path}: {error}") from None

    def manifest(self, digest: str) -> dict:
        if digest not in self.manifests:
            manifest = self.request(f"{self.path}/manifests/{digest}", accept=MANIFEST_ACCEPT)
            if manifest["schemaVersion"] != 2:
                raise ValueError(f"unsupported manifest schema for {digest}")
            media_type = manifest.get("mediaType")
            if media_type in INDEX_TYPES and isinstance(manifest.get("manifests"), list):
                pass
            elif media_type in IMAGE_TYPES and "config" in manifest and isinstance(manifest.get("layers"), list):
                pass
            else:
                raise ValueError(f"unrecognized image manifest for {digest}: {media_type!r}")
            self.manifests[digest] = manifest
        return self.manifests[digest]

    def amd64_manifest(self, digest: str) -> dict | None:
        manifest = self.manifest(digest)
        if manifest["mediaType"] in IMAGE_TYPES:
            config = sha256_digest(manifest["config"]["digest"])
            return manifest if is_linux_amd64(self.request(f"{self.path}/blobs/{config}")) else None

        for descriptor in manifest["manifests"]:
            platform = descriptor.get("platform")
            if is_attestation(descriptor) or (platform is not None and not is_linux_amd64(platform)):
                continue
            candidate = self.amd64_manifest(sha256_digest(descriptor["digest"]))
            if candidate is not None:
                return candidate
        return None

    def pull_error(self, digest: str) -> str | None:
        try:
            manifest = self.amd64_manifest(digest)
            if manifest is None:
                return "no linux/amd64 image manifest"
            for layer in manifest["layers"]:
                layer_digest = sha256_digest(layer["digest"])
                if layer_digest not in self.available_layers:
                    self.request(f"{self.path}/blobs/{layer_digest}", method="HEAD")
                    self.available_layers.add(layer_digest)
        except MissingContent as error:
            return str(error)
        return None


def releases_to_keep(
    versions: list[Version], published_digest: str, registry: Registry
) -> tuple[set[str], dict[str, str]]:
    tagged = sorted(
        (version for version in versions if version.tags),
        key=lambda version: (version.created_at, version.id),
        reverse=True,
    )
    tags_by_digest: dict[str, set[str]] = {}
    for version in tagged:
        tags_by_digest.setdefault(version.digest, set()).update(version.tags)
    if published_digest not in tags_by_digest:
        raise ValueError(f"published digest {published_digest} is missing from the tagged package versions")
    if error := registry.pull_error(published_digest):
        raise ValueError(f"published digest {published_digest} is not pullable: {error}")

    checked: dict[str, str | None] = {published_digest: None}

    def keep_recent(candidates: list[str], limit: int) -> set[str]:
        kept = set()
        for digest in candidates:
            if digest not in checked:
                checked[digest] = registry.pull_error(digest)
            if checked[digest] is None:
                kept.add(digest)
                if len(kept) == limit:
                    break
        return kept

    formal_digests = [
        digest for digest, tags in tags_by_digest.items()
        if not all(PR_TAG_RE.fullmatch(tag) for tag in tags)
    ]
    active_pr_digests = [
        digest for digest, tags in tags_by_digest.items()
        if all(PR_TAG_RE.fullmatch(tag) for tag in tags)
        and any(ACTIVE_PR_TAG_RE.fullmatch(tag) for tag in tags)
    ]
    recent = keep_recent(formal_digests, KEEP_RELEASES)
    recent_pr = keep_recent(active_pr_digests, KEEP_PR_RELEASES)

    floating = {version.digest for version in tagged if version.tags & FLOATING_TAGS}
    for digest in sorted(floating - checked.keys()):
        checked[digest] = registry.pull_error(digest)
    return recent | recent_pr | floating | {published_digest}, {digest: error for digest, error in checked.items() if error}


def referenced_manifests(registry: Registry, roots: set[str]) -> tuple[set[str], list[str]]:
    retained = set()
    warnings = {}
    pending = [(digest, None) for digest in sorted(roots)]
    while pending:
        digest, descriptor = pending.pop()
        if digest in retained:
            continue
        try:
            manifest = registry.manifest(digest)
        except MissingContent as error:
            if descriptor is None or descriptor.get("mediaType") not in IMAGE_TYPES:
                raise ValueError(f"cannot verify kept manifest references: {error}") from None
            kind = "attestation" if is_attestation(descriptor) else "platform"
            warnings[digest] = f"missing {kind} manifest: {error}"
            continue
        retained.add(digest)
        if manifest["mediaType"] in INDEX_TYPES:
            pending.extend((sha256_digest(child["digest"]), child) for child in manifest["manifests"])
    return retained | warnings.keys(), sorted(warnings.values())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="GitHub owner/repository")
    parser.add_argument("--published-digest", required=True, type=sha256_digest, help="Digest of the successful push")
    parser.add_argument("--apply", action="store_true", help="Delete the listed GHCR versions")
    args = parser.parse_args(argv)

    try:
        repository = args.repository.lower()
        image = f"ghcr.io/{repository}"
        endpoint = versions_endpoint(args.repository)
        versions = list_versions(endpoint)
        registry = Registry(repository)
        releases, unpullable = releases_to_keep(versions, args.published_digest, registry)
        protected, warnings = referenced_manifests(registry, releases)
        # Retire tagged releases first so a rejected deletion leaves their untagged children intact.
        expired = sorted(
            (version for version in versions if version.digest not in protected),
            key=lambda version: (not version.tags, version.created_at, version.id),
        )
        plan = {
            "image": image,
            "dry_run": not args.apply,
            "keep_releases": sorted(releases),
            "keep_manifests": sorted(protected - releases),
            "unpullable": unpullable,
            "warnings": warnings,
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
