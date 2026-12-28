import logging
from functools import wraps

from flask import Blueprint
from flask import current_app as app
from flask import abort, make_response, redirect, render_template, request, url_for
from flask_babel import lazy_gettext as _
from flask_login import current_user, login_required

from ..server_endpoints import flash
from ..services.catalog import repo_link
from ..services.inventory import admin_selection, classify_extension
from ..specter_error import SpecterError

logger = logging.getLogger(__name__)


# This endpoint is just there to share templates between services.
services_endpoint = Blueprint(
    "services_endpoint", __name__, template_folder="templates"
)

# All blueprint from Services are no longer loaded statically but dynamically when the service-class in initialized
# check cryptoadvance.specter.services.service_manager.Service for doing that and
# check cryptoadvance.specter.services/**/manifest for instances of Service-classes and
# check cryptoadvance.specter.services.service_manager.ExtensionManager.services for initialisation of ServiceClasses


def user_secret_decrypted_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if app.config["LOGIN_DISABLED"]:
            # No logins means no password so no user_secret is possible
            flash(
                _(
                    "Service integration requires an authentication method that includes a password"
                )
            )
            return redirect(url_for(f"settings_endpoint.auth"))
        elif not current_user.is_user_secret_decrypted:
            flash(_("Must login again to enable protected Services-related data"))
            # Force re-login; automatically redirects back to calling page
            return app.login_manager.unauthorized()
        else:
            return func(*args, **kwargs)

    return wrapper


def restart_pending(manager):
    """Names of extensions whose selection differs from what this process loaded.

    Enabling only takes effect after a restart (disabled extensions are never
    imported); a disabled extension stays loaded, though gated, until restart.
    """
    pending = [
        card
        for card in manager._catalog_only.values()
        if manager.extension_enabled(card.id)
    ]
    pending += [
        ext
        for ext_id, ext in manager.services.items()
        if classify_extension(manager._extension_modules.get(ext_id), ext_id)
        == "non-internal"
        and not manager.extension_enabled(ext_id)
    ]
    return sorted(getattr(entry, "name", entry.id) for entry in pending)


@services_endpoint.route("/choose", methods=["GET"])
def choose():
    manager = app.specter.service_manager
    return render_template(
        "services/choose.jinja",
        repo_links={
            service_id: repo_link(module)
            for service_id, module in manager._extension_modules.items()
        },
        restart_pending=restart_pending(app.specter.service_manager),
        # Only loaded, enabled plugins can be in the sidebar; map id -> shown.
        menu_state=(
            {
                ext_id: manager.shown_in_menu(current_user, ext)
                for ext_id, ext in manager.services.items()
                if manager.extension_enabled(ext_id) and manager.menu_toggleable(ext)
            }
            if current_user.is_authenticated
            else {}
        ),
        is_login_disabled=app.config["LOGIN_DISABLED"],
        specter=app.specter,
        services=app.specter.service_manager.catalog_sorted,
        selected_services=admin_selection(app.specter.config),
        can_select=(
            current_user.is_authenticated
            and current_user.is_admin
            and not app.config["LOGIN_DISABLED"]
        ),
        internal_services=frozenset(
            service_id
            for service_id, module in app.specter.service_manager._extension_modules.items()
            if classify_extension(module, service_id) == "internal"
        ),
    )


@services_endpoint.route("/choose/<service_id>/menu", methods=["POST"])
@login_required
def set_menu_visibility(service_id):
    """Per-user sidebar visibility. CSRF is checked app-wide by Flask-WTF."""
    manager = app.specter.service_manager
    ext = manager.services.get(service_id)
    if (
        ext is None
        or not manager.extension_enabled(service_id)
        or not manager.menu_toggleable(ext)
    ):
        return "Service cannot be shown in the menu", 404
    # The hidden "0" is always sent; the checkbox adds "1" when ticked.
    if "1" in request.form.getlist("show"):
        current_user.add_service(service_id)
    else:
        current_user.remove_service(service_id)
    return redirect(url_for("services_endpoint.choose"))


@services_endpoint.route("/catalog-icon/<service_id>", methods=["GET"])
def catalog_icon(service_id):
    """Icon of a disabled extension, collected at startup without importing it."""
    card = app.specter.service_manager._catalog_only.get(service_id)
    icon = getattr(card, "catalog_icon", None)
    if icon is None:
        abort(404)
    data, mimetype = icon
    response = make_response(data)
    response.headers["Content-Type"] = mimetype
    response.headers["X-Content-Type-Options"] = "nosniff"
    # An SVG opened directly must not run scripts or load anything.
    response.headers[
        "Content-Security-Policy"
    ] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return response


@services_endpoint.route("/choose/<service_id>/selection", methods=["POST"])
@login_required
def select_service(service_id):
    """Persist the administrator's instance-wide choice without restarting.

    Flask-WTF's application-wide CSRF protection checks this POST before dispatch.
    """
    if app.config["LOGIN_DISABLED"] or not current_user.is_admin:
        return "Administrator authentication is required", 403
    manager = app.specter.service_manager
    if service_id not in manager._extension_modules:
        return "Unknown service", 404
    kind = classify_extension(manager._extension_modules.get(service_id), service_id)
    if kind == "internal":
        return "Core service cannot be selected here", 400
    if kind != "non-internal":
        return "Unclassified service", 403

    action = request.form.get("action")
    if action not in ("enable", "disable"):
        return "Invalid action", 400
    # Discard stale/internal IDs from older configurations before persisting.
    selected = {
        name
        for name in admin_selection(app.specter.config)
        if classify_extension(manager._extension_modules.get(name), name)
        == "non-internal"
    }
    if action == "enable":
        selected.add(service_id)
    else:
        selected.discard(service_id)
    try:
        manager.set_active_services(sorted(selected))
    except SpecterError as error:
        return str(error), 409
    return redirect(url_for("services_endpoint.choose"))


@services_endpoint.route(
    "/associate_addr/<wallet_alias>/<address>", methods=["GET", "POST"]
)
@login_required
@user_secret_decrypted_required
def associate_addr(wallet_alias, address):
    wallet = app.specter.wallet_manager.get_by_alias(wallet_alias)

    if request.method == "POST":
        service_id = request.form["service_id"]
        wallet = app.specter.wallet_manager.get_by_alias(wallet_alias)
        if not app.specter.service_manager.extension_enabled(service_id):
            return "Extension is not enabled for this instance", 403
        service_cls = app.specter.service_manager.get_service(service_id)
        service_cls.reserve_address(wallet=wallet, address=address)
        return redirect(
            url_for("wallets_endpoint.addresses", wallet_alias=wallet_alias)
        )

    addr_obj = wallet.get_address_obj(address=address)

    services = [
        service
        for service in app.specter.service_manager.services.values()
        if app.specter.service_manager.extension_enabled(service.id)
    ]

    return render_template(
        "services/associate_addr.jinja",
        specter=app.specter,
        services=services,
        wallet=wallet,
        addr_obj=addr_obj,
    )
