"""验证源码目录和 wheel 安装后的版本读取。"""

from importlib.metadata import PackageNotFoundError

from gshop import version


def test_source_version_precedes_installed_metadata(tmp_path, monkeypatch):
    source_version = tmp_path / "VERSION"
    source_version.write_text("1.2.3\n", encoding="utf-8")
    monkeypatch.setattr(version, "_VERSION_FILE", str(source_version))

    def unexpected_lookup(_name):
        raise AssertionError("源码存在 VERSION 文件时无需查询安装元数据")

    monkeypatch.setattr(version, "distribution_version", unexpected_lookup)
    assert version._read_version() == "1.2.3"


def test_installed_wheel_metadata_without_source_version(tmp_path, monkeypatch):
    distribution = tmp_path / "gshopbot-1.2.3.dist-info"
    distribution.mkdir()
    (distribution / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: gshopbot\nVersion: 1.2.3\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(version, "_VERSION_FILE", str(tmp_path / "VERSION"))
    assert version._read_version() == "1.2.3"


def test_version_when_file_and_metadata_are_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(version, "_VERSION_FILE", str(tmp_path / "VERSION"))

    def missing_package(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(version, "distribution_version", missing_package)
    assert version._read_version() == "unknown"
