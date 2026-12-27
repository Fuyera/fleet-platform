import tarfile

from deploy import build


def test_shared_release_is_repeatable_and_excludes_runtime_data(tmp_path, monkeypatch):
    for pattern in build.RUNTIME + build.UNIFIED:
        for source in build.ROOT.glob(pattern):
            dest = tmp_path / source.relative_to(build.ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(source.read_bytes())
    for forbidden in ["deploy/.env", "data/demo.db", "demo/graph-sg.json", "web/city/roads.json"]:
        dest = tmp_path / forbidden
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.touch()
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build.subprocess, "check_output", lambda *args, **kw: b"locked requirements")
    output = tmp_path / "dist/vehicle-iot-shared.tar.gz"

    def package():
        build.build(unified=True)
        with tarfile.open(output) as archive:
            names = set(archive.getnames())
            assert {
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "web/index.html",
                "web/en.html",
                "viot/locale.py",
                "viot/site_map.py",
                "deploy/hk.conf",
                "deploy/sg.conf",
                "deploy/runtime.py",
                "deploy/launch.sh",
            } <= names
            assert not any(p.endswith(".example") for p in names)
            for profile in ("hk", "sg"):
                dest = f"deploy/{profile}.conf"
                local = tmp_path / dest
                expected = local if local.is_file() else tmp_path / f"{dest}.example"
                assert archive.extractfile(dest).read() == expected.read_bytes()
            assert not any(
                p.startswith(("data/", "web/city/")) or p.endswith((".env", ".json")) for p in names
            )
            return archive.extractfile("RELEASE").read(), output.read_bytes()

    version, data = package()
    assert package() == (version, data)
    (tmp_path / "deploy/sg.conf").write_text("changed")
    assert package()[0] != version
