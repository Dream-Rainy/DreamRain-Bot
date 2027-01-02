from email.message import Message
from http import HTTPStatus
from io import BytesIO
import json
import subprocess
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

import pytest

from scripts import ghcr_retention


REPOSITORY = "Example/DreamRain-Bot"
VERSIONS_URL = "/users/Example/packages/container/dreamrain-bot/versions"
REGISTRY_PATH = "/v2/example/dreamrain-bot"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
AMD64 = {"os": "linux", "architecture": "amd64"}


def digest(version_id):
    return f"sha256:{version_id:064x}"


def version(version_id, *tags, day=None):
    return {
        "id": version_id,
        "name": digest(version_id),
        "created_at": f"2026-11-{day or version_id:02d}T00:00:00Z",
        "metadata": {"container": {"tags": list(tags)}},
    }


def descriptor(version_id, *, media_type=OCI_MANIFEST, platform=AMD64, attestation=False):
    result = {"digest": digest(version_id), "mediaType": media_type, "size": 500}
    if platform is not None:
        result["platform"] = platform
    if attestation:
        result["annotations"] = {"vnd.docker.reference.type": "attestation-manifest"}
    return result


def image_manifest(config=101, layer=102):
    return {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": {"digest": digest(config)},
        "layers": [{"digest": digest(layer)}],
    }


def index_manifest(*children):
    return {"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": list(children)}


def http_response(request, status=200, document=None, **headers):
    response_headers = Message()
    for name, value in headers.items():
        response_headers[name] = value
    if document is not None:
        response_headers["Content-Type"] = document.get("mediaType", "application/json")
    data = json.dumps(document).encode() if document is not None else b""
    response = addinfourl(BytesIO(data), response_headers, request.full_url, status)
    response.msg = HTTPStatus(status).phrase
    return response


class Registry:
    def __init__(self):
        self.pages = []
        self.manifests = {}
        self.failures = {}
        self.layer_redirect = None
        self.redirected_requests = []
        self.rejected = None
        self.deletions = []
        self.delete_attempts = []

    def run(self, command, **kwargs):
        args = list(command)
        if args[:2] == ["gh", "api"]:
            endpoint = next(arg for arg in args if arg.startswith("/"))
            if endpoint == "/users/Example":
                output = "User\n"
            elif endpoint == "/user":
                output = "example\n"
            elif endpoint == f"{VERSIONS_URL}?per_page=100":
                pages = self.pages if "--paginate" in args else self.pages[:1]
                output = "\n".join(json.dumps(row) for page in pages for row in page)
            else:
                version_id = int(endpoint.removeprefix(f"{VERSIONS_URL}/"))
                self.delete_attempts.append(version_id)
                if version_id == self.rejected:
                    raise subprocess.CalledProcessError(1, command)
                self.deletions.append(version_id)
                output = ""
        elif args[:3] == ["gh", "auth", "token"]:
            output = "test-github-token\n"
        else:
            pytest.fail(f"unexpected external command: {args}")
        return subprocess.CompletedProcess(command, 0, stdout=output)

    def open_https(self, request):
        url = urlsplit(request.full_url)
        if url.hostname == "storage.example.test":
            self.redirected_requests.append((request.get_method(), request.get_header("Authorization")))
            return http_response(request)
        assert url.hostname == "ghcr.io"
        if url.path == "/token":
            assert parse_qs(url.query)["scope"] == ["repository:example/dreamrain-bot:pull"]
            assert request.get_header("Authorization").startswith("Basic ")
            return http_response(request, document={"token": "test-registry-token"})
        assert request.get_header("Authorization") == "Bearer test-registry-token"
        kind, reference = url.path.removeprefix(f"{REGISTRY_PATH}/").split("/")
        if failure := self.failures.get((kind, reference)):
            return http_response(request, failure)
        if kind == "manifests":
            return http_response(request, document=self.manifests.get(reference, image_manifest()))
        assert kind == "blobs"
        if request.get_method() == "HEAD":
            if reference == self.layer_redirect:
                return http_response(request, 307, Location="https://storage.example.test/layer")
            return http_response(request)
        return http_response(request, document=AMD64)


@pytest.fixture
def registry(monkeypatch):
    registry = Registry()
    monkeypatch.setattr(subprocess, "run", registry.run)
    monkeypatch.setattr(HTTPSHandler, "https_open", lambda handler, request: registry.open_https(request))
    monkeypatch.delenv("GITHUB_ACTOR", raising=False)
    return registry


def test_should_plan_three_latest_digests_and_keep_floating_versions(registry, capsys):
    # Arrange two API pages, a multi-tag release, older floating tags and a republished digest.
    registry.pages = [
        [version(9, "master-010101", "sha-new"), version(6, "latest"), version(5, "next"), version(8, "sha-prev")],
        [version(7, "1.2.3"), version(4, "master", "nightly"), version(3, "manual"), version(10, "sha-old", day=1), version(30)],
    ]

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(3)])

    # Assert that the second page contributes both a kept release and an expired one.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(version_id) for version_id in range(3, 10)]
    assert plan["delete"] == [
        {"id": 10, "digest": digest(10), "tags": ["sha-old"]},
        {"id": 30, "digest": digest(30), "tags": []},
    ]
    assert registry.delete_attempts == []


def test_should_keep_shared_platform_and_attestation_manifests(registry):
    # Arrange a nested index, a shared platform manifest and a reachable build attestation.
    registry.pages = [[version(8, "nightly"), version(7, "sha-prev"), version(1, "old"),
                       version(6, "2.0.0"), version(5), version(4), version(3), version(2)]]
    registry.manifests = {
        digest(8): index_manifest(
            descriptor(5, media_type=OCI_INDEX, platform=None),
            descriptor(3, platform={"os": "unknown", "architecture": "unknown"}, attestation=True),
        ),
        digest(5): index_manifest(descriptor(4)),
        digest(1): index_manifest(descriptor(4), descriptor(2)),
    }

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8), "--apply"])

    # Assert the expired tagged index and its exclusive child are retired in that order.
    assert registry.deletions == [1, 2]


@pytest.mark.parametrize("published_visible", [False, True])
def test_should_abort_when_the_published_image_cannot_be_verified(registry, published_visible, capsys):
    # Arrange an incomplete snapshot or a registry failure reading the kept root.
    registry.pages = [[version(7, "sha-prev"), version(6), version(5)]]
    if published_visible:
        registry.pages[0].append(version(8, "nightly"))
        registry.failures["manifests", digest(8)] = 404

    # Act
    with pytest.raises(SystemExit) as failure:
        ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8), "--apply"])

    # Assert that the published digest is identified and nothing was deleted.
    assert failure.value.code == 1
    assert digest(8) in capsys.readouterr().err
    assert registry.delete_attempts == []


def test_should_stop_before_deleting_untagged_manifests_when_an_old_release_delete_fails(registry):
    # Arrange old tagged and untagged versions, with the tagged deletion rejected by GHCR.
    registry.pages = [[version(8, "nightly"), version(7, "sha-prev"), version(6, "2.0.0"),
                       version(4, "1.0.0"), version(2)]]
    registry.rejected = 4

    # Act
    with pytest.raises(SystemExit) as failure:
        ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8), "--apply"])

    # Assert that a failed package deletion does not continue to its possible children.
    assert failure.value.code == 1
    assert registry.delete_attempts == [4]
    assert registry.deletions == []


def test_should_keep_three_pullable_digests_and_protect_a_broken_floating_version(registry, capsys):
    # Arrange a missing platform manifest, a missing config, and a missing layer.
    registry.pages = [[
        version(12, "next"), version(11, "sha-config"), version(10, "sha-layer"),
        version(9, "sha-new"), version(8, "master", "nightly"), version(7, "sha-prev"),
        version(6, "sha-older"), version(5), version(4),
    ]]
    registry.manifests = {
        digest(12): index_manifest(descriptor(4), descriptor(5, platform={"os": "linux", "architecture": "arm64"})),
        digest(11): image_manifest(config=103),
        digest(10): image_manifest(layer=104),
    }
    registry.failures = {("manifests", digest(4)): 404, ("blobs", digest(103)): 404, ("blobs", digest(104)): 404}

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8)])

    # Assert the damaged floating version and its known references remain protected.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(value) for value in (7, 8, 9, 12)]
    assert plan["keep_manifests"] == [digest(4), digest(5)]
    assert set(plan["unpullable"]) == {digest(value) for value in (10, 11, 12)}
    assert [row["id"] for row in plan["delete"]] == [6, 10, 11]
    assert registry.delete_attempts == []


def test_should_warn_about_missing_attestation_and_still_keep_the_image(registry, capsys):
    # Arrange a valid published platform and a missing optional BuildKit manifest.
    registry.pages = [[version(8, "master"), version(7), version(6)]]
    registry.manifests[digest(8)] = index_manifest(
        descriptor(7),
        descriptor(6, platform={"os": "unknown", "architecture": "unknown"}, attestation=True),
    )
    registry.failures["manifests", digest(6)] = 404

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8)])

    # Assert the published platform is usable and the attestation reference is retained.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(8)]
    assert plan["keep_manifests"] == [digest(6), digest(7)]
    assert plan["unpullable"] == {}
    assert plan["delete"] == []
    assert len(plan["warnings"]) == 1
    assert "attestation" in plan["warnings"][0] and digest(6) in plan["warnings"][0]


@pytest.mark.parametrize("status", [401, 429, 503])
def test_should_stop_on_registry_errors_that_do_not_confirm_missing_content(registry, status, capsys):
    # Arrange an uncertain result on a candidate newer than the published image.
    registry.pages = [[version(9, "sha-other"), version(8, "master"), version(4, "sha-old")]]
    registry.failures["manifests", digest(9)] = status

    # Act
    with pytest.raises(SystemExit) as failure:
        ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8), "--apply"])

    # Assert no package is deleted on an uncertain result.
    out = capsys.readouterr()
    assert failure.value.code == 1
    assert str(status) in out.err and digest(9) in out.err
    assert out.out == ""
    assert registry.delete_attempts == []


def test_should_stop_when_a_floating_indexs_references_cannot_be_read(registry, capsys):
    # Arrange a floating index with an unavailable nested index.
    registry.pages = [[version(8, "master"), version(4, "next"), version(3), version(2)]]
    registry.manifests[digest(4)] = index_manifest(descriptor(3, media_type=OCI_INDEX, platform=None))
    registry.failures["manifests", digest(3)] = 404

    # Act
    with pytest.raises(SystemExit) as failure:
        ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8), "--apply"])

    # Assert the unreadable subtree prevents a deletion plan.
    out = capsys.readouterr()
    assert failure.value.code == 1
    assert digest(3) in out.err
    assert out.out == ""
    assert registry.delete_attempts == []


def test_should_keep_layer_probe_as_head_and_strip_credentials_on_redirect(registry, capsys):
    # Arrange a storage redirect on a published image layer.
    registry.pages = [[version(8, "master")]]
    registry.layer_redirect = digest(102)

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(8)])

    # Assert the registry token stays at GHCR and the layer body is not downloaded.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(8)]
    assert registry.redirected_requests == [("HEAD", None)]


def test_should_keep_pr_previews_separate_from_formal_releases_and_expire_superseded_pr_commits(registry, capsys):
    # Arrange 4 formal releases, 4 active PR previews, and a superseded PR commit tag.
    registry.pages = [[
        version(20, "pr-14", "pr-14-sha-new"),
        version(19, "pr-13", "pr-13-sha-aaa"),
        version(18, "pr-12", "pr-12-sha-aaa"),
        version(17, "pr-14-sha-old"),
        version(16, "pr-11", "pr-11-sha-aaa"),
        version(15, "master-010101", "sha-r3"),
        version(14, "1.2.3", "sha-r2"),
        version(13, "1.2.2", "sha-r1"),
        version(12, "1.2.1", "sha-r0"),
        version(11, "latest"),
    ]]

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(20)])

    # Assert formal releases keep their own 3 + floating, while PR previews keep 3 active pr-<n> digests.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(value) for value in (11, 13, 14, 15, 18, 19, 20)]
    assert [row["id"] for row in plan["delete"]] == [12, 16, 17]


def test_should_treat_version_with_both_pr_and_formal_tags_as_formal_release(registry, capsys):
    # Arrange a digest carrying both a PR tag and a formal master tag alongside older releases.
    registry.pages = [[
        version(10, "pr-5", "pr-5-sha-aaa"),
        version(9, "pr-4", "master"),
        version(8, "1.1.0"),
        version(7, "1.0.0"),
        version(6, "0.9.0"),
    ]]

    # Act
    ghcr_retention.main(["--repository", REPOSITORY, "--published-digest", digest(9)])

    # Assert the dual-tagged digest counts as formal (and floating) without expiring the active PR preview.
    plan = json.loads(capsys.readouterr().out)
    assert plan["keep_releases"] == [digest(value) for value in (7, 8, 9, 10)]
    assert [row["id"] for row in plan["delete"]] == [6]

