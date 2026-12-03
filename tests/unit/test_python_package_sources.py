import pytest

from scripts.python_package_sources import package_sources


def test_should_list_only_installed_sources_at_their_locked_versions(tmp_path):
    # Arrange a lock containing an archive, a checked-out package and an unused version.
    lock = tmp_path / "uv.lock"
    lock.write_text(
        """
[[package]]
name = "example-dependency"
version = "1.1"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://source.example/example-1.1.tar.gz", hash = "sha256:86c5a5d7a787c53116e99ef1dcaa781d56e082b1fd66192ba5db7cd279d1cd21" }

[[package]]
name = "example-dependency"
version = "1.2"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://source.example/example-1.2.tar.gz", hash = "sha256:fc8d216ecfed9247f1b65d0788bfd0d620b488ec52a31b9972eb22d7f2cfded5" }

[[package]]
name = "arcade-helper"
version = "0.1.0"
source = { editable = "src/submodule/arcade-helper" }
""",
        encoding="utf-8",
    )

    # Act
    result = package_sources(lock, [("Example_Dependency", "1.2"), ("arcade_helper", "0.1.0")])

    # Assert the manifest uses the installed version, including the local source path.
    assert result == [
        {
            "name": "arcade-helper",
            "version": "0.1.0",
            "source": {"type": "checkout", "path": "src/submodule/arcade-helper"},
        },
        {
            "name": "example-dependency",
            "version": "1.2",
            "source": {
                "type": "archive",
                "url": "https://source.example/example-1.2.tar.gz",
                "hash": "sha256:fc8d216ecfed9247f1b65d0788bfd0d620b488ec52a31b9972eb22d7f2cfded5",
            },
        },
    ]


def test_should_list_the_verified_source_for_a_wheel_only_release(tmp_path):
    # Arrange the pinned release, whose registry entry has no source archive.
    lock = tmp_path / "uv.lock"
    lock.write_text(
        """
[[package]]
name = "meme-generator"
version = "0.2.2"
source = { registry = "https://pypi.org/simple" }
""",
        encoding="utf-8",
    )

    # Act
    result = package_sources(lock, [("meme_generator", "0.2.2")])

    # Assert the source release is traceable to its Git commit.
    assert result == [
        {
            "name": "meme-generator",
            "version": "0.2.2",
            "source": {
                "type": "git",
                "urls": ["https://github.com/MemeCrafters/meme-generator-rs/tree/95c9d76c31b88bab640289be1d28597e09e41868"],
            },
        },
    ]


@pytest.mark.parametrize(
    ("installed_version", "error"),
    [("1.0", "no verified source for example-dependency==1.0"), ("1.1", "example-dependency==1.1 is missing from uv.lock")],
)
def test_should_report_missing_source_evidence(tmp_path, installed_version, error):
    # Arrange a lock with a wheel-only release and no verified source entry.
    lock = tmp_path / "uv.lock"
    lock.write_text(
        """
[[package]]
name = "example-dependency"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
""",
        encoding="utf-8",
    )

    # Act and assert that the report cannot silently omit the package.
    with pytest.raises(ValueError, match=error):
        package_sources(lock, [("example-dependency", installed_version)])
