> **Archived 2026-12-31 — shipped.** This is the plan as written *before*
> implementation; the code as merged may differ. The change lives in
> `abletonosc/clip_envelope.py` and `API.md` § "Clip envelopes (automation)";
> what has no address yet is in `FORK_GAPS.md` § "`Clip` envelopes — what the
> event addresses leave out". The handler had not run inside Live when this was
> archived: Live verification checks 1–9 and 8a below are all unrun.

# Plan: Session clip envelopes — write, read and clear automation

Roadmap item: **Expose Session clip envelopes: write, read and clear
automation** — [issue #42](https://github.com/jpatricknola/AbletonOSC/issues/42)
on `jpatricknola/AbletonOSC`, named explicitly by the user and so planned ahead
of rank. It is the envelope half of `CLOSING_THE_GAPS.md`'s **Clip automation
envelopes** bucket and the request against `FORK_GAPS.md` § "`Clip` envelopes —
the flag ships, the contents do not".

Planned 2026-12-31. Every "measured" statement below was measured that day
against **Live 12.4.17**, by calling the members from a temporary probe handler
(the rig in `API.md` § "Measuring the Live API without building the feature
first"). Nothing in this plan about the envelope API is taken from a docstring
alone unless it carries a ⚠️.

## Context

`/live/clip/get/has_envelopes` tells a client whether a clip carries *any*
envelope. Nothing on the wire can create one, read its contents or remove it,
so a fade, a filter sweep or a pitch drop can only be approximated by timed
setters during playback (nothing is stored in the Set) or by an LFO device
whose phase is not tied to the clip's launch. Issue #42 asks for four
addresses that write, read, trim and clear the automation of one parameter
inside one Session clip.

The LOM surface is `Clip.automation_envelope(parameter)`,
`Clip.create_automation_envelope(parameter)`, `Clip.clear_envelope(parameter)`
and, on the `Live.Envelope.Envelope` they return, `create_event`,
`events_in_range`, `delete_events_in_range` and `value_at_time`. Before this
plan none of it had been called from this bridge. The issue's four "measure
first" questions are answered below, and the measurement changed the obvious
design in five places:

1. **`EnvelopeEvent.value` read back is not the value that was written.**
   Writing `0.2` to a track's volume envelope reads back an event whose
   `.value` is `0.0190546…`; a Reverb `Input Freq` written as `0.3` reads back
   `292.32` (Hz), `Predelay` `0.3` reads back `3.226` (ms), a send written as
   `0.6` reads back `0.158489`. The event's `.value` is in the parameter's
   *engine/display* domain; `create_event` takes, and `value_at_time` returns,
   the parameter's *internal* units (the ones `/live/device/set/parameter/value`
   uses). The obvious read handler — flatten `events_in_range` into
   `time, value` pairs — would have shipped values no client could write back.
   **The read takes times from `events_in_range` and values from
   `value_at_time`.**
2. **A second event at an existing time stacks; a third raises.** Two events at
   one time are a legal step (a discontinuity). A third raises `RuntimeError:
   Creating more than two events at the same point in time is not allowed.` A
   pass-through `add` would therefore turn a re-sent datagram into a silent
   zero-width step, and a second re-send into a failure half-way down the list
   — breaking the issue's "validate every pair before writing any". **`add`
   replaces whatever is at each time it names**, and a time named twice in one
   request is how a client writes a step.
3. **Live quantises event times.** `1.0000001` is stored as `1.0`,
   `2.00001` as `2.000009885947386`, and `0.3333333432674408` (the float32 of
   ⅓, which is what arrives over OSC) as `0.3333333333333333` — after which
   `events_in_range(t, t)` with the *sent* value finds nothing. Exact-time
   deletes are therefore unreliable across the wire; the replace in (2) uses a
   tolerance window, never an exact time. The window is `1e-6` beats **or one
   float32 step at that time, whichever is larger** (`max(1e-6, |t| · 2⁻²³)`),
   because the wire is float32 in both directions: past beat 32 adjacent
   float32 times are more than `2e-6` beats apart, so a time a client *read*
   from `get` can sit further than `1e-6` from the event Live actually stores,
   and a fixed `1e-6` window would make "read an event, re-add it with a new
   value" plant a second event beside the first instead of replacing it. (Plan
   review, 2026-12-31 — arithmetic, not a measurement. The six stored times in
   the Measurements table are all multiples of 1/3843840 beat, i.e. an absolute
   grid of about `2.6e-7` beats, which is why `1e-6` is a safe floor at any
   magnitude.)
4. **Time and range arguments are bounded by Live**, and the range methods
   reject an inverted range. `events_in_range(-1e7, 1e7)` raises `ValueError:
   Range out of bounds.` (±`1e6` is accepted); `create_event` at `t = 1e9`
   raises `ValueError: Time out of bounds.` (`t = 100000` is accepted). So "the
   whole envelope" cannot be spelled with infinities, and the bridge needs a
   stated time limit.
5. **A reply over ~9 KB is never sent.** macOS caps a UDP datagram at
   `net.inet.udp.maxdgram` = 9216 bytes; `OSCServer.send` sits outside
   `_dispatch`'s `try`, so an oversize reply raises into `process()`'s
   per-datagram catch and the client gets no reply and no correlated
   `/live/error ["request", …]` — at most the uncorrelatable
   `/live/error ["log", "Error handling OSC message: …"]` that `manager.py`'s
   relay makes of that catch's `logger.error` (read from the code; the oversize
   send itself was not provoked).
   An envelope the user recorded can easily exceed that. **The read caps its
   reply and answers `"error"` with the event count instead of going silent.**

The answers to the issue's four questions, for the record:

| Issue question | Measured answer |
|---|---|
| Does `create_event` ramp, or step? | **Ramps, linearly, in internal units.** Volume events `(0, 0.1)` and `(12, 0.9)` sample `0.3 / 0.5 / 0.7` at beats 3/6/9. `insert_step` is not needed and is not used. |
| Do mixer parameters work as targets? | **Yes** — volume, panning and a send all accept an envelope, as do device parameters. (`track_activator` does too; not exposed, see Out of scope.) |
| Value at beat 0 when the first event is later? | **The first event's value, held** (and the last event's value after it). Events `(4, 0.2)`, `(12, 0.8)` sample `0.2` at beats 0 and 2 and `0.8` at 14. An envelope with **no** events samples the parameter's current value. |
| Same-time add: replace or stack? | **Stacks**, to a maximum of two; a third raises. See (2). |

## Wire contract

Four addresses, all **new**, all registered by hand in a new fork-owned module
`abletonosc/clip_envelope.py` (`ClipEnvelopeHandler`). No existing address
changes shape.

### The target

`<target>` names one automatable parameter **on the clip's own track**. It is
one to three arguments:

| Target | Arguments | Resolves to |
|---|---|---|
| Volume | `"volume"` | `track.mixer_device.volume` |
| Pan | `"panning"` | `track.mixer_device.panning` |
| Send | `"send", send_id` | `track.mixer_device.sends[send_id]` |
| Device parameter | `"device", device_id, parameter_id` | `track.devices[device_id].parameters[parameter_id]` |

The kind string is matched case-insensitively with surrounding whitespace
ignored, and echoed in the lowercase spelling above. Indices are cast with
`int()` (TouchOSC sends floats) and echoed as ints. `device_id` addresses
top-level devices on a regular track, exactly like `/live/device/*`.
**No negative index is ever subscripted**: every index — track, clip slot,
device, parameter, send — is range-checked against the real length first, so
`-1` is an error naming the real count, never Python's wrap-around.

### Reply rule — every address always replies

    success:  track_id, clip_id, <target>, "ok", ...
    failure:  track_id, clip_id, <target>, "error", message

On the address that was sent. A failure echoes **as much of the identity as
could be parsed**, in order, then `"error", message`:

- `track_id`/`clip_id` missing or not numeric → `"error", message`
- target kind missing/unknown, or its indices missing/not numeric →
  `track_id, clip_id, "error", message`
- everything else → the full `track_id, clip_id, <target>, "error", message`

A decoder finds the status as **the first argument equal to `"ok"` or
`"error"`**; no target kind can be either string. No failure of these four
addresses travels on `/live/error ["request", …]`: every exception inside the
handler is caught and answered in-band. Rejections are logged at `warning`, not
`error`, so — unlike the browser and return-track handlers (`API.md`, "Those
envelope handlers cost **two** datagrams per rejection") — **one rejection is
one datagram**. A request rejected by validation never mutates the clip, and
a rejected `add` does not even create an empty envelope. (The single exception
is Live itself raising part-way through `add`'s write phase — see that
address.)

Every ok path logs one `info` line carrying the reply (`has_option`
precedent), so the address is verifiable from `logs/abletonosc.log` on a
machine where port 11001 is held by another client. `info` records are not
relayed onto OSC.

Because these always reply, a wildcard request that matches one
(`/live/clip/get/*`) draws one `"error"` reply from
`/live/clip/get/envelope_events` — the `/live/track/create_audio_clip`
precedent. Seshat sends no clip wildcard.

### `/live/clip/add/envelope_events` — **new**

- **Request:** `track_id, clip_id, <target>, time, value, [time, value, ...]`
- **Reply:** `track_id, clip_id, <target>, "ok", event_count` — the number of
  pairs in the request.
- Creates the envelope if the parameter has none.
- `time` is in beats on the clip's own timeline; `value` is in the parameter's
  internal units, the same ones `/live/device/set/parameter/value`,
  `/live/track/set/volume`, `…/panning` and `…/send` take.
- **Validated whole before anything is written**: at least one pair; an even
  number of arguments after the target; every time and value numeric and
  finite; `|time| <= 100000`; `parameter.min <= value <= parameter.max`; no
  more than two pairs within the time tolerance of each other. The error
  message names the offending pair's position, its value and the allowed range.
- **The time tolerance** is `tol(t) = max(1e-6, |t| · 2⁻²³)` beats — `1e-6`
  up to beat ~8.4, one float32 step beyond (`7.6e-6` at beat 64, `1.2e-4` at
  beat 1000). An event is "at" a wire time when its stored time is within
  `tol` of it. All four addresses use this one rule (Context, point 3).
- **Replaces, does not stack.** Before writing, every existing event within
  `tol(t)` of a time `t` the request names is deleted. Events elsewhere are
  untouched. Re-sending the same request is therefore idempotent, and so is
  re-adding at a time read back from `get`.
- **A step is a time named twice in one request**: the first pair is the value
  arriving at that time, the second the value leaving it. Three is an error.
- Segments between events are straight lines (measured). A quantized
  parameter accepts any value in range but plays stepped: a `Device On`
  envelope `(0, 1), (8, 0)` samples `1.0` at beats 4 and 7.99, and a
  fractional write of `0.4` samples `0.0`.
- Events before beat 0 and after the clip's end are accepted by Live
  (measured at `-2` and `20` on a 16-beat clip) and are not refused here.
- If Live raises during the write phase despite validation, the reply is
  `"error"` and the message says how many of the events had been written.
  This is the one failure that **can** leave the clip changed: the envelope
  may have been created and the replace windows already emptied. The message
  says so; the handler does not attempt a rollback.

### `/live/clip/get/envelope_events` — **new**

- **Request:** `track_id, clip_id, <target>` or
  `track_id, clip_id, <target>, start_time, end_time`
- **Reply:** `track_id, clip_id, <target>, "ok", time, value, [time, value, ...]`
  in ascending time; **no pairs** when the parameter has no envelope or the
  range holds no events.
- The range is **inclusive at both ends** (measured: `events_in_range(4, 4)`
  returns the event at 4) and each bound is widened by the time tolerance —
  the handler calls `events_in_range(start - tol(start), end + tol(end))` —
  so `get … t t` with a `t` read from an earlier reply finds that event.
  Omitted, it is `-100000 … 100000`.
- `value` is the parameter's internal units — read with `value_at_time`, **not**
  from the event object (Context, point 1). For the second event of a step
  the value is sampled `1e-6` beats later, which is where Live's own
  `value_at_time` switches sides (measured: at `t` and `t + 1e-9` it returns
  the arriving value, at `t + 1e-6` the leaving one). That offset is a fixed
  `1e-6` (`STEP_SAMPLE_OFFSET`), **not** the scaled time tolerance. The
  leaving value is therefore read a hair along the following segment and is
  off by `(next_value - leaving_value) · 1e-6 / (next_time - t)` — a few
  float32 steps when the next event is a fraction of a beat away, nothing when
  the step is the last event. `API.md` must say the leaving value of a step is
  approximate to that extent.
- Times and values go out as OSC float32, so they compare to what was written
  only to float32 precision, and a time reads back as Live's quantised time.
- **At most 512 events per reply.** A range holding more answers
  `"error", "<n> events in range; at most 512 fit one reply — narrow
  start_time/end_time"`.
- Errors: range given as other than zero or two arguments; `start_time >
  end_time`; either bound beyond ±100000.

### `/live/clip/remove/envelope_events` — **new**

- **Request:** `track_id, clip_id, <target>, start_time, end_time`
- **Reply:** `track_id, clip_id, <target>, "ok"` — including when the parameter
  has no envelope or the range held nothing.
- Inclusive at both ends (measured: `delete_events_in_range(4, 8)` over events
  at 2, 4, 8, 12 leaves 2 and 12; `(t, t)` removes both halves of a step), each
  bound widened by the time tolerance exactly as in `get` —
  `delete_events_in_range(start - tol(start), end + tol(end))` — so
  `remove … t t` with a `t` read from `get` removes that event at any beat.
- **The envelope survives being emptied**: after removing every event,
  `automation_envelope` is still non-`None` and `has_envelopes` still reads
  true. Only `clear_envelope` removes the lane.
- Errors: not exactly two range arguments; `start_time > end_time` (Live raises
  `Inverted ranges are not supported.`; refused here first); a bound beyond
  ±100000.

### `/live/clip/clear_envelope` — **new**

- **Request:** `track_id, clip_id, <target>`
- **Reply:** `track_id, clip_id, <target>, "ok"` — including when there was
  nothing to clear (measured: `clear_envelope` on a parameter with no envelope
  returns `None` and raises nothing).
- Removes the parameter's envelope entirely; `has_envelopes` goes false when it
  was the clip's last.

### Errors common to all four

Each is an in-band `"error"` and leaves the clip unchanged (the last row
excepted when Live raises mid-write in `add`):

| Condition | Message names |
|---|---|
| Track index out of range (including negative) | the set's track count |
| Clip slot index out of range | the track's slot count |
| Empty clip slot | the track and slot |
| Unknown or missing target kind | the four valid kinds |
| Device / parameter / send index out of range | the real count |
| Live refuses (`create_automation_envelope` raising, or any other LOM raise) | Live's own message |

**Arrangement clips cannot be addressed at all**: `/live/clip/*` resolves
through `track.clip_slots`, which holds Session clips only. Live's own refusal
for one (`RuntimeError: Not a session clip or parameter belongs to another
track.`, measured for a foreign-track parameter, the master volume and the
song tempo) is unreachable through this target grammar and would surface
through the last row if it ever were.

### Unchanged but relied on

- `/live/clip/get/has_envelopes` and its listen pair — same shape. A listener
  on it now pushes when `add/envelope_events` creates a clip's first envelope
  and when `clear_envelope` removes its last (Live's contract; ⚠️ the push
  itself was not observed, see Open questions). **Its `API.md` row changes**,
  because it says no address authors envelopes.
- `/live/device/get/parameter/min` / `max`, `/live/track/get/volume` etc. — how
  a client learns the units and range `add` validates against.
- `/live/song/begin_undo_step` / `end_undo_step` — the bridge does not wrap
  these four in an undo step; a client groups them itself, as with every other
  mutation.

No listener is added. The LOM offers no per-event notification.

## Numbered parts

One PR, one commit; the documentation in Part 4 is in the same commit as the
code in Parts 1–3.

### Part 1 — `abletonosc/clip_envelope.py` (new): helpers and handler

A fork-owned module on the `conversions.py` model: a module docstring carrying
the measured signatures and behaviour (the table under "Measurements" below),
module-level Live-free helpers, then `ClipEnvelopeHandler(AbletonOSCHandler)`
with `class_identifier = "clip"` and no listener.

Module-level, each independently testable:

- Constants: `TARGET_KINDS = ("volume", "panning", "send", "device")`,
  `TIME_LIMIT = 100000.0`, `TIME_TOLERANCE = 1e-6` (the floor),
  `STEP_SAMPLE_OFFSET = 1e-6`, `MAX_EVENTS_PER_REPLY = 512`.
  Each carries a comment stating the measurement it rests on.
- `time_tolerance(t)` — `max(TIME_TOLERANCE, abs(t) * 2.0 ** -23)`. The one
  definition of "at this wire time"; `event_time_windows`, the `get` range and
  the `remove` range all call it. `STEP_SAMPLE_OFFSET` is deliberately a
  separate constant and is never scaled.
- `parse_envelope_target(params) -> (target_tuple, rest)` — reads the kind and
  its indices off the front of `params[2:]`, returns the canonical echo tuple
  (`("volume",)`, `("send", 1)`, `("device", 0, 3)`) and the remaining
  arguments; raises `ValueError` naming the valid kinds or the missing index.
- `resolve_envelope_parameter(track, target_tuple)` — the range-checked lookup
  into `mixer_device` / `devices[…].parameters[…]`; raises `ValueError` naming
  the real count. Never subscripts with an unchecked index.
- `parse_event_pairs(rest, parameter)` — the whole of `add`'s validation;
  returns a list of `(time, value)` floats in request order or raises
  `ValueError`. Uses `math.isfinite`. Compares against `parameter.min` /
  `parameter.max` with no tolerance: Live's own signature is
  `EnvelopeEvent.__init__(double time, float value)` and a parameter's bounds
  are float32-exact, so a float32 `max` echoed back by a client compares equal.
- `event_time_windows(pairs)` — groups the request's times in ascending order
  (a time joins the current group when it is within `time_tolerance` of the
  group's first), raises on a group of more than two, returns one
  `(first - time_tolerance(first), last + time_tolerance(last))` window per
  group.
- `parse_time_range(rest, required)` — zero-or-two (or exactly two) floats,
  finite, within ±`TIME_LIMIT`, `start <= end`; returns the bounds as sent.
  The handler widens them with `time_tolerance` when it calls
  `events_in_range` / `delete_events_in_range` (the widened default,
  ±100000.012, is still far inside the ±`1e6` Live accepts).
- `read_envelope_events(envelope, start, end)` — the flat `time, value, …`
  list: times from `events_in_range`, value from `value_at_time(time)`, or
  `value_at_time(time + STEP_SAMPLE_OFFSET)` when the previous event has
  exactly the same stored time. Raises `ValueError` past `MAX_EVENTS_PER_REPLY`. Every output coerced
  with `float()`.
- `make_envelope_event(time, value)` —
  `Live.Envelope.EnvelopeEvent(time=time, value=value)`, the keyword form
  Ableton's own `_MxDCore/Conversions/EnvelopeEvents.py` uses
  (`dict_to_envelope_event`, read from the shipped bytecode). Isolated in one
  function, like `make_note_specification`, so tests can substitute it and so
  `Live` is dereferenced only at call time.

The handler's four callbacks share one private method that resolves
`(track_index, clip_index, clip, target_tuple, parameter, rest)` and one that
turns any exception into the partial-identity `"error"` reply described in the
wire contract. Write order inside `add`: resolve → `parse_event_pairs` →
`event_time_windows` → `clip.automation_envelope(parameter)` or, when that is
`None`, `clip.create_automation_envelope(parameter)` → **all** window deletes →
`create_event` for each pair in request order. Deleting every window before
creating anything matters: two groups can sit closer than a window's width.
The envelope is **fetched per request and never cached** — a handle held
across `clear_envelope` raises `Boost.Python.ArgumentError` (measured).
`get` and `remove` call only `automation_envelope` and treat `None` as "no
events" / "nothing to remove"; neither ever creates an envelope.

### Part 2 — wiring

- `abletonosc/__init__.py`: `from .clip_envelope import ClipEnvelopeHandler`
  in the Seshat-extensions block.
- `manager.py`: `abletonosc.ClipEnvelopeHandler(self)` appended to the
  Seshat-extensions half of the handler list, and `_reload("clip_envelope")`
  after `_reload("conversions")` with the same one-line reason (it
  `from`-imports `handler` only). Both are edits to an upstream file — see the
  `SESHAT.md` obligation in Part 4.
- `abletonosc/clip.py`: **comment only** — the block above `"has_envelopes"`
  in `properties_r` says no address in this fork authors envelope data; rewrite
  it to point at `clip_envelope.py`. No registration moves into `clip.py`,
  which keeps the upstream file's diff to a comment.

### Part 3 — tests (`tests_unit/`)

- `tests_unit/conftest.py`: `load_clip_envelope_module()` on the
  `load_conversions_module()` pattern (handler module, empty `Live` stub).
- `tests_unit/test_handler_subclass_contract.py`: the
  `("clip_envelope.py", "ClipEnvelopeHandler"): "clip"` row, with the
  conversions row's reasoning.
- `tests_unit/test_reload_list.py` needs no edit but must pass: it fails on a
  package module that is in neither the reload sequence nor `RELOAD_EXEMPT`.
- `tests_unit/test_clip_envelope_events.py` (new) — see Testing.

### Part 4 — documentation, same commit

- **`API.md`**
  - Under the Clip API, after "Extended notes (note ids)": a new subsection
    **"Clip envelopes (automation)"** marked ⚠️ Seshat extension, with the four
    address rows, the target table, the reply rule (including the
    partial-identity failure echo and the "first `ok`/`error`" decode rule),
    and the measured facts from the table below, dated 2026-12-31 and stamped
    Live 12.4.17. Carry the ⚠️ items from Open questions verbatim.
  - The `/live/clip/get/has_envelopes` row: drop "no address authors
    envelopes" and "Reading or writing contents would need … unexposed"; say
    the flag stays true for an envelope emptied by `remove/envelope_events`,
    and point at the new subsection. Keep the "pitch-bend / CC lanes unmeasured"
    sentence — it is still true.
  - Browser API, the import note ("Importing a file is currently the only
    route by which envelope data reaches a clip, since no address authors
    one"): correct it — it is the only route for *pitch-bend/CC* data.
  - The paragraph that names the families which do **not** use `"request"`
    errors ("the browser and return/master handlers reply with their own
    `"error"`-tagged envelopes") is under § "Status Messages (sent
    automatically)", after the `/live/error` rows — not under "Queries that
    raise instead of replying". Add this family there, and say it is the one
    that costs a single datagram per rejection.
  - The new subsection states the time rule in one place: times are float32
    on the wire, `tol(t) = max(1e-6, |t| · 2⁻²³)`, `add` replaces within it,
    `get`/`remove` widen their bounds by it, and the leaving value of a step
    is approximate (see the `get` contract above).
- **`SESHAT.md`** — an entry under § "Seshat's own handlers" (the section for
  fork-owned handler modules; its opening "Three modules" count goes up, and
  note that `conversions.py` has no entry there to copy from) for
  `clip_envelope.py` (the four addresses, the in-band reply rule, replace
  semantics, why values are read through `value_at_time`), listing the
  upstream files touched: `abletonosc/__init__.py` (one import), `manager.py`
  (handler list and reload list), `abletonosc/clip.py` (comment). Add
  `clip_envelope.py` to the Merge hazards bullet that already covers
  fork-owned handlers dropped by a wholesale take of `__init__.py` /
  `manager.py`, or add one if none names those two files for `conversions.py`.
- **`FORK_GAPS.md`** — rewrite § "`Clip` envelopes — the flag ships, the
  contents do not" down to what is left, retitled to match: `automation_envelopes`
  (no address lists which parameters carry an envelope), `clear_all_envelopes`
  (declined in the issue: it would remove automation the client cannot list),
  `EnvelopeEvent.control_coefficients` and the coefficients class (curves),
  `Envelope.insert_step` (redundant with a step written through `add`),
  `Envelope.parameter`, envelopes on parameters the target grammar cannot name
  (nested rack devices, `track_activator`), and the still-unmeasured MIDI
  pitch-bend/CC lanes. Delete the "Still tier 1: nothing here has been called"
  sentence and record what was measured. Fix any anchor that links to the old
  heading (`BLIND_SPOTS.md` cites it by title).
- **`tools/lom_gaps.py`** — two `ALIASES` entries under `Live.Clip.Clip`:
  `automation_envelope` → `/live/clip/get/envelope_events`,
  `create_automation_envelope` → `/live/clip/add/envelope_events`
  (`clear_envelope` is covered by segment equality and needs none).
  **The inventory itself is not regenerated in this PR**: regeneration needs a
  `/live/application/dump_lom` from a Live running the new code, and this
  lifecycle may not install into Live. Say so in the rewritten `FORK_GAPS.md`
  prose, as the section already does for `has_envelopes` — the generated rows
  for the three `Clip` members stay until the next dump. The *Walked but not
  diffed* rows for `Live.Envelope.*` are outside the tool's diff by design and
  stay regardless; the prose is their record.
- **`CLOSING_THE_GAPS.md`** — the **Clip automation envelopes** bucket row:
  strike the members this closes (`automation_envelope`,
  `create_automation_envelope`, `clear_envelope`, `has_envelopes`) and leave
  the bucket holding `automation_envelopes`, `clear_all_envelopes` and the
  `DeviceParameter` follow-ups (`re_enable_automation`, the three listen
  pairs), which this plan does not touch.
- **`BLIND_SPOTS.md`** — the standing instruction "Read `_MxDCore/Conversions/`
  before designing the envelope addresses" is discharged: replace it with what
  the reading found (Ableton builds `EnvelopeEvent(time=, value=)` and applies
  `control_coefficients` separately; its JSON form carries `event.value` raw,
  which is exactly the domain mismatch measured here), and update the
  "three worth acting on" paragraph for `Live.Envelope.Envelope`. The same
  instruction is repeated in the numbered list near the end of the file
  (item 4, "read `_MxDCore/Conversions/` before designing the `Live.Envelope`
  addresses"); discharge that occurrence too.
- **`ROADMAP.md`** — the entry stays until `/ship` deletes it.

## Measurements (2026-12-31, Live 12.4.17)

Taken on a temporary 16-beat MIDI clip the probe created and deleted, on a
7-track set, inside one undo step; a return track was created and deleted to
measure a send. These go into `API.md` in Part 4 and into the module docstring
in Part 1.

```
EnvelopeEvent.__init__( (float)time, (float)value [, control_coefficients] )   C++: (double, float [, coeffs])
EnvelopeEventControlCoefficients.__init__( [x1=0.5 [, y1=0.5 [, x2=0.5 [, y2=0.5]]]] )
Envelope.create_event( (EnvelopeEvent) ) -> None
Envelope.insert_step( start_time, step_length, value ) -> None
Envelope.events_in_range( (float), (float) ) -> EnvelopeEventVector
Envelope.delete_events_in_range( (float), (float) ) -> None
Envelope.value_at_time( (float) ) -> float
Clip.automation_envelope( (DeviceParameter) ) -> Envelope | None
Clip.create_automation_envelope( (DeviceParameter) ) -> Envelope
Clip.clear_envelope( (DeviceParameter) ) -> None
```

| Observation | Result |
|---|---|
| Fresh clip | `has_envelopes` False, `automation_envelope(vol)` `None`, `clear_envelope(vol)` returns `None` |
| `create_automation_envelope(vol)` | an `Envelope`; `has_envelopes` True; no events; `value_at_time` = the parameter's current value (0.85) |
| …called again | `RuntimeError: There is already an envelope for the parameter` |
| `EnvelopeEvent(1.0, 0.5)` positional | works; `EnvelopeEvent()` raises `ArgumentError` |
| Events written out of order (12 then 4) | read back sorted by time |
| Events `(4, 0.2)`, `(12, 0.8)` on volume | `value_at_time`: 0→0.2, 2→0.2, 4→0.2, 6→0.35, 8→0.5, 10→0.65, 12→0.8, 14→0.8 |
| Same events, `event.value` | `0.01905…` and `0.79433…` — **not** the written values |
| `event.value` vs written, other parameters | pan `0.5`→`0.5`; send `0.6`→`0.158489`; Reverb Predelay `0.3`→`3.226`, Input Freq `0.3`→`292.32`, ER Shape `0.3`→`0.3`; rack macro `38.1`→`38.1`. `value_at_time` returned the written value (to float32) in every case |
| Parameter's live `.value` and `automation_state` after writing (clip not playing) | unchanged |
| `events_in_range(4, 12)` / `(4, 4)` / `(4.5, 11.5)` | both / the one at 4 / none — inclusive ends |
| `events_in_range(12, 4)`, `delete_events_in_range(12, 4)` | `ValueError: Inverted ranges are not supported.` |
| Second event at t=4 | stacks: two events at 4.0; `value_at_time(4.0)` = first, `(4.0 + 1e-9)` = first, `(4.0 + 1e-6)` = second |
| Third event at t=4 | `RuntimeError: Creating more than two events at the same point in time is not allowed.` |
| Value above max and below min (volume); above max (send); below min (two device parameters) | `ValueError: Value out of bounds.` |
| Time `-2` and `20` on a 16-beat clip | accepted |
| Time `100000` / `±1e9` | accepted / `ValueError: Time out of bounds.` |
| Range `±1e6` / `±1e7` and beyond | accepted / `ValueError: Range out of bounds.` |
| `delete_events_in_range(4, 8)` over 2, 4, 8, 12 | leaves 2 and 12; `(t, t)` deletes both halves of a step; a range holding nothing is a no-op |
| After deleting every event | envelope still exists, `has_envelopes` still True |
| `clear_envelope(vol)` | `automation_envelope(vol)` `None`, `has_envelopes` False; a handle held from before raises `ArgumentError` |
| Stored times | `0.1`→`0.1`, `1.0000001`→`1.0`, `2.00001`→`2.000009885947386`, `3.0010416666666666` (3 + 1/960)→unchanged, `5.0009765625` (5 + 1/1024)→`5.000976627539128`, `7.123456789`→`7.1234567515817515`, float32(⅓) and ⅓ → one event at `0.3333333333333333`. Every stored value is a multiple of 1/3843840 beat (derived in plan review from these samples; largest shift `1.14e-7`) |
| A second event `4.8e-8` beats after a stored one (`7.1234568` after `7.1234567515817515`) | not stacked and not merged: stored one grid step later, at `7.123457011738262` |
| `insert_step(4.0, 2.0, 0.5)` on pan | four events — `(4, 0.0) (4, 0.5) (6, 0.5) (6, 0.0)` — i.e. two steps; not a ramp primitive |
| Device parameter `(0, v) (6, v) (12, max)` | holds to 6, then ramps linearly (`82.55` at 9 for `38.1→127`) |
| Quantized parameter (`Device On`) `(0, 1) (8, 0)` | samples 1.0 at 4, 7.99 and 8.0; 0.0 at 9. Fractional `0.4` accepted, samples 0.0 |
| Foreign-track volume, master volume, song tempo | `create_automation_envelope` raises `RuntimeError: Not a session clip or parameter belongs to another track.` for all three; `automation_envelope` returns `None` (called for the foreign-track volume only) |
| Existing Session **audio** clip, `automation_envelope(vol)` | `None` (it had none) — creation on an audio clip not attempted |
| 400 `create_event` calls / reading 400 events / 400 `value_at_time` | 8 ms / <0.1 ms / 0.3 ms |

## Testing (`tests_unit/`, the only gate)

`python3 -m pytest tests_unit/` — 927 passing at `9bd8095` — is the gate.
On this machine bare `python3` can resolve to Homebrew's 3.15, which has no
pytest; `/opt/anaconda3/bin/python3 -m pytest tests_unit/` is the interpreter
the 927 were counted with (re-run in plan review, 927 passed).
`tests_unit/test_clip_envelope_events.py` drives the production
`ClipEnvelopeHandler` on the production `OSCServer` through `conftest.py`'s
`dispatch`, over fakes: a `FakeParameter` (`min`, `max`), a `FakeEnvelope`
that reproduces the measured rules above (sorted events, inclusive ranges,
inverted range raises, two-per-time cap, linear `value_at_time` that returns
the arriving value at a step, **and an `event.value` deliberately different
from the internal value**), a `FakeClip`
(`automation_envelope` / `create_automation_envelope` raising when one exists /
`clear_envelope`), and a track with `mixer_device.volume|panning|sends` and
`devices[].parameters[]`. `make_envelope_event` is monkeypatched to a plain
record.

It pins:

- **Registration**: exactly the four addresses, each replying on its own
  address.
- **Target parsing**: all four kinds, case/whitespace-insensitive, float
  indices truncated, canonical echo; unknown kind; missing index.
- **Partial-identity failures**: no `track_id` → `("error", msg)`; bad target →
  `(t, c, "error", msg)`; later failure → full echo.
- **Every row of "Errors common to all four"**, including a negative index of
  each kind answering with the real count and never wrapping, and an empty slot.
- **`add`**: ok reply and count; envelope created when absent and reused when
  present; odd argument count; zero pairs; non-numeric, NaN and infinite time
  or value; time beyond the limit; value outside range, including a float32
  round-trip of `max` being accepted; **a rejected request leaves the fake clip
  with no envelope and no new events**; replace-at-time (existing event within
  the tolerance is gone, events elsewhere survive); **the tolerance scales** —
  an existing event `1.5e-6` beats from the named time survives at beat 4 and
  is replaced at beat 40, where float32(stored time) is the named time; a step from a time named
  twice; a time named three times rejected before any write; idempotent
  re-send; a mid-write raise answered as `"error"` naming the count written.
- **`get`**: no envelope → `"ok"` with no pairs, and no envelope created;
  **values come from `value_at_time`, not `event.value`** (the fake makes the
  two differ); a step reads back as two pairs with the two different values;
  range inclusive; one range argument rejected; inverted range rejected; 513
  events → `"error"` carrying the count; every reply element is `int`, `str`
  or `float`.
- **`remove`**: inclusive range; no envelope → `"ok"`, none created; emptied
  envelope still exists; wrong argument count; inverted range; `remove t t`
  with `t` the float32 of a stored time past beat 32 removes that event, and
  `get t t` finds it.
- **`clear_envelope`**: removes the lane; `"ok"` when there was none.
- **One datagram per rejection**: a rejection puts nothing on `/live/error`.
- The Live-free helpers directly (`event_time_windows`, `parse_time_range`,
  `time_tolerance` — `1e-6` at 0 and at 8, one float32 step at 64 and 1000).

**Not covered there, by construction:** every line that touches a real LOM
object. The fakes encode the measurements above; they cannot detect Live
behaving differently in another version, and they do not prove
`Live.Envelope.EnvelopeEvent` accepts what `make_envelope_event` passes — the
probe did. `tests/` mutates a running Live, needs port 11001 and is not part
of the gate; no test is added to it.

## Live verification

Shared precondition for every check: the installed Remote Scripts copy equals
this checkout byte for byte (`diff -rq`) **and** Live has been restarted, or
`/live/api/reload` sent, since it was copied. This lifecycle may not install
into Live, so **none of these run before merge**; they are the user's, after
`mix abletonosc.install`. Method: `API.md` § "The no-probe variant" — send to
11000, read `logs/abletonosc.log`, wrap in `begin/end_undo_step`, restore.

1. **Write + read-back.** On an empty Session clip at `T, S`:
   `/live/clip/add/envelope_events T S "volume" 0.0 0.1 12.0 0.9`. Evidence:
   the `info` line for `add` carrying `"ok", 2`; then
   `/live/clip/get/envelope_events T S "volume"` logs
   `"ok", 0.0, 0.1, 12.0, 0.9` (float32-rounded);
   `/live/clip/get/has_envelopes T S` logs `True`.
2. **The ramp is straight, on screen.** Open the clip's Envelopes tab, choose
   Mixer / Track Volume: a single straight line from beat 0 to beat 12.
3. **It plays from the start of the ramp on every launch.** Fire the clip
   twice; the track fader follows the ramp from its start both times. Only
   eyes can decide this one.
4. **Device parameter, hold then ramp.**
   `/live/clip/add/envelope_events T S "device" 0 1 0.0 v 6.0 v 12.0 max`, then
   `get` logs the three pairs; on screen the lane is flat to beat 6.
5. **Send**, with at least one return track: `… "send" 0 0.0 0.0 12.0 0.6`,
   then `get` logs `0.0, 0.0, 12.0, 0.6` — **not** `0.000316, 0.158489`, which
   is what a read through `event.value` would show.
6. **Replace and step.** Re-send check 1's request: `get` still logs two
   pairs. Then `… "volume" 6.0 0.2 6.0 0.8`: `get` logs four pairs with `6.0`
   twice, values `0.2` then `0.8`.
7. **Remove, then clear.** `/live/clip/remove/envelope_events T S "volume" 6.0
   6.0` → `get` logs two pairs. `/live/clip/clear_envelope T S "volume"` →
   `get` logs `"ok"` with no pairs and, if it was the only envelope,
   `has_envelopes` logs `False`.
8. **Each error case**, reading the `warning` line: empty slot; track index
   past the end; `"filter"` as a target; `"device" 99 0`; value `5.0` on
   volume; an odd argument count. After each, `get` shows the clip unchanged,
   and **no** `/live/error` line was logged for it.
8a. **Read-back replace past beat 32.** On a clip at least 48 beats long,
   `… "volume" 40.3 0.2`, `get`, then re-send `add` with the time exactly as
   `get` logged it and value `0.7`: `get` logs **one** pair near `40.3`, value
   `0.7`. Then `remove` with that logged time as both bounds → `get` logs no
   pair there. (Written through the wire this mostly exercises the floor; the
   case that needs the scaled window is an event recorded or drawn off-grid in
   Live, so if one is to hand, repeat the check on it.)
9. **The has_envelopes listener** (only if nothing else subscribes to it):
   `start_listen/has_envelopes`, then check 1 on a fresh clip — a `Property
   has_envelopes changed` line appears.

Uncovered even then: a reply over the datagram cap cannot be observed from the
log (the cap is enforced before sending, so only the `"error"` path is
visible); behaviour on Live versions other than 12.4.17; Windows.

## Downstream

**Not pin bump only — the pin bump needs a one-line Seshat test change with
it.** The four addresses are additive, no existing reply changes shape, and
`/live/clip/get/has_envelopes` keeps its wire form, so no Seshat *runtime* code
changes. But `test/seshat/osc/vendored_addresses_test.exs` carries a census —
"every fork file that registers an address is covered by a doc-coverage list" —
that globs every `.py` in the vendored fork for `osc_server.add_handler(` and
fails on any such file that is in neither `@handler_files` nor
`@upstream_handler_files`. `abletonosc/clip_envelope.py` is a new registering
file, so the bump fails that test until Seshat adds

    @clip_envelope_file "priv/AbletonOSC/abletonosc/clip_envelope.py"

to `@handler_files`, exactly as `@conversions_file` was added for
`conversions.py`. (Plan review, 2026-12-31, read from the test; the earlier
text here said a new file fails nothing, which is what the census exists to
prevent.) Once listed, the file's four addresses are checked against `API.md`,
which Part 4 satisfies. `SESHAT.md`'s entry for this module must state the
requirement. As with every pin bump, the new code runs only after
`mix abletonosc.install` and a Live restart.

When Seshat *adopts* the addresses (separate work, in that repository): a tool
that sends them, the sent addresses added to an exact-address list in that
test (the handler-file entry is already there from the pin bump), and a
decoder that finds the
status as the first `"ok"`/`"error"` argument rather than at a fixed index.

## Out of scope

- **Listing which parameters carry an envelope** (`Clip.automation_envelopes`,
  measured to work and to expose `.parameter`). Not requested; stays in the
  bucket. It is also what would make `clear_all_envelopes` defensible.
- **`clear_all_envelopes`** — declined in the issue.
- **Curves** — `control_coefficients`. Straight segments only; events are
  created with Live's default coefficients (0.5 ×4) and a read does not report
  them. A user-drawn curve therefore reads back as its breakpoints only.
- **`insert_step`** — a step is two pairs at one time through `add`.
- **Other targets**: `track_activator` (measured automatable), nested rack
  devices and chain mixers (wait on the device path resolver), return and
  master tracks (their clips are not in `/live/clip/*`'s namespace).
- **Arrangement automation, song tempo, another track's parameters** — Live
  refuses all three for a Session clip (measured).
- **MIDI pitch-bend / CC lanes** — still unmeasured; `FORK_GAPS.md` keeps it.
- **`DeviceParameter.re_enable_automation` and its three listen pairs** — same
  bucket, separate item.
- **Fixing `OSCServer.send`'s silent failure on an oversize datagram** — a
  bridge-wide defect affecting every large reply (notes included). This plan
  only avoids it for its own address; it belongs in `issues.md` as its own
  entry, which Part 4 may add as one paragraph but must not fix.
- **Regenerating the `FORK_GAPS.md` inventory** — needs a dump from a Live
  running the new code.

## Open questions

1. ⚠️ **Does creating an envelope on a Session *audio* clip work?** Unknown —
   the probe only created a MIDI clip and would not mutate the user's existing
   audio clips. Reading one was fine (`automation_envelope` → `None`). The
   plan assumes it works, because clip envelopes are not specific to MIDI in
   Live's UI; the handler does not special-case clip type, so if Live refuses,
   the client gets Live's message as an in-band `"error"`. Closed by Live
   verification check 1 run against an audio clip.
2. ⚠️ **Does a playing clip pick up an envelope written while it plays, and
   does the ramp restart on each launch?** Not measurable without firing a clip
   in the user's set and watching it. Assumed yes (it is ordinary clip
   automation). Live verification check 3.
3. ⚠️ **Exact time bounds.** Known only as brackets: writes succeed at
   `100000` and fail at `1e9`; ranges succeed at `±1e6` and fail at `±1e7`.
   The plan sets one limit, `100000`, at a value measured to work for both,
   and refuses anything beyond it itself — so the true bound never has to be
   known. Not worth another probe.
4. ⚠️ **Undo granularity.** How many undo steps one `add` (several LOM calls in
   one tick) registers is unmeasured, and is the subject of the roadmap item
   "One `/live/song/undo` does not revert an OSC-created scene". The plan
   assumes nothing: `API.md` tells the client to wrap the call in
   `begin_undo_step` / `end_undo_step`.
5. ⚠️ **The `has_envelopes` push on first-envelope creation** was not observed
   (the probe ran inside one tick with no listener attached). Live's documented
   contract is assumed; Live verification check 9.
6. ⚠️ **Whether Live merges two events that quantise to one time with equal
   values.** Observed once (float32(⅓) and ⅓, both `0.5`, left one event). It
   does not affect the contract — `add` reports the number of pairs it was
   sent, not a read-back count — and `API.md` should say exactly that.
7. ⚠️ **The scaled time tolerance has not been exercised in Live.** It was
   added in plan review on arithmetic alone (float32 spacing against the
   stored-time grid), after the probes, and no further probe is allowed in
   this lifecycle. The floor of `1e-6` is the measured part; the
   `|t| · 2⁻²³` term only ever *widens* a window, to between one and two float32
   steps, so its failure mode is replacing or removing an event at most that far
   from the named time, which has no musical effect. Live verification check 8a.
