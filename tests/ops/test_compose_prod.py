"""`compose.prod.yaml` keeps ADR-0023's invariants (ticket #221): only Caddy's 443 is published,
images come by digest, `migrate` finishes before `app`, and every service is hardened."""

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICES = ("db", "migrate", "app", "ingest", "caddy", "alloy")
LONG_RUNNING = ("db", "app", "ingest", "caddy", "alloy")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / "compose.prod.yaml").read_text())
    return loaded


@pytest.fixture(scope="module")
def services(compose: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = compose["services"]
    return found


def test_has_its_own_project_name(compose: dict[str, Any]) -> None:
    """Without it the stack shares the `ai-trainer` project with `make start` and replaces its
    containers."""
    assert compose["name"] == "ai-trainer-prod"


def test_runs_exactly_the_six_services(services: dict[str, Any]) -> None:
    assert sorted(services) == sorted(SERVICES)


def test_only_caddy_publishes_a_port(services: dict[str, Any]) -> None:
    published = {name: svc["ports"] for name, svc in services.items() if "ports" in svc}
    assert published == {"caddy": ["443:443"]}


def test_nothing_is_built_on_the_server(services: dict[str, Any]) -> None:
    assert all("build" not in svc for svc in services.values())


@pytest.mark.parametrize("name", ["db", "caddy", "alloy"])
def test_third_party_images_are_pinned_by_digest(services: dict[str, Any], name: str) -> None:
    image = services[name]["image"]
    assert re.fullmatch(r"[a-z0-9./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image), image
    # A literal: no variable in an env file can swap it.
    assert "$" not in image


def test_every_service_and_network_is_written_out_here(compose: dict[str, Any]) -> None:
    """These tests read this file only, so nothing may add a service, a port or a network to
    it from elsewhere: `include` and `extends` pull in other files, and a network's `name`
    or `external` can make `egress` the real `edge` (ADR-0030 invariant 2)."""
    assert "include" not in compose
    for name, svc in compose["services"].items():
        assert "extends" not in svc, name
    for name, network in compose["networks"].items():
        assert not {"name", "external"} & set(network or {}), name


@pytest.mark.parametrize("name", SERVICES)
def test_no_service_shares_the_hosts_namespaces_or_runs_privileged(
    services: dict[str, Any], name: str
) -> None:
    svc = services[name]
    assert not svc.get("privileged", False)
    for key in ("network_mode", "pid", "ipc", "userns_mode"):
        assert key not in svc, key


@pytest.mark.parametrize("name", ["migrate", "app", "ingest"])
def test_app_image_comes_from_the_environment(services: dict[str, Any], name: str) -> None:
    assert services[name]["image"].startswith("${APP_IMAGE:?")


def test_migrate_upgrades_to_head_once(services: dict[str, Any]) -> None:
    migrate = services["migrate"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["restart"] == "no"
    assert migrate["depends_on"]["db"]["condition"] == "service_healthy"


def _longest_chat_call() -> float:
    from ai_trainer.settings import Settings

    # Inspect class defaults and the shipped example, independently of the host's .env.
    example = dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    )
    timeouts = []
    for name, field in Settings.model_fields.items():
        if name.endswith("_call_timeout_seconds"):
            for value in (field.default, example[name.upper()]):
                if value:
                    timeouts.append(float(value))
    return max(timeouts)


def test_app_stop_grace_exceeds_chat_call_timeout(services: dict[str, Any]) -> None:
    grace = services["app"]["stop_grace_period"]
    assert re.fullmatch(r"[0-9]+s", grace)
    assert int(grace[:-1]) >= _longest_chat_call() + 30 + 15


def test_uvicorn_shutdown_timeout_fits_app_stop_grace(services: dict[str, Any]) -> None:
    [cmd] = re.findall(r"^CMD (.+)$", (ROOT / "Dockerfile").read_text(), re.MULTILINE)
    argv = json.loads(cmd)
    assert argv[0] == "uvicorn"
    assert "command" not in services["app"]
    timeout = int(argv[argv.index("--timeout-graceful-shutdown") + 1])
    assert _longest_chat_call() + 30 <= timeout
    assert timeout + 15 <= int(services["app"]["stop_grace_period"].removesuffix("s"))


def test_app_starts_only_after_migrate_succeeded(services: dict[str, Any]) -> None:
    assert services["app"]["depends_on"]["migrate"] == {
        "condition": "service_completed_successfully"
    }


@pytest.mark.parametrize("name", LONG_RUNNING)
def test_long_running_services_restart_unless_stopped(services: dict[str, Any], name: str) -> None:
    assert services[name]["restart"] == "unless-stopped"


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_is_hardened(services: dict[str, Any], name: str) -> None:
    svc = services[name]
    assert svc["deploy"]["resources"]["limits"]["memory"]
    assert svc["logging"]["driver"] == "json-file"
    assert {"max-size", "max-file"} <= set(svc["logging"]["options"])
    assert "no-new-privileges:true" in svc["security_opt"]
    assert svc["cap_drop"] == ["ALL"]


def test_only_caddy_may_bind_a_privileged_port(services: dict[str, Any]) -> None:
    assert services["caddy"]["cap_add"] == ["NET_BIND_SERVICE"]
    assert "NET_BIND_SERVICE" not in services["db"].get("cap_add", [])
    assert all("cap_add" not in services[name] for name in ("migrate", "app", "ingest", "alloy"))


def test_database_password_comes_from_its_own_env_file(services: dict[str, Any]) -> None:
    """The password stays out of `.env`'s keys, so the `.env.example`↔`Settings` parity test
    stays strict (ADR-0023)."""
    db = services["db"]
    assert db["env_file"] == ["${CONFIG_DIR:-.}/db.env"]
    assert "POSTGRES_PASSWORD" not in db.get("environment", {})


def test_database_is_reachable_only_on_the_internal_network(compose: dict[str, Any]) -> None:
    assert compose["services"]["db"]["networks"] == ["backend"]
    assert compose["networks"]["backend"]["internal"] is True


def test_app_trusts_proxy_headers_only_from_the_edge_subnet(compose: dict[str, Any]) -> None:
    subnet = compose["networks"]["edge"]["ipam"]["config"][0]["subnet"]
    allowed = compose["services"]["app"]["environment"]["FORWARDED_ALLOW_IPS"]
    assert allowed == subnet
    assert ipaddress.ip_network(subnet).is_private
    # `metrics` is shared with Alloy only, so Docker's DNS can't hand Caddy the app's address on
    # another network, from which Uvicorn would not trust X-Forwarded-* (#273).
    assert sorted(compose["services"]["caddy"]["networks"]) == ["edge", "metrics"]


def test_caddy_mounts_the_caddyfile_and_the_certificates(services: dict[str, Any]) -> None:
    volumes = services["caddy"]["volumes"]
    assert "./deploy/Caddyfile:/etc/caddy/Caddyfile:ro" in volumes
    assert "${CONFIG_DIR:-.}/certs:/etc/caddy/certs:ro" in volumes


def test_caddyfile_requires_the_aop_client_certificate_and_sets_hsts() -> None:
    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text()
    assert "tls /etc/caddy/certs/origin.pem /etc/caddy/certs/origin-key.pem" in caddyfile
    assert "trust_pool file /etc/caddy/certs/aop-ca.pem" in caddyfile
    # The only mode line. A second one, or a weaker mode, must not slip in beside it.
    mode_lines = [
        line.strip() for line in caddyfile.splitlines() if line.strip().startswith("mode ")
    ]
    assert mode_lines == ["mode require_and_verify"]
    assert 'Strict-Transport-Security "max-age=31536000"' in caddyfile
    assert "reverse_proxy app:8000" in caddyfile
    assert "request_body @small_body {\n\t\tmax_size 256KiB" in caddyfile
    # Only 443/tcp is published, so HTTP/3 must not be advertised.
    assert "protocols h1 h2" in caddyfile


def test_only_the_knowledge_upload_and_the_machine_photo_get_a_larger_body() -> None:
    """ADR-0029 as amended at #422 and ADR-0037 (#678): two routes get a larger body cap, and the
    three matchers exclude each other, so the 256 KiB cap can't also apply to either. `caddy adapt`
    reads them as `max_size: 100000000` on `POST /admin/knowledge/sources`, `2000000` on
    `POST /c/<id>/photos` and `262144` on two separate `not`s of those."""
    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text()
    assert "@knowledge_upload {\n\t\tmethod POST\n\t\tpath /admin/knowledge/sources\n\t}" in (
        caddyfile
    )
    assert ("@machine_photo {\n\t\tmethod POST\n\t\tpath_regexp ^/c/[^/]+/photos$\n\t}") in (
        caddyfile
    )
    # Two `not` blocks: one `not` holding both routes would negate their AND.
    assert (
        "@small_body {\n\t\tnot {\n\t\t\tmethod POST\n"
        "\t\t\tpath /admin/knowledge/sources\n\t\t}\n"
        "\t\tnot {\n\t\t\tmethod POST\n"
        "\t\t\tpath_regexp ^/c/[^/]+/photos$\n\t\t}\n\t}"
    ) in caddyfile
    assert "request_body @knowledge_upload {\n\t\tmax_size 100MB\n\t}" in caddyfile
    assert "request_body @machine_photo {\n\t\tmax_size 2MB\n\t}" in caddyfile
    assert "request_body @small_body {\n\t\tmax_size 256KiB\n\t}" in caddyfile
    # No other, unmatched `request_body` that would cap the uploads too.
    directives = [
        line.strip() for line in caddyfile.splitlines() if line.strip().startswith("request_body")
    ]
    assert directives == [
        "request_body @knowledge_upload {",
        "request_body @machine_photo {",
        "request_body @small_body {",
    ]


@pytest.mark.parametrize(
    ("path", "photo_route"),
    [
        ("/c/abc/photos", True),
        ("/c/0b9e2f1a-1c2d-4e5f-8a9b-0c1d2e3f4a5b/photos", True),
        ("/c/abc/photos/x", False),
        ("/c//photos", False),
        ("/c/a/b/photos", False),
        ("/x/c/abc/photos", False),
        ("/c/abc/photos/", False),
    ],
)
def test_the_machine_photo_regexp_matches_only_the_photo_route(
    path: str, photo_route: bool
) -> None:
    # Caddy's path_regexp is Go RE2; this pattern reads the same in Python's `re`.
    assert bool(re.search(r"^/c/[^/]+/photos$", path)) is photo_route


def test_the_largest_upload_setting_fits_under_caddys_cap_with_the_form_around_it() -> None:
    from ai_trainer.settings import Settings

    ceiling_mb = next(
        meta.le
        for meta in Settings.model_fields["knowledge_max_upload_mb"].metadata
        if hasattr(meta, "le")
    )
    # The other fields and the multipart framing are a few kilobytes; leave a full megabyte.
    assert ceiling_mb * 1024 * 1024 + 1_000_000 <= 100_000_000


def test_the_largest_machine_photo_setting_fits_under_caddys_2_mb_with_the_form() -> None:
    from ai_trainer.settings import Settings
    from ai_trainer.web.chat.photo_upload import FORM_OVERHEAD_BYTES

    ceiling = next(
        meta.le
        for meta in Settings.model_fields["machine_photo_max_bytes"].metadata
        if hasattr(meta, "le")
    )
    # The route reads up to the photo cap plus the form overhead, which Caddy must let through.
    assert ceiling + FORM_OVERHEAD_BYTES <= 2_000_000


def test_alloy_is_never_on_edge_and_publishes_nothing(compose: dict[str, Any]) -> None:
    """ADR-0030 invariant 2: the edge subnet is trusted for X-Forwarded-*, because Caddy is its
    only other member, and Alloy listens for the app only."""
    alloy = compose["services"]["alloy"]
    assert sorted(alloy["networks"]) == ["backend", "egress", "metrics", "telemetry"]
    assert "ports" not in alloy
    assert "expose" not in alloy
    assert "network_mode" not in alloy


def test_only_the_app_and_alloy_share_the_internal_telemetry_network(
    compose: dict[str, Any],
) -> None:
    """With the ingest worker, which sends its traces there (#826)."""
    assert compose["networks"]["telemetry"]["internal"] is True
    members = sorted(
        name for name, svc in compose["services"].items() if "telemetry" in svc["networks"]
    )
    assert members == ["alloy", "app", "ingest"]
    assert "internal" not in compose["networks"]["egress"]
    assert [n for n, s in compose["services"].items() if "egress" in s["networks"]] == ["alloy"]


def test_alloy_reads_its_config_and_the_docker_socket_read_only(services: dict[str, Any]) -> None:
    volumes = services["alloy"]["volumes"]
    assert "./deploy/alloy/config.alloy:/etc/alloy/config.alloy:ro" in volumes
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in volumes
    sockets = [v for v in volumes if "docker.sock" in v]
    assert sockets == ["/var/run/docker.sock:/var/run/docker.sock:ro"]
    assert services["alloy"]["command"][:2] == ["run", "/etc/alloy/config.alloy"]


def test_alloy_stores_its_positions_where_root_may_write(services: dict[str, Any]) -> None:
    """With every capability dropped, root can't enter the image's /var/lib/alloy (its `alloy`
    user's, mode 770), and Alloy would crash-loop on start."""
    alloy = services["alloy"]
    (storage,) = [a for a in alloy["command"] if a.startswith("--storage.path=")]
    path = storage.split("=", 1)[1]
    assert not path.startswith("/var/lib/alloy")
    assert f"alloy_data:{path}" in alloy["volumes"]


def test_alloy_alone_reads_the_grafana_cloud_env_file_and_may_start_without_it(
    services: dict[str, Any],
) -> None:
    """ADR-0030 invariants 1 and 5: only Alloy holds the credentials, and a missing file leaves
    telemetry off rather than failing a deploy."""
    assert services["alloy"]["env_file"] == [
        {"path": "${CONFIG_DIR:-.}/alloy.env", "required": False}
    ]
    for name, svc in services.items():
        if name != "alloy":
            assert "alloy.env" not in str(svc.get("env_file", []))


def test_the_app_exports_its_telemetry_to_alloy(services: dict[str, Any]) -> None:
    environment = services["app"]["environment"]
    assert environment["OTEL_ENABLED"] == "true"
    assert environment["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://alloy:4318"


def test_the_app_reports_production_and_the_release_tag(services: dict[str, Any]) -> None:
    """#293: `deployment.environment` and `service.version` on every span (ADR-0030). Set here,
    not in `.env`, so `.env.example`'s development values can't leak into production. The tag
    comes from RELEASE_TAG, not APP_VERSION: Compose interpolates from the project directory's
    `.env`, which is the app's own and may hold `APP_VERSION=dev`."""
    environment = services["app"]["environment"]
    assert environment["DEPLOYMENT_ENVIRONMENT"] == "production"
    assert environment["APP_VERSION"] == "${RELEASE_TAG:-unknown}"


def test_the_release_tag_is_never_a_settings_key() -> None:
    """Were it one, the app's `.env` could supply the tag through Compose's interpolation."""
    assert "RELEASE_TAG" not in (ROOT / ".env.example").read_text()


@pytest.mark.parametrize(
    "key",
    [
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
        "OTEL_EXPORTER_OTLP_LOGS_HEADERS",
    ],
)
@pytest.mark.parametrize("name", ["migrate", "app", "ingest"])
def test_no_otlp_header_from_env_reaches_the_app(
    services: dict[str, Any], name: str, key: str
) -> None:
    """ADR-0030 invariant 1: `environment` overrides `env_file`, so a Grafana credential left in
    `.env` never reaches either process that reads it. The OTel SDK reads the per-signal
    variables itself, whatever headers the app passes."""
    assert services[name]["environment"][key] == ""


def test_nothing_waits_for_alloy(services: dict[str, Any]) -> None:
    """An Alloy that fails to start never holds up the database, a migration or the app."""
    for svc in services.values():
        assert "alloy" not in svc.get("depends_on", {})


# ADR-0030 (#273): Caddy's metrics only on the `metrics` network, never through 443.


def test_only_caddy_and_alloy_share_the_internal_metrics_network(compose: dict[str, Any]) -> None:
    assert compose["networks"]["metrics"]["internal"] is True
    members = sorted(
        name for name, svc in compose["services"].items() if "metrics" in svc["networks"]
    )
    assert members == ["alloy", "caddy"]
    subnet = ipaddress.ip_network(compose["networks"]["metrics"]["ipam"]["config"][0]["subnet"])
    edge = ipaddress.ip_network(compose["networks"]["edge"]["ipam"]["config"][0]["subnet"])
    assert subnet.is_private
    assert not subnet.overlaps(edge)
    for name in ("caddy", "alloy"):
        address = compose["services"][name]["networks"]["metrics"]["ipv4_address"]
        assert ipaddress.ip_address(address) in subnet
        # Not the bridge's gateway, which routed traffic from other networks arrives from.
        assert ipaddress.ip_address(address) != subnet.network_address + 1


def _caddy_sites() -> dict[str, str]:
    """Each top-level site block of the Caddyfile, by its address."""
    text = (ROOT / "deploy" / "Caddyfile").read_text()
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    sites: dict[str, str] = {}
    address: str | None = None
    body: list[str] = []
    for line in lines:
        if address is None and line.endswith("{") and not line.startswith(("\t", " ")):
            address, body = line[:-1].strip(), []
        elif address is not None and line == "}":
            sites[address] = "\n".join(body)
            address = None
        elif address is not None:
            body.append(line)
    return sites


def test_metrics_are_served_only_on_caddys_metrics_address(compose: dict[str, Any]) -> None:
    caddy = compose["services"]["caddy"]["networks"]["metrics"]["ipv4_address"]
    sites = _caddy_sites()
    metrics_site = f"http://{caddy}:9180"
    assert sorted(sites) == sorted(["", "https://{$SITE_HOST}", metrics_site])
    alloy = compose["services"]["alloy"]["networks"]["metrics"]["ipv4_address"]
    # Alloy's address alone gets the metrics; anyone else a host routes in gets 403.
    assert sites[metrics_site].split() == [
        "bind",
        caddy,
        "@alloy",
        "remote_ip",
        alloy,
        "handle",
        "@alloy",
        "{",
        "metrics",
        "}",
        "handle",
        "{",
        "respond",
        "403",
        "}",
    ]
    assert "metrics" not in sites["https://{$SITE_HOST}"]
    # Global options: metrics collection on. The admin API stays on its default, localhost.
    global_options = sites[""]
    assert "\n\tmetrics" in global_options
    assert "admin" not in global_options
    # Fixed server names, so the `server` label never depends on the order of the sites.
    assert re.search(r"servers :443 \{\s*name public\b", global_options)
    assert re.search(rf"servers {re.escape(caddy)}:9180 \{{\s*name metrics\b", global_options)
    assert global_options.count("protocols h1 h2") == 2


def test_caddys_metrics_port_is_not_published(services: dict[str, Any]) -> None:
    assert all("9180" not in port for port in services["caddy"]["ports"])
    assert "expose" not in services["caddy"]


def test_alloy_mounts_the_host_read_only_for_its_metrics(services: dict[str, Any]) -> None:
    volumes = services["alloy"]["volumes"]
    host = [v for v in volumes if v.split(":")[0] in ("/proc", "/sys", "/")]
    assert len(host) == 3
    for volume in host:
        assert volume.split(":")[2].split(",")[0] == "ro", volume


# ADR-0036 invariant 6 (#462): ingestion runs in its own container, so a crash or a memory
# spike there never stops chat.


def test_ingest_service_runs_the_worker_hardened_off_edge(compose: dict[str, Any]) -> None:
    """Off `edge`, whose subnet Uvicorn trusts for X-Forwarded-*, and on `telemetry` for its
    traces (#826). Alloy collects its stdout through Docker discovery."""
    ingest = compose["services"]["ingest"]
    assert ingest["command"] == ["ai-trainer", "ingest-worker"]
    assert ingest["env_file"] == ["${CONFIG_DIR:-.}/.env"]
    assert ingest["environment"]["LOG_FORMAT"] == "json"
    assert sorted(ingest["networks"]) == ["backend", "ingest_egress", "telemetry"]
    assert "ports" not in ingest
    assert "expose" not in ingest
    # The image's HEALTHCHECK probes the app's :8000, which the worker doesn't serve.
    assert ingest["healthcheck"] == {"disable": True}
    assert ingest["depends_on"] == {
        "db": {"condition": "service_healthy"},
        "migrate": {"condition": "service_completed_successfully"},
    }
    assert "internal" not in compose["networks"]["ingest_egress"]
    members = [n for n, s in compose["services"].items() if "ingest_egress" in s["networks"]]
    assert members == ["ingest"]


def test_ingest_exports_its_traces_to_alloy(services: dict[str, Any]) -> None:
    """#826: under its own service name, so Tempo tells its traces from the app's."""
    environment = services["ingest"]["environment"]
    assert environment["OTEL_ENABLED"] == "true"
    assert environment["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://alloy:4318"
    assert environment["OTEL_SERVICE_NAME"] == "ai-trainer-ingest"
    assert environment["APP_VERSION"] == "${RELEASE_TAG:-unknown}"
    assert environment["DEPLOYMENT_ENVIRONMENT"] == "production"
    assert "telemetry" in services["ingest"]["networks"]


def test_ingest_has_its_own_memory_and_cpu_limits(services: dict[str, Any]) -> None:
    """A document past 768 MiB OOM-kills only this container (2026-11-06: about 32 KiB per chunk
    held, ADR-0036's #462 amendment), and one CPU leaves the other to the app and Postgres."""
    limits = services["ingest"]["deploy"]["resources"]["limits"]
    assert limits == {"memory": "768m", "cpus": "1.0"}
    assert "replicas" not in services["ingest"]["deploy"]
    for name, svc in services.items():
        assert "ingest" not in svc.get("depends_on", {}), name
