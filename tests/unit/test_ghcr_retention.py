import json
import subprocess

import pytest

from scripts import ghcr_retention


REPOSITORY = "Example/DreamRain-Bot"
VERSIONS_URL = "/users/Example/packages/container/dreamrain-bot/versions"


def digest(version_id):
    return f"sha256:{version_id:064x}"


def version(version_id, *tags, day=None):
    return {
        "id": version_id,
        "name": digest(version_id),
        "created_at": f"2026-11-{day or version_id:02d}T00:00:00Z",
        "metadata": {"container": {"tags": list(tags)}},
    }


class Registry:
    def __init__(self):
        self.pages = []
        self.indexes = {}
        self.unreadable = None
        self.rejected = None
        self.deletions = []
        self.delete_attempts = []

    def run(self, command, **kwargs):
        args = list(command)
        if args[:2] == ["gh", "api"]:
            endpoint = next(arg for arg in args if arg.startswith("/"))
            if endpoint == "/users/Example":
                output = "User\n"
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
        elif args[:5] == ["docker", "buildx", "imagetools", "inspect", "--raw"]:
            image, manifest = args[5].split("@")
            assert image == "ghcr.io/example/dreamrain-bot"
            if manifest == self.unreadable:
                raise subprocess.CalledProcessError(1, command)
            if manifest in self.indexes:
                output = json.dumps({
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.index.v1+json",
                    "manifests": [{"digest": child} for child in self.indexes[manifest]],
                })
            else:
                output = json.dumps({
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"digest": digest(101)},
                    "layers": [{"digest": digest(102)}],
                })
        else:
            pytest.fail(f"unexpected external command: {args}")
        return subprocess.CompletedProcess(command, 0, stdout=output)


@pytest.fixture
def registry(monkeypatch):
    registry = Registry()
    monkeypatch.setattr(subprocess, "run", registry.run)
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
    registry.indexes = {
        digest(8): [digest(5), digest(3)],
        digest(5): [digest(4)],
        digest(1): [digest(4), digest(2)],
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
        registry.unreadable = digest(8)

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
