import pytest

from app.state import Outcome, Reason, StateError, StateMachine


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make(tmp_path, clock):
    def build(**kwargs):
        options = {"ttl": 900, "cooldown": 300, "max_active": 2, "clock": clock}
        return StateMachine(tmp_path / "data" / "state.json", **(options | kwargs))

    return build


def flips(result):
    return [(s.service, s.active, s.reason) for s in result.switches]


def test_firing_activates_once(make):
    m = make()
    first = m.fire("payment", "a")
    assert first.outcome is Outcome.ACTIVATED
    assert flips(first) == [("payment", True, Reason.ALERT)]
    repeat = m.fire("payment", "a")
    assert repeat.outcome is Outcome.ALREADY_ACTIVE
    assert repeat.switches == ()
    assert list(m.active()) == ["payment"]


def test_resolved_reverts(make, clock):
    m = make()
    m.fire("payment", "a")
    clock.now += 60
    result = m.resolve("payment", "a")
    assert result.outcome is Outcome.DEACTIVATED
    assert flips(result) == [("payment", False, Reason.RESOLVED)]
    assert result.switches[0].since == 1000
    assert m.active() == {}


def test_resolve_waits_for_every_alert(make):
    m = make()
    m.fire("payment", "a")
    m.fire("payment", "b")
    assert m.resolve("payment", "a").outcome is Outcome.STILL_FIRING
    assert m.resolve("payment", "unknown").outcome is Outcome.STILL_FIRING
    assert m.resolve("payment", "b").outcome is Outcome.DEACTIVATED


def test_resolve_of_inactive_service(make):
    assert make().resolve("payment", "a").outcome is Outcome.NOT_ACTIVE


def test_ttl_reverts_and_repeats_do_not_extend_it(make, clock):
    m = make()
    m.fire("payment", "a")
    clock.now += 899
    m.fire("payment", "a")
    assert m.tick().switches == ()
    clock.now += 1
    assert flips(m.tick()) == [("payment", False, Reason.TTL)]
    assert m.tick().switches == ()


def test_expiry_is_reported_by_any_operation(make, clock):
    m = make()
    m.fire("payment", "a")
    clock.now += 900
    result = m.fire("cart", "b")
    assert flips(result) == [("payment", False, Reason.TTL), ("cart", True, Reason.ALERT)]


@pytest.mark.parametrize("end", ["resolve", "manual", "ttl"])
def test_cooldown_after_every_kind_of_revert(make, clock, end):
    m = make()
    m.fire("payment", "a")
    if end == "resolve":
        m.resolve("payment", "a")
    elif end == "manual":
        m.deactivate("payment")
    else:
        clock.now += 900
        m.tick()
    clock.now += 299
    assert m.fire("payment", "a").outcome is Outcome.COOLDOWN
    clock.now += 1
    assert m.fire("payment", "a").outcome is Outcome.ACTIVATED


def test_cap_limits_concurrent_services(make):
    m = make()
    m.fire("payment", "a")
    m.fire("cart", "b")
    rejected = m.fire("checkout", "c")
    assert rejected.outcome is Outcome.CAP_REACHED
    assert rejected.switches == ()
    m.resolve("cart", "b")
    assert m.fire("checkout", "c").outcome is Outcome.ACTIVATED


def test_manual_deactivate_ignores_firing_alerts(make):
    m = make()
    assert m.deactivate("payment").outcome is Outcome.NOT_ACTIVE
    m.fire("payment", "a")
    m.fire("payment", "b")
    assert flips(m.deactivate("payment")) == [("payment", False, Reason.MANUAL)]


def test_restart_keeps_ttl_alerts_and_cooldown(make, clock):
    m = make()
    m.fire("payment", "a")
    m.fire("cart", "b")
    m.resolve("cart", "b")
    before = m.active()

    clock.now += 100
    restarted = make(ttl=5000)
    assert restarted.active() == before  # the original expiry stands
    assert restarted.fire("cart", "b").outcome is Outcome.COOLDOWN
    clock.now += 800
    assert flips(restarted.tick()) == [("payment", False, Reason.TTL)]
    assert make().active() == {}


def test_restart_after_ttl_passed_during_downtime(make, clock):
    make().fire("payment", "a")
    clock.now += 900 + 300
    restarted = make()
    assert flips(restarted.tick()) == [("payment", False, Reason.TTL)]
    # The cooldown ran from the expiry, so it is already over.
    assert restarted.fire("payment", "a").outcome is Outcome.ACTIVATED


@pytest.mark.parametrize("content", ["", "{", "[]", '{"active": {"x": {}}, "cooldowns": {}}'])
def test_unreadable_state_file_is_an_error(make, tmp_path, content):
    path = tmp_path / "data" / "state.json"
    path.parent.mkdir()
    path.write_text(content)
    with pytest.raises(StateError):
        make()


def test_failed_save_changes_nothing(make, monkeypatch):
    m = make()

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr("app.state.os.replace", fail)
    with pytest.raises(OSError):
        m.fire("payment", "a")
    assert m.active() == {}


def test_active_returns_a_copy(make):
    m = make()
    m.fire("payment", "a")
    m.active()["payment"]["alerts"].clear()
    assert m.active()["payment"]["alerts"] == ["a"]


@pytest.mark.parametrize("bad", [{"ttl": 0}, {"cooldown": -1}, {"max_active": 0}])
def test_invalid_limits(make, bad):
    with pytest.raises(ValueError):
        make(**bad)
