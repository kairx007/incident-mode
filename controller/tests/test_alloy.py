import hashlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import alloy

TEMPLATE = alloy.TEMPLATE.read_text()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A fake Alloy that answers reloads with the queued statuses, then 200."""
    monkeypatch.setattr(alloy, "RETRY_DELAY", 0)
    template = tmp_path / "config.alloy.tmpl"
    template.write_text(TEMPLATE)
    config = tmp_path / "rendered" / "config.alloy"
    statuses, loaded, running = [], [], [""]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            status = statuses.pop(0) if statuses else 200
            loaded.append((status, alloy.current_services(config)))
            if status == 200:
                running[0] = config.read_text()
            elif status == "stale":  # accepted, but read a cut-short file
                status, running[0] = 200, config.read_text()[:100]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"bad config")

        def do_GET(self):
            digest = hashlib.sha256(running[0].encode()).hexdigest()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f'alloy_config_hash{{sha256="{digest}"}} 1\n'.encode())

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    class World:
        pass

    world = World()
    world.config, world.statuses, world.loaded = config, statuses, loaded
    world.apply = lambda services: alloy.apply(
        services,
        template=template,
        config=config,
        url=f"http://127.0.0.1:{http.server_port}",
    )
    yield world
    http.shutdown()
    http.server_close()


def test_normal_mode_has_no_incident_rules():
    text = alloy.render(TEMPLATE, set())
    assert 'name = "incident"' not in text
    assert 'resource.attributes["service.name"]' not in text


def test_incident_services_keep_all_traces_and_log_levels():
    text = alloy.render(TEMPLATE, {"payment", "checkout"})
    assert 'values = ["checkout", "payment"]' in text
    assert (
        'SEVERITY_NUMBER_INFO and resource.attributes["service.name"] != "checkout"'
        ' and resource.attributes["service.name"] != "payment"`' in text
    )


@pytest.mark.parametrize("name", ['a"b', "a`b", "a b", "a\nb", "a,b", ""])
def test_unsafe_names_are_refused(name):
    with pytest.raises(ValueError):
        alloy.render(TEMPLATE, {name})


def test_apply_writes_reloads_and_switches_back(server):
    server.apply({"payment"})
    assert alloy.current_services(server.config) == {"payment"}
    server.apply(frozenset())
    assert alloy.current_services(server.config) == set()
    assert server.loaded == [(200, {"payment"}), (200, set())]


def test_rejected_reload_restores_the_last_good_config(server):
    server.apply({"payment"})
    good = server.config.read_text()
    server.statuses.extend([400] * alloy.ATTEMPTS)
    with pytest.raises(alloy.ApplyError, match="bad config"):
        server.apply({"checkout"})
    assert server.config.read_text() == good
    assert server.loaded[-1] == (200, {"payment"})


def test_reports_when_the_restore_fails_too(server):
    server.apply({"payment"})
    server.statuses.extend([400] * 2 * alloy.ATTEMPTS)
    with pytest.raises(alloy.ApplyError, match="also failed"):
        server.apply(set())
    assert alloy.current_services(server.config) == {"payment"}


@pytest.mark.parametrize("glitch", [400, "stale"])
def test_retries_a_reload_that_did_not_load_the_new_file(server, glitch):
    server.statuses.append(glitch)
    server.apply({"payment"})
    assert len(server.loaded) == 2


def test_unreachable_alloy_leaves_the_file_unchanged(tmp_path):
    config = tmp_path / "config.alloy"
    config.write_text("old")
    with pytest.raises(alloy.ApplyError):
        alloy.apply({"payment"}, config=config, url="http://127.0.0.1:1")
    assert config.read_text() == "old"
