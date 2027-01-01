"""Regression tests for extensions with optional chooser metadata."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from cryptoadvance.specter.managers.service_manager import ExtensionManager
from cryptoadvance.specter.services.service import Extension


class PluginChooserDefaultsTest(unittest.TestCase):
    def extension(self, status, icon=None, priority=None):
        extension_type = type("TestExtension", (Extension,), {"devstatus": status})
        extension = extension_type.__new__(extension_type)
        extension.id = status
        extension.name = (
            status + " without icon" if icon is None else status + " with icon"
        )
        extension.desc = "Test extension"
        extension.icon = icon
        if priority is not None:
            extension.sort_priority = priority
        return extension

    def test_services_sorted_accepts_missing_priority(self):
        manager = ExtensionManager.__new__(ExtensionManager)
        manager._services = {
            "default": self.extension("alpha"),
            "first": self.extension("prod", "logo.png", -1),
            "last": self.extension("beta", "logo.png", 1),
        }
        self.assertEqual(
            [extension.id for extension in manager.services_sorted],
            ["prod", "alpha", "beta"],
        )

    def test_chooser_renders_missing_icons_in_every_section(self):
        manager = ExtensionManager.__new__(ExtensionManager)
        extensions = [self.extension(status) for status in ("prod", "beta", "alpha")]
        extensions.append(self.extension("prod", "logo.png"))
        manager._services = {
            str(n): extension for n, extension in enumerate(extensions)
        }
        templates = (
            Path(__file__).resolve().parents[1] / "src/cryptoadvance/specter/templates"
        )
        env = Environment(
            loader=ChoiceLoader(
                [
                    DictLoader({"base.jinja": "{% block main %}{% endblock %}"}),
                    FileSystemLoader(str(templates)),
                ]
            )
        )
        filenames = []

        def url_for(endpoint, **kwargs):
            if endpoint == "static" or endpoint.endswith(".static"):
                filename = kwargs.get("filename")
                if filename is None:
                    raise ValueError("a static filename is required")
                filenames.append((endpoint, filename))
                return "/" + endpoint + "/" + filename
            return "/" + endpoint

        page = env.get_template("services/choose.jinja").render(
            services=manager.services_sorted,
            selected_services=["prod", "beta", "alpha"],
            is_login_disabled=False,
            url_for=url_for,
            _=lambda text: text,
        )
        for status in ("prod", "beta", "alpha"):
            self.assertRegex(
                page,
                re.compile(
                    r'<img src="/static/img/ghost.png"[^>]*>\s*'
                    r'<div class="plugin_name text-lg[^"]*">'
                    + status
                    + r" without icon",
                    re.DOTALL,
                ),
            )
        self.assertIn(("prod_endpoint.static", "logo.png"), filenames)
        # Loaded extensions link to their page again (regression in #2794).
        for status in ("prod", "beta", "alpha"):
            self.assertIn(f'<a href="/{status}_endpoint.index" class="block"', page)

    def test_disabled_loaded_addon_has_no_page_link_and_menu_has_no_js_fallback(self):
        templates = (
            Path(__file__).resolve().parents[1] / "src/cryptoadvance/specter/templates"
        )
        env = Environment(loader=FileSystemLoader(str(templates)))
        template = env.from_string(
            "{% from 'services/components/plugin_card.jinja' import selectable_plugin_card with context %}"
            "{{ selectable_plugin_card(card, selected, False, internal) }}"
        )
        card = SimpleNamespace(
            id="addon",
            name="Addon",
            desc="Test extension",
            icon=None,
            catalog_only=False,
            catalog_icon=None,
        )
        context = dict(
            card=card,
            url_for=lambda endpoint, **kwargs: "/" + endpoint,
            _=lambda text: text,
            csrf_token=lambda: "csrf",
            repo_links={},
        )
        disabled = template.render(**context, selected=[], internal=[], menu_state={})
        assert 'data-cy="plugin-link-addon"' not in disabled
        enabled = template.render(
            **context, selected=["addon"], internal=[], menu_state={"addon": True}
        )
        assert 'data-cy="plugin-link-addon"' in enabled
        assert "<noscript><button" in enabled
        internal = template.render(
            **context, selected=[], internal=["addon"], menu_state={}
        )
        assert 'data-cy="plugin-link-addon"' in internal


if __name__ == "__main__":
    unittest.main()
