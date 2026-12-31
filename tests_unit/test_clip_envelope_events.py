"""
The Session clip envelope addresses, dispatched end to end through the
production ClipEnvelopeHandler on the production OSCServer.

Live-free. The fakes encode what was measured against Live 12.4.17 on
2026-12-31 (see clip_envelope.py's docstring); they cannot detect Live behaving
differently in another version. Two of those measurements matter most here:

1. `event.value` is not in the units create_event takes, so FakeEvent.value is
   deliberately wrong and a read that uses it fails.
2. A second event at one time stacks and a third raises, so an `add` that did
   not replace would fail or leave a stray step.
"""

import struct
import sys
import types

import pytest

from .conftest import dispatch, load_clip_envelope_module

ADD = "/live/clip/add/envelope_events"
GET = "/live/clip/get/envelope_events"
REMOVE = "/live/clip/remove/envelope_events"
CLEAR = "/live/clip/clear_envelope"
ALL = (ADD, GET, REMOVE, CLEAR)

#--------------------------------------------------------------------------------
# Arguments that make each address valid after its target.
#--------------------------------------------------------------------------------
VALID_REST = {ADD: (0.0, 0.5), GET: (), REMOVE: (0.0, 1.0), CLEAR: ()}


def f32(value):
    return struct.unpack(">f", struct.pack(">f", value))[0]


class FakeEvent:
    def __init__(self, time, internal):
        self.time = time
        self.internal = internal

    @property
    def value(self):
        return self.internal * 1000.0 + 7.0


class FakeEnvelope:
    def __init__(self, parameter):
        self.parameter = parameter
        self.events = []
        self.fail_on_create = None
        self.created = 0

    def create_event(self, spec):
        time, value = spec
        if self.created == self.fail_on_create:
            raise RuntimeError("Live said no")
        if not self.parameter.min <= value <= self.parameter.max:
            raise ValueError("Value out of bounds.")
        if sum(e.time == time for e in self.events) >= 2:
            raise RuntimeError("Creating more than two events at the same point "
                               "in time is not allowed.")
        self.created += 1
        self.events.append(FakeEvent(time, value))
        self.events.sort(key=lambda e: e.time)

    @staticmethod
    def _check(start, end):
        if start > end:
            raise ValueError("Inverted ranges are not supported.")
        if max(abs(start), abs(end)) > 1e6:
            raise ValueError("Range out of bounds.")

    def events_in_range(self, start, end):
        self._check(start, end)
        return [e for e in self.events if start <= e.time <= end]

    def delete_events_in_range(self, start, end):
        self._check(start, end)
        self.events = [e for e in self.events if not start <= e.time <= end]

    def value_at_time(self, time):
        events = self.events
        if not events:
            return self.parameter.value
        #--------------------------------------------------------------------------------
        # Measured: t and t + 1e-9 are still on the arriving side of a step,
        # t + 1e-6 is on the leaving side.
        #--------------------------------------------------------------------------------
        if time <= events[0].time + 5e-7:
            return events[0].internal
        for a, b in zip(events, events[1:]):
            if time <= b.time + 5e-7:
                if b.time == a.time:
                    return a.internal
                share = min(1.0, (time - a.time) / (b.time - a.time))
                return a.internal + (b.internal - a.internal) * share
        return events[-1].internal

    def contents(self):
        return [(e.time, e.internal) for e in self.events]


class FakeParameter:
    def __init__(self, minimum=0.0, maximum=1.0):
        self.min = minimum
        self.max = maximum
        self.value = 0.85


class FakeClip:
    def __init__(self):
        self.envelopes = {}

    def automation_envelope(self, parameter):
        return self.envelopes.get(id(parameter))

    def create_automation_envelope(self, parameter):
        if id(parameter) in self.envelopes:
            raise RuntimeError("There is already an envelope for the parameter")
        envelope = self.envelopes[id(parameter)] = FakeEnvelope(parameter)
        return envelope

    def clear_envelope(self, parameter):
        self.envelopes.pop(id(parameter), None)


def make_track(clip):
    ns = types.SimpleNamespace
    return ns(
        clip_slots=[ns(clip=clip), ns(clip=None)],
        mixer_device=ns(volume=FakeParameter(),
                        panning=FakeParameter(-1.0, 1.0),
                        sends=[FakeParameter(), FakeParameter()]),
        devices=[ns(parameters=[FakeParameter(), FakeParameter(0.0, 127.0),
                                FakeParameter(0.0, f32(0.1))])])


@pytest.fixture
def module(monkeypatch):
    m = load_clip_envelope_module()
    monkeypatch.setattr(m, "make_envelope_event", lambda time, value: (time, value))
    return m


@pytest.fixture
def clip():
    return FakeClip()


@pytest.fixture
def track(clip):
    return make_track(clip)


@pytest.fixture
def ask(server, receiver, module, track):
    """Dispatch a request and return the params of its one and only datagram."""
    handler = module.ClipEnvelopeHandler(types.SimpleNamespace(osc_server=server))
    handler.song = types.SimpleNamespace(tracks=[track])

    def ask(address, *args):
        dispatch(server, address, *args)
        messages = receiver.drain()
        assert [a for a, _ in messages] == [address]
        return messages[0][1]
    return ask


@pytest.fixture
def volume(clip, track):
    """An existing volume envelope, for tests that start from stored events."""
    return clip.create_automation_envelope(track.mixer_device.volume)


def store(envelope, *events):
    envelope.events = [FakeEvent(t, v) for t, v in events]


def assert_error(reply, identity, *fragments):
    assert reply[:-1] == (*identity, "error")
    for fragment in fragments:
        assert fragment in reply[-1]


#--------------------------------------------------------------------------------
# Registration and target parsing
#--------------------------------------------------------------------------------

def test_registers_exactly_the_four_addresses(server, module):
    before = set(server._callbacks)
    module.ClipEnvelopeHandler(types.SimpleNamespace(osc_server=server))
    assert set(server._callbacks) - before == set(ALL)


@pytest.mark.parametrize("address", ALL)
@pytest.mark.parametrize("target", [("volume",), ("panning",), ("send", 1), ("device", 0, 1)])
def test_every_address_answers_ok_and_echoes_the_target(ask, address, target):
    reply = ask(address, 0, 0, *target, *VALID_REST[address])
    assert reply[:3 + len(target)] == (0, 0, *target, "ok")


def test_target_is_normalised_and_float_indices_are_truncated(ask, clip, track):
    reply = ask(ADD, 0.0, 0.0, "  Device ", 0.0, 1.0, 0.0, 64.0)
    assert reply == (0, 0, "device", 0, 1, "ok", 1)
    assert all(type(reply[i]) is int for i in (0, 1, 3, 4))
    assert clip.automation_envelope(track.devices[0].parameters[1]).contents() == [(0.0, 64.0)]


def test_the_target_picks_the_parameter(ask, clip, track):
    ask(ADD, 0, 0, "send", 1, 0.0, 0.5)
    assert clip.automation_envelope(track.mixer_device.sends[1]) is not None
    assert clip.automation_envelope(track.mixer_device.sends[0]) is None


#--------------------------------------------------------------------------------
# Failures. `ask` asserts one datagram each, so nothing goes to /live/error.
#--------------------------------------------------------------------------------

@pytest.mark.parametrize("address", ALL)
@pytest.mark.parametrize("args, identity, fragment", [
    ((), (), "track_id"),
    ((0,), (), "clip_id"),
    (("x", 0, "volume"), (), "track_id"),
    ((0, float("nan"), "volume"), (), "clip_id"),
    ((1e30, 0, "volume"), (), "track_id"),
    ((0, 0), (0, 0), "volume, panning, send, device"),
    ((0, 0, "filter"), (0, 0), "volume, panning, send, device"),
    ((0, 0, 3), (0, 0), "volume, panning, send, device"),
    ((0, 0, "send"), (0, 0), "send_id"),
    ((0, 0, "send", "a"), (0, 0), "send_id"),
    ((0, 0, "device", 0), (0, 0), "parameter_id"),
    ((9, 0, "volume"), (9, 0, "volume"), "the set has 1"),
    ((-1, 0, "volume"), (-1, 0, "volume"), "the set has 1"),
    ((0, 9, "volume"), (0, 9, "volume"), "the track has 2"),
    ((0, -2, "volume"), (0, -2, "volume"), "the track has 2"),
    ((0, 1, "volume"), (0, 1, "volume"), "no clip at track 0, clip slot 1"),
    ((0, 0, "send", 2), (0, 0, "send", 2), "the track has 2"),
    ((0, 0, "send", -1), (0, 0, "send", -1), "the track has 2"),
    ((0, 0, "device", 1, 0), (0, 0, "device", 1, 0), "the track has 1"),
    ((0, 0, "device", -1, 0), (0, 0, "device", -1, 0), "the track has 1"),
    ((0, 0, "device", 0, 3), (0, 0, "device", 0, 3), "the device has 3"),
    ((0, 0, "device", 0, -1), (0, 0, "device", 0, -1), "the device has 3"),
])
def test_bad_identity_is_answered_in_band(ask, clip, address, args, identity, fragment):
    assert_error(ask(address, *args), identity, fragment)
    assert clip.envelopes == {}


def test_a_refusal_by_live_carries_lives_message(ask, clip, monkeypatch):
    def refuse(parameter):
        raise RuntimeError("Not a session clip or parameter belongs to another track.")
    monkeypatch.setattr(clip, "create_automation_envelope", refuse)
    assert_error(ask(ADD, 0, 0, "volume", 0.0, 0.5), (0, 0, "volume"), "Not a session clip")


def test_rejections_log_below_the_level_the_relay_forwards(ask, caplog):
    with caplog.at_level("DEBUG", logger="abletonosc"):
        ask(GET, 0, 0, "filter")
        ask(GET, 0, 0, "volume")
    levels = [r.levelname for r in caplog.records if GET in r.getMessage()]
    assert levels == ["WARNING", "INFO"]


#--------------------------------------------------------------------------------
# add
#--------------------------------------------------------------------------------

def test_add_creates_the_envelope_and_counts_the_pairs(ask, clip, track):
    assert ask(ADD, 0, 0, "volume", 12.0, 0.75, 4.0, 0.25) == (0, 0, "volume", "ok", 2)
    envelope = clip.automation_envelope(track.mixer_device.volume)
    assert envelope.contents() == [(4.0, 0.25), (12.0, 0.75)]


@pytest.mark.parametrize("rest, fragment", [
    ((), "no events"),
    ((0.0,), "pairs"),
    ((0.0, 0.5, 1.0), "pairs"),
    (("a", 0.5), "time of event 0"),
    ((0.0, 0.5, 1.0, "b"), "value of event 1"),
    ((float("nan"), 0.5), "time of event 0"),
    ((0.0, float("inf")), "value of event 0"),
    ((0.0, 0.5, 100001.0, 0.5), "time of event 1"),
    ((0.0, 0.5, 1.0, 1.5), "value of event 1 out of range: 1.5 is not within 0..1"),
    ((0.0, -0.5), "value of event 0"),
    ((4.0, 0.1, 4.0, 0.2, 4.0, 0.3), "3 events at time 4"),
])
def test_a_rejected_add_changes_nothing(ask, clip, volume, rest, fragment):
    store(volume, (4.0, 0.5))
    assert_error(ask(ADD, 0, 0, "volume", *rest), (0, 0, "volume"), fragment)
    assert volume.contents() == [(4.0, 0.5)]
    #--------------------------------------------------------------------------------
    # And it does not create an envelope where there was none.
    #--------------------------------------------------------------------------------
    assert_error(ask(ADD, 0, 0, "send", 0, *rest), (0, 0, "send", 0))
    assert len(clip.envelopes) == 1


def test_a_maximum_echoed_back_as_float32_is_accepted(ask):
    assert ask(ADD, 0, 0, "device", 0, 2, 0.0, f32(0.1))[-2:] == ("ok", 1)


def test_add_replaces_at_the_named_times_only(ask, volume):
    store(volume, (2.0, 0.5), (4.0, 0.5), (4.0, 0.75), (8.0, 0.5))
    ask(ADD, 0, 0, "volume", 4.0, 0.25)
    assert volume.contents() == [(2.0, 0.5), (4.0, 0.25), (8.0, 0.5)]


def test_resending_an_add_is_idempotent(ask, volume):
    for _ in range(3):
        assert ask(ADD, 0, 0, "volume", 0.0, 0.25, 6.0, 0.25, 6.0, 0.75)[-2:] == ("ok", 3)
    assert volume.contents() == [(0.0, 0.25), (6.0, 0.25), (6.0, 0.75)]


def test_the_replace_tolerance_scales_with_the_time(ask, volume):
    #--------------------------------------------------------------------------------
    # The same 1.5e-6 offset is a separate event at beat 4, and at beat 40 is
    # below what float32 can tell apart from the named time.
    #--------------------------------------------------------------------------------
    assert f32(40.0 + 1.5e-6) == 40.0
    store(volume, (4.0 + 1.5e-6, 0.5), (40.0 + 1.5e-6, 0.5))
    ask(ADD, 0, 0, "volume", 4.0, 0.25, 40.0, 0.25)
    assert volume.contents() == [(4.0, 0.25), (4.0 + 1.5e-6, 0.5), (40.0, 0.25)]


def test_every_delete_runs_before_any_create(ask, volume):
    #--------------------------------------------------------------------------------
    # 0 and 9e-7 share a replace window and 1.8e-6 gets its own, which overlaps
    # it. Deleting per window, between creates, would remove the event at 9e-7.
    #--------------------------------------------------------------------------------
    assert ask(ADD, 0, 0, "volume", 0.0, 0.25, 9e-7, 0.5, 1.8e-6, 0.75)[-2:] == ("ok", 3)
    assert volume.contents() == [(0.0, 0.25), (f32(9e-7), 0.5), (f32(1.8e-6), 0.75)]


def test_a_failure_part_way_through_says_how_much_was_written(ask, volume):
    volume.fail_on_create = 1
    assert_error(ask(ADD, 0, 0, "volume", 0.0, 0.25, 4.0, 0.5, 8.0, 0.5), (0, 0, "volume"),
                 "Live said no", "1 of 3", "may have been changed")


#--------------------------------------------------------------------------------
# get
#--------------------------------------------------------------------------------

def test_get_without_an_envelope_is_ok_and_creates_none(ask, clip):
    assert ask(GET, 0, 0, "volume") == (0, 0, "volume", "ok")
    assert clip.envelopes == {}


def test_get_reads_internal_values_not_event_values(ask, volume):
    store(volume, (0.0, 0.25), (12.0, 0.75))
    reply = ask(GET, 0, 0, "volume")
    assert reply == (0, 0, "volume", "ok", 0.0, 0.25, 12.0, 0.75)
    assert {type(x) for x in reply} <= {int, str, float}


def test_get_reads_both_sides_of_a_step(ask, volume):
    store(volume, (0.0, 0.25), (6.0, 0.25), (6.0, 0.75), (12.0, 0.5))
    reply = ask(GET, 0, 0, "volume")
    assert reply[4:] == pytest.approx((0.0, 0.25, 6.0, 0.25, 6.0, 0.75, 12.0, 0.5), abs=1e-6)


def test_the_step_sample_offset_does_not_scale_with_time(ask, volume):
    #--------------------------------------------------------------------------------
    # At beat 1000 the time tolerance is 1.2e-4. Sampling that far past a step
    # would land an eighth of the way to an event 2**-10 beats later.
    #--------------------------------------------------------------------------------
    store(volume, (1000.0, 0.1), (1000.0, 0.25), (1000.0 + 2.0 ** -10, 0.75))
    reply = ask(GET, 0, 0, "volume")
    assert reply[6:8] == pytest.approx((1000.0, 0.25), abs=0.002)


def test_get_range_is_inclusive(ask, volume):
    store(volume, (2.0, 0.5), (4.0, 0.5), (8.0, 0.5), (12.0, 0.5))
    assert ask(GET, 0, 0, "volume", 4.0, 8.0)[4::2] == (4.0, 8.0)
    assert ask(GET, 0, 0, "volume", 5.0, 7.0) == (0, 0, "volume", "ok")


@pytest.mark.parametrize("address", [GET, REMOVE])
@pytest.mark.parametrize("rest, fragment", [
    ((1.0,), "got 1"),
    ((1.0, 2.0, 3.0), "got 3"),
    ((8.0, 4.0), "after end_time"),
    ((0.0, 100001.0), "end_time out of range"),
    (("a", 4.0), "start_time"),
])
def test_bad_ranges_are_rejected(ask, volume, address, rest, fragment):
    store(volume, (4.0, 0.5))
    assert_error(ask(address, 0, 0, "volume", *rest), (0, 0, "volume"), fragment)
    assert volume.contents() == [(4.0, 0.5)]


def test_get_caps_the_reply(ask, volume):
    store(volume, *((float(i), 0.5) for i in range(513)))
    assert_error(ask(GET, 0, 0, "volume"), (0, 0, "volume"), "513 events", "512")
    assert len(ask(GET, 0, 0, "volume", 0.0, 511.0)) == 4 + 2 * 512


#--------------------------------------------------------------------------------
# remove and clear
#--------------------------------------------------------------------------------

def test_remove_is_inclusive_and_keeps_an_emptied_envelope(ask, clip, track, volume):
    store(volume, (2.0, 0.5), (4.0, 0.5), (8.0, 0.5), (12.0, 0.5))
    assert ask(REMOVE, 0, 0, "volume", 4.0, 8.0) == (0, 0, "volume", "ok")
    assert [t for t, _ in volume.contents()] == [2.0, 12.0]
    ask(REMOVE, 0, 0, "volume", 0.0, 100.0)
    assert volume.contents() == []
    assert clip.automation_envelope(track.mixer_device.volume) is volume


def test_remove_needs_a_range(ask, volume):
    assert_error(ask(REMOVE, 0, 0, "volume"), (0, 0, "volume"), "start_time, end_time")


def test_remove_without_an_envelope_is_ok_and_creates_none(ask, clip):
    assert ask(REMOVE, 0, 0, "volume", 0.0, 4.0) == (0, 0, "volume", "ok")
    assert clip.envelopes == {}


def test_a_time_read_back_past_beat_32_still_names_its_event(ask, volume):
    stored = 1000.0 + 2.9e-5
    store(volume, (stored, 0.5))
    wire = ask(GET, 0, 0, "volume")[4]
    assert abs(wire - stored) > 1e-6
    assert ask(GET, 0, 0, "volume", wire, wire)[4] == wire
    ask(ADD, 0, 0, "volume", wire, 0.75)
    assert volume.contents() == [(wire, 0.75)]
    store(volume, (stored, 0.5))
    ask(REMOVE, 0, 0, "volume", wire, wire)
    assert volume.contents() == []


def test_clear_removes_the_envelope_and_is_ok_when_there_is_none(ask, clip, volume):
    for _ in range(2):
        assert ask(CLEAR, 0, 0, "volume") == (0, 0, "volume", "ok")
        assert clip.envelopes == {}


#--------------------------------------------------------------------------------
# Helpers
#--------------------------------------------------------------------------------

def test_make_envelope_event_builds_a_live_envelope_event(monkeypatch):
    #--------------------------------------------------------------------------------
    # Every other test substitutes this function. This pins the name and the
    # keywords it uses; it cannot show that Live accepts them.
    #--------------------------------------------------------------------------------
    module = load_clip_envelope_module()
    built = object()
    calls = []

    def envelope_event(*args, **kwargs):
        calls.append((args, kwargs))
        return built

    monkeypatch.setattr(sys.modules["Live"], "Envelope",
                        types.SimpleNamespace(EnvelopeEvent=envelope_event), raising=False)
    assert module.make_envelope_event(4.0, 0.5) is built
    assert calls == [((), {"time": 4.0, "value": 0.5})]

@pytest.mark.parametrize("time, expected", [
    (0.0, 1e-6), (8.0, 1e-6), (64.0, 64 * 2.0 ** -23), (-1000.0, 1000 * 2.0 ** -23),
])
def test_time_tolerance(module, time, expected):
    assert module.time_tolerance(time) == expected


def test_event_time_windows_group_by_time(module):
    windows = module.event_time_windows([(4.0, 1), (0.0, 1), (4.0 + 5e-7, 2)])
    assert windows == [(-1e-6, 1e-6), (4.0 - 1e-6, 4.0 + 5e-7 + 1e-6)]


def test_parse_time_range_defaults_to_the_whole_timeline(module):
    assert module.parse_time_range((), required=False) == (-100000.0, 100000.0)
    assert module.parse_time_range((1, 2), required=True) == (1.0, 2.0)
