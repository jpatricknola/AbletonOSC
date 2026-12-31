"""
Session clip envelopes: write, read, trim and clear one parameter's automation
inside one Session clip.

A Seshat extension; see SESHAT.md and API.md § "Clip envelopes (automation)".

    /live/clip/add/envelope_events
    /live/clip/get/envelope_events
    /live/clip/remove/envelope_events
    /live/clip/clear_envelope

Signatures, read from Live 12.4.17's running interpreter on 2026-12-31:

    EnvelopeEvent.__init__( (float)time, (float)value [, control_coefficients] )
                                                 C++: (double, float [, coeffs])
    Envelope.create_event( (EnvelopeEvent) ) -> None
    Envelope.events_in_range( (float), (float) ) -> EnvelopeEventVector
    Envelope.delete_events_in_range( (float), (float) ) -> None
    Envelope.value_at_time( (float) ) -> float
    Clip.automation_envelope( (DeviceParameter) ) -> Envelope | None
    Clip.create_automation_envelope( (DeviceParameter) ) -> Envelope
    Clip.clear_envelope( (DeviceParameter) ) -> None

**Measured the same day, by calling them** on a temporary MIDI clip. These are
the results the code below depends on, and most are not what the names suggest:

- `EnvelopeEvent.value` read back is NOT the value written. Volume written as
  0.2 reads back 0.019; a Reverb Input Freq written as 0.3 reads back 292.32.
  create_event takes, and value_at_time returns, the parameter's internal
  units. So a read takes its times from events_in_range and its values from
  value_at_time, never from the event.
- A second event at an existing time stacks (a step); a third raises
  "Creating more than two events at the same point in time is not allowed."
- At a step, value_at_time(t) and (t + 1e-9) return the first event's value and
  (t + 1e-6) the second's.
- Event times are quantised: float32(1/3) is stored as 0.3333333333333333,
  after which an exact-time range query with the sent value finds nothing. All
  the stored times seen are multiples of 1/3843840 beat.
- events_in_range and delete_events_in_range include both ends and raise on an
  inverted range. Ranges work at +/-1e6 and raise at +/-1e7; create_event works
  at 100000 and raises at 1e9.
- A value outside the parameter's min..max raises "Value out of bounds."
- create_automation_envelope raises when the envelope already exists, and for
  a parameter on another track, the master volume or the song tempo.
- Deleting every event leaves the envelope in place (has_envelopes stays True);
  only clear_envelope removes it. clear_envelope with nothing to clear is a
  no-op. A handle held across clear_envelope raises ArgumentError, so the
  envelope is fetched per request and never cached.

Segments between events are straight lines in internal units.
"""
import math
from typing import Any, Tuple

import Live

from .handler import AbletonOSCHandler

TARGET_KINDS = ("volume", "panning", "send", "device")

#--------------------------------------------------------------------------------
# Names of the indices that follow each target kind on the wire.
#--------------------------------------------------------------------------------
TARGET_INDICES = {
    "volume": (),
    "panning": (),
    "send": ("send_id",),
    "device": ("device_id", "parameter_id"),
}

#--------------------------------------------------------------------------------
# Largest |time|, in beats, accepted for an event or a range bound. Live's true
# bounds are known only as brackets (writes: 100000 works, 1e9 raises; ranges:
# 1e6 works, 1e7 raises), so this is a value measured to work for both.
#--------------------------------------------------------------------------------
TIME_LIMIT = 100000.0

#--------------------------------------------------------------------------------
# Floor of time_tolerance(), in beats. Live's stored-time grid is ~2.6e-7
# beats, so this is wider than any quantisation shift at any magnitude.
#--------------------------------------------------------------------------------
TIME_TOLERANCE = 1e-6

#--------------------------------------------------------------------------------
# How far past a step's time to sample its second value: measured, 1e-9 still
# returns the first value and 1e-6 returns the second. Not a tolerance, and
# never scaled: the sample sits this far along the following segment, so a
# larger offset would mean a larger error in the value.
#--------------------------------------------------------------------------------
STEP_SAMPLE_OFFSET = 1e-6

#--------------------------------------------------------------------------------
# macOS refuses a UDP datagram over 9216 bytes (net.inet.udp.maxdgram), and
# OSCServer.send then fails with no reply sent. 512 events is about 5.2 KB.
#--------------------------------------------------------------------------------
MAX_EVENTS_PER_REPLY = 512

INT32_MAX = 2 ** 31 - 1


def time_tolerance(t):
    """
    How far, in beats, a stored event may sit from the wire time `t` and still
    be the event at `t`.

    The scaled term is one to two float32 steps at `t` (one at a power of two).
    Times are float32 on the wire in both directions, and past beat 32 adjacent float32 values are more than 2e-6
    beats apart, so a time a client read back can be further than the floor
    from the event it names.
    """
    return max(TIME_TOLERANCE, abs(t) * 2.0 ** -23)


def _number(value, name):
    """`value` as a finite float; ValueError naming `name` otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number, not %.40r" % (name, value))
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("%s must be finite, not %r" % (name, number))
    return number


def _index(params, position, name):
    """
    The integer index at `position`. Floats are truncated, for clients such as
    TouchOSC that send every numeric as a float. This checks only that it is a
    number the reply can echo; range checks need the Live object.
    """
    if position >= len(params):
        raise ValueError("missing %s" % name)
    index = int(_number(params[position], name))
    if abs(index) > INT32_MAX:
        raise ValueError("%s %.40r is not a usable index" % (name, params[position]))
    return index


def _at(items, index, name, owner):
    """
    items[index], refusing anything outside 0..len-1. A negative index must
    never reach a subscript, where Python would wrap it to a real object.
    """
    count = len(items)
    if not 0 <= index < count:
        raise ValueError("%s %d out of range: %s has %d" % (name, index, owner, count))
    return items[index]


def parse_envelope_target(params):
    """
    Read the target from params[2:].

    Returns (target, rest): the canonical echo tuple — ("volume",), ("send", 1),
    ("device", 0, 3) — and the arguments after it.
    """
    valid = ", ".join(TARGET_KINDS)
    if len(params) < 3:
        raise ValueError("missing target: one of %s" % valid)
    kind = params[2]
    key = kind.strip().lower() if isinstance(kind, str) else None
    if key not in TARGET_KINDS:
        raise ValueError("unknown target %.40r: one of %s" % (kind, valid))
    names = TARGET_INDICES[key]
    indices = tuple(_index(params, 3 + i, name) for i, name in enumerate(names))
    return (key, *indices), tuple(params[3 + len(names):])


def resolve_envelope_parameter(track, target):
    """The DeviceParameter on `track` that a parsed target names."""
    kind = target[0]
    if kind == "volume":
        return track.mixer_device.volume
    if kind == "panning":
        return track.mixer_device.panning
    if kind == "send":
        return _at(track.mixer_device.sends, target[1], "send_id", "the track")
    device = _at(track.devices, target[1], "device_id", "the track")
    return _at(device.parameters, target[2], "parameter_id", "the device")


def parse_event_pairs(rest, parameter):
    """
    Validate the whole `time, value, ...` list of an add request.

    Returns [(time, value), ...] in request order. The bounds are compared with
    no tolerance: a parameter's min and max are float32-exact, so one a client
    echoes back compares equal.
    """
    if not rest:
        raise ValueError("no events: expected time, value, [time, value, ...]")
    if len(rest) % 2:
        raise ValueError("expected time, value pairs, got %d arguments" % len(rest))
    low, high = parameter.min, parameter.max
    pairs = []
    for i in range(0, len(rest), 2):
        position = i // 2
        time = _number(rest[i], "time of event %d" % position)
        value = _number(rest[i + 1], "value of event %d" % position)
        if abs(time) > TIME_LIMIT:
            raise ValueError("time of event %d out of range: %g is not within %g..%g"
                             % (position, time, -TIME_LIMIT, TIME_LIMIT))
        if not low <= value <= high:
            raise ValueError("value of event %d out of range: %g is not within %g..%g"
                             % (position, value, low, high))
        pairs.append((time, value))
    return pairs


def event_time_windows(pairs):
    """
    The (start, end) ranges to empty before writing `pairs`: one per distinct
    time, widened by the time tolerance.

    Raises ValueError when more than two pairs share a time. Two are a step;
    Live refuses a third, and would do so only after the first two were written.
    """
    groups = []
    for time in sorted(time for time, _ in pairs):
        if groups and time - groups[-1][0] <= time_tolerance(groups[-1][0]):
            groups[-1].append(time)
        else:
            groups.append([time])
    for group in groups:
        if len(group) > 2:
            raise ValueError("%d events at time %g: at most two (a step) can share a time"
                             % (len(group), group[0]))
    return [(group[0] - time_tolerance(group[0]), group[-1] + time_tolerance(group[-1]))
            for group in groups]


def parse_time_range(rest, required):
    """
    Read `start_time, end_time`; the whole timeline when absent and not
    `required`. Returns the bounds as sent, not widened.
    """
    if not rest and not required:
        return -TIME_LIMIT, TIME_LIMIT
    if len(rest) != 2:
        raise ValueError("expected %sstart_time, end_time, got %d argument(s)"
                         % ("" if required else "no range or ", len(rest)))
    start = _number(rest[0], "start_time")
    end = _number(rest[1], "end_time")
    for name, bound in (("start_time", start), ("end_time", end)):
        if abs(bound) > TIME_LIMIT:
            raise ValueError("%s out of range: %g is not within %g..%g"
                             % (name, bound, -TIME_LIMIT, TIME_LIMIT))
    if start > end:
        raise ValueError("start_time %g is after end_time %g" % (start, end))
    return start, end


def widen_range(start, end):
    """A client's range with each bound widened by the time tolerance."""
    return start - time_tolerance(start), end + time_tolerance(end)


def read_envelope_events(envelope, start, end):
    """
    The events in [start, end] as a flat [time, value, ...] list.

    Values come from value_at_time, because event.value is in different units
    from the ones create_event takes (see the module docstring).
    """
    events = list(envelope.events_in_range(start, end))
    if len(events) > MAX_EVENTS_PER_REPLY:
        raise ValueError("%d events in range; at most %d fit one reply — "
                         "narrow start_time/end_time"
                         % (len(events), MAX_EVENTS_PER_REPLY))
    flat = []
    previous = None
    for event in events:
        time = float(event.time)
        sample = time + STEP_SAMPLE_OFFSET if time == previous else time
        flat += [time, float(envelope.value_at_time(sample))]
        previous = time
    return flat


def make_envelope_event(time, value):
    """
    Build a Live.Envelope.EnvelopeEvent, in the keyword form Ableton's own
    _MxDCore/Conversions/EnvelopeEvents uses. `Live` is dereferenced here only,
    at call time, so tests can substitute this function.
    """
    return Live.Envelope.EnvelopeEvent(time=time, value=value)


class ClipEnvelopeHandler(AbletonOSCHandler):
    #--------------------------------------------------------------------------------
    # "clip" because every address is clip-keyed. No listener is registered here,
    # so it is never used as a push prefix — see conversions.py.
    #--------------------------------------------------------------------------------
    class_identifier = "clip"

    def _resolve(self, params, identity):
        """
        Resolve a request to (clip, parameter, rest).

        Appends to `identity` as each part is parsed, so that on an exception it
        holds what the error reply should echo.
        """
        identity += [_index(params, 0, "track_id"), _index(params, 1, "clip_id")]
        track_index, clip_index = identity
        target, rest = parse_envelope_target(params)
        identity += target

        track = _at(self.song.tracks, track_index, "track_id", "the set")
        slot = _at(track.clip_slots, clip_index, "clip_id", "the track")
        clip = slot.clip
        if clip is None:
            raise ValueError("no clip at track %d, clip slot %d" % (track_index, clip_index))
        return clip, resolve_envelope_parameter(track, target), rest

    def _add(self, clip, parameter, rest):
        #--------------------------------------------------------------------------------
        # Everything is validated before the envelope is fetched or created, so
        # a rejected request does not leave an empty envelope behind.
        #--------------------------------------------------------------------------------
        pairs = parse_event_pairs(rest, parameter)
        windows = event_time_windows(pairs)

        envelope = clip.automation_envelope(parameter)
        if envelope is None:
            envelope = clip.create_automation_envelope(parameter)
        written = 0
        try:
            #--------------------------------------------------------------------------------
            # All deletes before any create: two windows can overlap, and a later
            # delete would otherwise remove an event just written.
            #--------------------------------------------------------------------------------
            for start, end in windows:
                envelope.delete_events_in_range(start, end)
            for time, value in pairs:
                envelope.create_event(make_envelope_event(time, value))
                written += 1
        except Exception as e:
            raise RuntimeError("%s (after writing %d of %d events; the clip's envelope "
                               "may have been changed)"
                               % (str(e) or type(e).__name__, written, len(pairs))) from e
        return (len(pairs),)

    def _get(self, clip, parameter, rest):
        start, end = parse_time_range(rest, required=False)
        envelope = clip.automation_envelope(parameter)
        if envelope is None:
            return ()
        return read_envelope_events(envelope, *widen_range(start, end))

    def _remove(self, clip, parameter, rest):
        start, end = parse_time_range(rest, required=True)
        envelope = clip.automation_envelope(parameter)
        if envelope is not None:
            envelope.delete_events_in_range(*widen_range(start, end))
        return ()

    def _clear(self, clip, parameter, rest):
        clip.clear_envelope(parameter)
        return ()

    def _callback(self, address, operation):
        """The OSC callback for `address`: always one reply, never a raise."""
        def callback(params: Tuple[Any] = ()) -> Tuple:
            identity = []
            try:
                clip, parameter, rest = self._resolve(params, identity)
                reply = (*identity, "ok", *operation(clip, parameter, rest))
            except Exception as e:
                #--------------------------------------------------------------------------------
                # warning, not error: manager.py relays error records to the client
                # as /live/error, which would make each rejection two datagrams.
                #--------------------------------------------------------------------------------
                message = str(e) or type(e).__name__
                self.logger.warning("%s %s refused: %s" % (address, tuple(identity), message))
                return (*identity, "error", message)
            #--------------------------------------------------------------------------------
            # Logged so the reply can be checked from logs/abletonosc.log when
            # another client holds the reply port.
            #--------------------------------------------------------------------------------
            self.logger.info("%s: %s" % (address, reply))
            return reply
        return callback

    def init_api(self):
        #--------------------------------------------------------------------------------
        # Each address is a literal in its add_handler call on purpose: Seshat's
        # vendored_addresses_test.exs finds registrations by that pattern to check
        # them against API.md.
        #--------------------------------------------------------------------------------
        self.osc_server.add_handler("/live/clip/add/envelope_events",
                                    self._callback("/live/clip/add/envelope_events", self._add))
        self.osc_server.add_handler("/live/clip/get/envelope_events",
                                    self._callback("/live/clip/get/envelope_events", self._get))
        self.osc_server.add_handler("/live/clip/remove/envelope_events",
                                    self._callback("/live/clip/remove/envelope_events", self._remove))
        self.osc_server.add_handler("/live/clip/clear_envelope",
                                    self._callback("/live/clip/clear_envelope", self._clear))
