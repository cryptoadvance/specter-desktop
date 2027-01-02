"""Icons of disabled (catalog-only) extensions are collected at startup."""

import py_compile
import json
import sys
from types import SimpleNamespace

from cryptoadvance.specter.services import catalog
from cryptoadvance.specter.services.catalog import read_card, read_icon

PNG = b"\x89PNG\r\n\x1a\nfake"


def _static(tmp_path):
    static = tmp_path / "pkg" / "static"
    (static / "addon" / "img").mkdir(parents=True)
    (static / "addon" / "img" / "logo.png").write_bytes(PNG)
    (static / "addon" / "img" / "logo.svg").write_text("<svg/>")
    (static / "addon" / "img" / "notes.txt").write_text("nope")
    (tmp_path / "secret.png").write_bytes(b"outside")
    return static


def test_read_icon_accepts_supported_types(tmp_path):
    static = _static(tmp_path)
    assert read_icon(static, "addon/img/logo.png") == (PNG, "image/png")
    assert read_icon(static, "addon/img/logo.svg") == (b"<svg/>", "image/svg+xml")


def test_read_icon_rejects_unsafe_or_missing(tmp_path, monkeypatch):
    static = _static(tmp_path)
    assert read_icon(static, None) is None
    assert read_icon(static, "") is None
    assert read_icon(static, "addon/img/notes.txt") is None
    assert read_icon(static, "addon/img/missing.png") is None
    assert read_icon(static, "../../secret.png") is None
    assert read_icon(static, str(tmp_path / "secret.png")) is None
    (static / "link.png").symlink_to(tmp_path / "secret.png")
    assert read_icon(static, "link.png") is None
    monkeypatch.setattr(catalog, "MAX_ICON_BYTES", len(PNG) - 1)
    assert read_icon(static, "addon/img/logo.png") is None


def test_read_icon_ignores_malformed_declarations_and_filesystem_errors(
    tmp_path, monkeypatch
):
    static = _static(tmp_path)
    assert read_icon(static, "bad\x00.png") is None
    assert read_icon(static, "a" * 1025 + ".png") is None

    def broken_resolve(self, *args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(catalog.Path, "resolve", broken_resolve)
    assert read_icon(static, "addon/img/logo.png") is None


def test_read_card_collects_icon_without_import(tmp_path, monkeypatch):
    pkg = tmp_path / "acmeicon" / "specterext" / "addon"
    pkg.mkdir(parents=True)
    (pkg / "service.py").write_text(
        "raise AssertionError('imported')\n"
        "class AddonService(Service):\n"
        "    id = 'addon'\n"
        "    devstatus = 'prod'\n"
        "    icon = 'addon/img/logo.png'\n"
        "    optionality = ServiceOptionality.opt_out\n"
    )
    (pkg / "static" / "addon" / "img").mkdir(parents=True)
    (pkg / "static" / "addon" / "img" / "logo.png").write_bytes(PNG)
    monkeypatch.syspath_prepend(str(tmp_path))
    card = read_card("acmeicon.specterext.addon.service")
    assert card is not None
    assert card.icon is None
    assert card.catalog_icon == (PNG, "image/png")
    assert card.optionality == "opt_out"


def test_frozen_card_requires_exact_bundled_module(tmp_path, monkeypatch):
    package = tmp_path / "acme-frozen"
    package.mkdir()
    (package / "__init__.py").write_text("raise AssertionError('parent imported')")
    source = package / "service.py"
    source.write_text(
        "raise AssertionError('service imported')\n"
        "class Addon(Extension):\n"
        "    id = 'addon'\n"
        "    devstatus = devstatus_prod\n"
        "    icon = 'logo.png'\n"
        "    unrelated = 'not catalog data'\n"
    )
    (package / "static").mkdir()
    (package / "static/logo.png").write_bytes(PNG)
    monkeypatch.syspath_prepend(str(tmp_path))
    module = "acme-frozen.service"
    expected = read_card(module)
    assert expected is not None
    assert expected.catalog_icon == (PNG, "image/png")
    manifest = tmp_path / catalog.CATALOG_FILE
    catalog.write_catalog(manifest, [module])
    assert "not catalog data" not in manifest.read_text()
    py_compile.compile(str(source), cfile=str(source.with_suffix(".pyc")), doraise=True)
    source.unlink()
    assert read_card(module) is None
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert read_card(module) == expected
    assert read_card("other.service") is None
    assert module not in sys.modules and "acme-frozen" not in sys.modules
    source.write_text("class Other(Service):\n    id='other'\n    devstatus='prod'")
    manifest.write_text("{")
    assert read_card(module) is None
    manifest.unlink()
    assert read_card(module) is None


def test_missing_configured_card_warns_during_build(tmp_path, caplog):
    manifest = tmp_path / catalog.CATALOG_FILE
    catalog.write_catalog(manifest, ["missing_package.service"])
    assert json.loads(manifest.read_text()) == {}
    assert "missing_package.service has no catalog card" in caplog.text


def test_invalid_optionality_rejected_in_source_and_frozen_manifest(
    tmp_path, monkeypatch
):
    pkg = tmp_path / "acme_optionality"
    pkg.mkdir()
    source = pkg / "service.py"
    source.write_text(
        "class Addon(Extension):\n"
        "    id = 'addon'\n"
        "    devstatus = 'prod'\n"
        "    optionality = 'unexpected'\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    module = "acme_optionality.service"
    assert read_card(module) is None
    source.write_text(
        source.read_text().replace("    optionality = 'unexpected'\n", "")
    )
    assert read_card(module).optionality == "opt_in"
    manifest = tmp_path / catalog.CATALOG_FILE
    catalog.write_catalog(manifest, [module])
    entries = json.loads(manifest.read_text())
    entries[module]["optionality"] = "unexpected"
    manifest.write_text(json.dumps(entries))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert read_card(module) is None


def test_frozen_icon_drops_malformed_image_but_keeps_card(
    tmp_path, monkeypatch, caplog
):
    module = "acme.icon.service"
    manifest = tmp_path / catalog.CATALOG_FILE
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    base = {"id": "addon", "devstatus": "prod"}
    for image in (
        [PNG.hex(), "text/html"],
        ["00" * (catalog.MAX_ICON_BYTES + 1), "image/png"],
        ["not-hex", "image/png"],
        ["00"],
        [None, "image/png"],
        ["", "image/png"],
    ):
        manifest.write_text(json.dumps({module: {**base, "image": image}}))
        card = read_card(module)
        assert card is not None
        assert card.id == "addon"
        assert card.catalog_icon is None
    assert caplog.text.count("Invalid frozen catalog icon") == 6


def test_catalog_icon_route(app_no_node):
    app = app_no_node
    manager = app.specter.service_manager
    manager._catalog_only["iconaddon"] = SimpleNamespace(
        id="iconaddon", catalog_icon=(b"<svg/>", "image/svg+xml")
    )
    manager._catalog_only["noicon"] = SimpleNamespace(id="noicon", catalog_icon=None)
    try:
        with app.test_client() as client:
            response = client.get("/services/catalog-icon/iconaddon")
            assert response.status_code == 200
            assert response.data == b"<svg/>"
            assert response.headers["Content-Type"] == "image/svg+xml"
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert "sandbox" in response.headers["Content-Security-Policy"]
            assert client.get("/services/catalog-icon/noicon").status_code == 404
            assert client.get("/services/catalog-icon/unknown").status_code == 404
    finally:
        manager._catalog_only.pop("iconaddon", None)
        manager._catalog_only.pop("noicon", None)


def test_restart_pending_lists_unapplied_selection():
    from cryptoadvance.specter.services.controller import restart_pending

    enabled = {"newaddon", "devhelp"}
    manager = SimpleNamespace(
        _catalog_only={
            "newaddon": SimpleNamespace(id="newaddon", name="New Addon"),
            "offaddon": SimpleNamespace(id="offaddon", name="Off Addon"),
        },
        services={
            "oldaddon": SimpleNamespace(id="oldaddon", name="Old Addon"),
            "liveaddon": SimpleNamespace(id="liveaddon", name="Live Addon"),
            "devhelp": SimpleNamespace(id="devhelp", name="Devhelp"),
        },
        _extension_modules={
            "newaddon": "acme.newaddon.service",
            "offaddon": "acme.offaddon.service",
            "oldaddon": "acme.oldaddon.service",
            "liveaddon": "acme.liveaddon.service",
            "devhelp": "cryptoadvance.specterext.devhelp.service",
        },
        extension_enabled=lambda ext_id: ext_id in enabled | {"liveaddon"},
    )
    # enabled but not loaded, and loaded but disabled; core services never
    assert restart_pending(manager) == ["New Addon", "Old Addon"]
    enabled.add("oldaddon")
    manager._catalog_only.pop("newaddon")
    assert restart_pending(manager) == []


def test_github_link_from_metadata():
    from email.message import Message

    from cryptoadvance.specter.services.catalog import _github_link

    def meta(home=None, *project_urls):
        msg = Message()
        if home:
            msg["Home-page"] = home
        for url in project_urls:
            msg["Project-URL"] = url
        return msg

    expected = (
        "https://github.com/stepansnigirev/specterext-exfund",
        "stepansnigirev/specterext-exfund",
    )
    assert (
        _github_link(
            meta(
                "https://github.com/stepansnigirev/specterext-exfund",
                "Bug Tracker, https://github.com/stepansnigirev/specterext-exfund/issues",
            )
        )
        == expected
    )
    assert (
        _github_link(
            meta(
                None,
                "Homepage, https://github.com/stepansnigirev/specterext-exfund.git",
            )
        )
        == expected
    )
    assert _github_link(meta("https://example.com/addon")) is None
    assert _github_link(meta("javascript:alert(1)//github.com/a/b")) is None
    assert _github_link(meta("http://github.com/a/b")) is None
    assert _github_link(meta()) is None


def test_repo_link_core_and_unknown():
    from cryptoadvance.specter.services.catalog import SPECTER_REPO, repo_link

    assert repo_link("cryptoadvance.specterext.devhelp.service") == SPECTER_REPO
    assert repo_link("nonexistent_pkg_xyz.specterext.addon.service") is None
    assert repo_link(None) is None
