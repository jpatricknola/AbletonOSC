# This fork

`jpatricknola/AbletonOSC` is a fork of [ideoforms/AbletonOSC](https://github.com/ideoforms/AbletonOSC),
maintained as the bridge for [Seshat](https://github.com/jpatricknola/seshat) —
an AI assistant for Ableton Live. Seshat consumes this repository as a git
submodule at `priv/AbletonOSC`; `mix abletonosc.install` copies the tree
wholesale into the user's Remote Scripts directory.

This file lists **every divergence from upstream**, and is the thing to keep
current when a commit lands here. Its complement is [FORK_GAPS.md](FORK_GAPS.md):
what the Live Object Model exposes that this fork does *not* yet — the
inventory a handler is drawn from, kept here because the fork is where the
gap closes. Before the fork, Seshat's additions lived as
four files patched into the user's install at install time, which made the delta
self-describing by construction. A fork loses that property unless someone
writes it down. This is that.

## Why the fork exists

Two things could no longer be done by patching upstream's install:

1. **A second override.** Seshat's extensions ride on `add_handler` being a
   dict assignment — register an address again and the later registration wins.
   That works for handlers. Upstream PR #213 fixes a one-line logger bug in
   `clip_slot.py` that raises a `RemoteScriptError` on *every* clip operation;
   there is no handler seam to override, only the file itself.
2. **Editing upstream's own files.** Upstream PR #208's resilience fixes live in
   the handler base class and in the OSC server's `process()` tick. No
   `add_handler` seam exists there at all.

Upstream is dormant (last merge 2025-11-16, 33 PRs open, some since 2023), so
waiting for these fixes to arrive by upgrade was not a strategy, and the fork's
ongoing cost — merging upstream releases — is close to zero.

## Divergences from upstream

### Fixes to upstream's own code

- **`handler.py` — base invariants exist before `init_api()`.** Upstream's
  `AbletonOSCHandler.__init__` called `self.init_api()` — the overridable
  route-registration hook — *before* creating `listener_functions`,
  `listener_objects` and `class_identifier`, so every subclass registered its
  routes against a half-built object. Touching either listener dict during
  registration raised `AttributeError`, and `class_identifier` did not exist
  yet; worse, the base's trailing `self.class_identifier = None` ran *after*
  `init_api()`, so anything a subclass set early was clobbered back to `None`.
  The bug was latent — no `init_api()` body in this fork reads those
  attributes at registration time, only later from callbacks — which is
  exactly what makes it dangerous: `/live/<class_identifier>/get/<prop>`, the
  address every listener push goes out on, was correct by accident of timing.
  `BrowserHandler` already carried a `hasattr` workaround comment for it.

  The constructor is now ordered `Component.__init__` → `logger` / `manager` /
  `osc_server` → `listener_functions` / `listener_objects` /
  `listener_lom_properties` → `init_state()` → `init_api()`, and the lifecycle
  is declarative rather than positional (`listener_lom_properties` is the
  fork's third listener dict — see the aliasing bullet below):

  - **`class_identifier` is a class attribute.** Base declares
    `Optional[str] = None`; each subclass declares its own in the class
    statement (`class_identifier = "track"`, …). Identity is therefore set
    before the instance exists, and all eleven now-empty subclass `__init__`
    overrides are gone. `ApplicationHandler`, which never declared one at all,
    gains `"application"` (it registers no listeners and uses no generic
    property path, so this changes nothing on the wire — only a hypothetical
    future log line that would have read `None`).
    `SongStructureHandler` keeps its deliberate `"song"`, sharing
    `SongHandler`'s namespace because its pushes go out on `/live/song/…`.
  - **`init_state()` is a new overridable no-op** — the one documented home
    for subclass instance state, guaranteed to run after every base invariant
    and strictly before any route is registered. `ClipHandler`'s
    `_clip_notes_cache`, `BrowserHandler`'s `_index_cache` (whose `hasattr`
    guard and workaround comment are gone), `MidiMapHandler`'s
    `midi_map_handle` and `SongHandler`'s `last_song_time` moved there.
  - **`manager.py` reloads `abletonosc.osc_server` and `abletonosc.handler`
    first.** They previously reloaded *after* `application`, `clip`,
    `clip_slot` and `device`, so a single `/live/api/reload` would construct
    those four handlers on the stale base: `init_state()` never called
    (`AttributeError` on the first `/live/clip/get/notes`) and the old base's
    trailing `class_identifier = None` shadowing the new class attribute, so
    their listener pushes would go out on `/live/None/get/<prop>` — silently.
    Same ordering rule the list already documents for `track_callback` before
    `track`. General reload robustness is a separate, still-open item.

  No address, request shape or reply shape changes. `tests_unit/
  test_handler_lifecycle.py` constructs the *real* `AbletonOSCHandler` outside
  Live for the first time (conftest's `load_handler_module()` stubs the one
  trivial `ableton.v2` base class it needs) and pins the order, the hook, and
  the listener bookkeeping. The subclass *declarations* — each handler's
  `class_identifier` value, and the absence of a subclass `__init__` or any
  `self.class_identifier` assignment — are pinned separately and without
  imports by `tests_unit/test_handler_subclass_contract.py`, which reaches
  all twelve production subclasses by parsing them.

- **`handler.py` — `_stop_listen` unbinds from the stored object.** Upstream
  unbinds the listener from the target it is *handed*. Listeners are keyed by
  track/return index but bound to a LOM object, and indices renumber when
  something is deleted or reordered: delete track 0 of `[A, B, C]` and index 0
  now means B, so a re-subscribe hands the base class B while the stored
  callback belongs to A. `B.remove_name_listener` raises, the base swallows it
  as "likely benign", and the dict entry is dropped anyway — leaving A's
  listener alive forever, still pushing under index 0. `_start_listen` already
  records the true object in `listener_objects`; `_stop_listen` now reads it.

- **`handler.py` — `_start_listen` can subscribe to one LOM property and push
  under another name.** Upstream derives three things from the single `prop`
  argument: the bookkeeping key `(prop, params)`, the push address
  `/live/<class_identifier>/get/<prop>`, and the `add_%s_listener` /
  `remove_%s_listener` accessor names. That forces one OSC listener address per
  observable property, which `Song.View` breaks: it has exactly one observable
  selection property, `selected_track`, and this fork needs two OSC listeners
  over it — `start_listen/selected_track` pushing a regular-track index (or
  `-1`), and `start_listen/selected_track_identity` pushing the
  `(category, index)` pair (see the `view.py` additions below).

  `_start_listen` therefore takes an optional `lom_property`, which splits the
  accessor name off from the key and the address; `None` — every upstream call
  site, and every other one in this fork — means "same as `prop`" and is
  behaviour-identical to upstream. The mapping is *stored*, in a third dict
  `listener_lom_properties`, rather than merely passed: `_clear_listeners`
  reconstructs `(prop, params)` from the key alone and has no way to know an
  alias was ever used, so `_stop_listen` has to recover the LOM name itself or
  `/live/api/reload` would leave the identity listener bound forever, still
  pushing after the handler that owns it is gone. `_stop_listen` reads it with
  a `.get(listener_key, prop)` fallback, so an unaliased or stale key behaves
  exactly as it did before aliasing existed.
  `tests_unit/test_listener_alias.py` covers all of it against the real base
  class.

- **`track.py` — a wildcard track getter answers for every track.**
  Upstream's `create_track_callback` accepts `"*"` in the track-index slot and
  loops over `song.tracks`, but the loop body ends in
  `return (track_index, *rv)` as soon as a callback produces a value — so
  every `/live/track/get/<prop> *` answered for track 0 and stopped.
  Setters, methods and listener registrations were unaffected only because
  their workers return `None` and the loop therefore ran to completion; the
  bug was getters-only, and silent (one plausible-looking reply, no error).
  The wildcard branch now collects `(track_index, *rv)` for every track and
  returns the **list**, which `_dispatch` sends as one datagram per track on
  the concrete request address — the same reply grammar the `*` *listener*
  pushes have always used, so one address never carries two shapes. Ascending
  index order, all-or-nothing on failure (see below). The full contract is in
  `API.md` § Track API; upstream never stated one.

  Two structural consequences, both fork-only:

  - **New module `abletonosc/track_callback.py`.** The factory was a closure
    over `self` inside `TrackHandler.init_api`, and `track.py` imports
    `ableton.v2` through `handler.py`, so nothing about the fan-out could be
    tested outside Live. Lifted out and parameterised on a `get_tracks`
    callable (`TrackHandler` passes `lambda: self.song.tracks`, preserving
    per-dispatch resolution of `self.song`), it is imported by `track.py` and
    covered directly by `tests_unit/test_track_callback.py` — the first
    tests_unit coverage of shipped handler-side code rather than a
    shape-replica. `track.py` keeps a small local helper of the original
    name so every registration line is unchanged.
  - **`manager.py` reloads `abletonosc.track_callback` before
    `abletonosc.track`.** Without it, `/live/api/reload` re-executes track.py's
    `from .track_callback import ...` against a stale module and wrapper edits
    appear not to take.

  **All-or-nothing on error, deliberately.** Within one endpoint the fan-out
  members are homogeneous — the same property read off every track, every
  index valid by construction — so a mid-loop failure means something
  systemic, not that this track is inapplicable. A failure at track `i`
  therefore aborts collection before anything is sent: zero replies and one
  `/live/error ["request", <address>, "wildcard fan-out failed at track i: …", 1, "*"]`.
  No partial fan-out, and no invented multi-error scheme. This differs on
  purpose from the *address* fan-out above, whose members are heterogeneous
  and where one bad match must never silence the rest.

  **The re-raise preserves the exception class** (`_raise_with_track_context`),
  mutating `args` rather than wrapping. `_is_wildcard_skip` classifies by
  exception class, so a composed `/live/track/get/* *` must still see a
  per-track `ValueError` as a `ValueError` to skip an arg-mismatch endpoint
  like `get/send` silently; a `RuntimeError` wrapper would turn every
  documented skip into a per-endpoint error datagram. The same class-based
  test is blind to *when* in the fan-out the exception arrived: a matched
  getter that fails on track 1 after already succeeding on track 0 is
  classified identically to the immediate arg-mismatch case, so it answers
  with nothing at all under composition — not even the replies already
  collected. Pinned by
  `test_composed_wildcard_mid_fan_out_skip_class_failure_is_silent`.

  **Downstream: pin bump only.** No address added, renamed or removed; the
  single-index reply shape, setter silence and listener pushes are all
  byte-identical. See the client guidance under the wildcard note below.

- **`track.py` — mixer listeners join the same bookkeeping.**
  `_start_mixer_listen` never populated `listener_objects`, so `_clear_listeners`
  (which iterates *all* of `listener_functions`) raised `KeyError` on script
  reload whenever a volume or panning listener was active. And
  `_stop_mixer_listen` re-resolved the `DeviceParameter` from the passed track,
  reproducing the wrong-object unbind above. Both now key as
  `("value", (*params, prop))` with the `DeviceParameter` stored, and stopping
  delegates to the fixed base `_stop_listen`.

- **`device.py` — parameter listeners join the same bookkeeping.** The same two
  bugs as `track.py`'s mixer listeners, in the third place upstream listens to a
  `DeviceParameter`: the key was `('device_parameter_value', …)` and
  `listener_objects` was never populated, so `_clear_listeners` raised on reload
  whenever a parameter listener was active — and since `Manager.clear_api`
  iterates its handler list unguarded, every handler after `DeviceHandler`
  (Seshat's three among them) then kept listeners bound to the dead song object.
  Now keyed `("value", (track, device, parameter))` with the `DeviceParameter`
  stored, stopping delegates to the base `_stop_listen`. Also removes a
  `NameError` in the no-listener warning path, which referenced an unbound
  `prop`.

- **`device.py` — listener identity is a tuple of ints, normalised at the
  callback boundary.** Two changes to `create_device_callback` and the
  callbacks behind it, one rule:

  *Parameter listeners.* Upstream's `include_ids` branch passed the raw OSC
  arguments through, so `start_listen/parameter/value` indexed
  `device.parameters[params[2]]` with whatever arrived. A float-sending
  client (TouchOSC, upstream issue #33 — the reason every *other* device
  callback int-casts) raised `TypeError` and could not subscribe at all, and
  any client that did get a subscription had its raw argument types echoed
  back in the push. (An earlier version of this entry said a float start
  keyed a different bookkeeping entry from an int stop, so the stop missed
  and the listener leaked. That is **wrong** and was corrected 2026-08-27 by
  measurement: CPython tuple keys compare numerically, so `("value", (0.0,))`
  and `("value", (0,))` are one dict entry — and pre-fix a float subscribe
  never registered anything at all, because the `TypeError` above aborted it
  first. The pre-fix float defects were the failed subscribe and the raw
  echo, not a key mismatch.) The wrapper now hands the callee the indices
  already cast and truncated to the identity's arity, and the parameter
  listener pair casts the third itself: exactly three ints, used for the
  `DeviceParameter` lookup, the `("value", (track, device, parameter))` key
  and the echo in both pushes.

  *Property listeners.* Upstream registered
  `/live/device/{start,stop}_listen/{name,type,class_name}` **without**
  `include_ids`, so the wrapper stripped both indices before `_start_listen`
  saw them. The push carried the bare value with no track or device echo, and
  the key collapsed to `(prop, ())` — one subscription per property for the
  whole process, where subscribing a second device silently stopped the
  first. Both are now registered `include_ids=True`: `name` subscribes per
  device and pushes `(track_id, device_id, name)` on `/live/device/get/name`,
  the same shape as the query reply. `get/` and `set/` stay without ids —
  their indices come from the wrapper's `(track_index, device_index, *rv)`
  reply envelope, and adding ids there would echo them twice.

  `type` and `class_name` are not observable in Live at all (measured
  2026-08-27 against 12.4.3 via `dump_lom`: `Live.Device.Device` has no
  `add_type_listener` / `add_class_name_listener`), so subscribing to those
  two answers a structured `/live/error` and always did. They stay registered
  for an explicit refusal rather than an unknown-address silence; the
  measurement is recorded in `API.md` § Device API so it is not re-derived.

  **Downstream: pin bump only.** No address added, renamed or removed. Seshat
  sends no `/live/device/{start,stop}_listen` address from `lib/`; the only
  thing it consumed here was `API.md`'s warning against these listeners,
  which is replaced by the real contract in the same pin. Pinned by
  `tests_unit/test_device_listeners.py`.

- **`scene.py`, `clip.py`, `clip_slot.py` and the `device.py` property pair —
  the same identity rule, applied everywhere it was still missing.** The
  device fix above established the rule; these four call sites did not follow
  it. Upstream's `create_scene_callback` (`include_ids`),
  `create_clip_callback` and `create_clip_slot_callback` (`pass_clip_index`)
  each int-cast their indices for the *LOM lookup* and then handed the callee
  `params[0:]` — the raw OSC arguments — while `create_device_callback`'s
  `include_ids` branch normalised its two indices but appended `*params[2:]`
  untruncated. Measured Live-free against master on 2026-08-27, that produced
  three defects:

  1. **The push echoed the client's number types.** `start_listen/name 0.0`
     pushed `/live/scene/get/name (0.0, 'A')` — a float32-tagged scene id
     where the query reply for the same property echoes an int, and the
     asymmetry persisted for the life of the subscription.
  2. **A non-integral float subscribed one object and keyed another.**
     `start_listen/name 0.7` subscribed scene **0** (the lookup truncates)
     but keyed `("name", (0.7,))` and pushed `0.7`: a push attributed to a
     scene that does not exist, and a listener `stop_listen/name 0` could
     never find — leaked until reload.
  3. **A trailing extra argument poisoned the key.** `start_listen/name 1 99`
     keyed `("name", (1, 99))`, pushed a bogus third field a decoder reads as
     data, and leaked against the well-formed `stop_listen/name 1`.

  All four wrappers now build the identity themselves — `(scene_index,)`,
  `(track_index, clip_index)`, and for `device.py` a new `id_count` keyword on
  `create_device_callback` (default 2, the parameter pair registers 3) — and
  pass exactly that to the callee. Truncation is uniform: arguments past a
  subscription's identity are ignored everywhere, and too *few* arguments
  remain a structured `/live/error`, unchanged. The parameter pair's wire
  behaviour is untouched by the refactor; `tests_unit/test_device_listeners.py`
  passes unmodified, which is the proof. `handler.py` needed no change — it
  was always correct given a canonical key. Downstream: **pin bump only**;
  Seshat sends none of these listen addresses (its listens are
  song/track/return_track/master) and every index it sends is an integer, so
  no well-formed client sees any difference at all.

- **`track_callback.py` — the same identity rule, for the last wrapper that
  still predated it.** `create_track_callback`'s `include_track_id` branch got
  the index half right — `track_index` is `int(params[0])` on the concrete
  path and a generated `range()` int on the wildcard path, so there was never
  a float defect here — but it then appended the raw OSC tail after it:
  `func(track, *args, tuple([track_index] + params[1:]))`. Nothing bounded
  that tail, and because `handler.py` pushes `(*params, *value)`, every
  argument past the index entered the bookkeeping key *and* every subsequent
  push. Measured Live-free against the production `TrackHandler` on
  2026-08-27:

  1. **A trailing extra poisoned the key and leaked the listener.**
     `start_listen/name 0 99` keyed `("name", (0, 99))` and pushed
     `/live/track/get/name (0, 99, 'drums')` — a bogus third field a decoder
     reads as data. The well-formed `stop_listen/name 0` missed the key ("No
     listener function found"), leaking the subscription until reload.
  2. **The mixer pair leaked the same way, silently.**
     `start_listen/volume 0 7` keyed `("value", (0, 7, 'volume'))`;
     `stop_listen/volume 0` missed it with **no** warning at all, because
     `_stop_mixer_listen` is deliberately silent when nothing matches (that
     silence is what makes re-listening idempotent).
  3. **The wildcard amplified it set-wide.** `start_listen/name * 42` put the
     stray argument into *every* track's key, so a well-formed
     `stop_listen/name *` leaked one listener per track.
  4. **Non-numeric extras were accepted and echoed.**
     `start_listen/volume 1 junk` subscribed without error and pushed the
     string `'junk'` as a field on `/live/track/get/volume` — the tail is
     never cast, so garbage in the key and garbage on the wire, no
     `/live/error`.

  The branch now hands the callee exactly `(track_index,)`. That one edit
  fixes both `include_track_id` pairs — the plain property pair and the mixer
  pair — because all four call sites are listener registrations whose callees
  treat `params` purely as identity plus push prefix; `handler.py`,
  `track.py` and `manager.py` needed no change. The non-listener branch still
  passes `tuple(params[1:])` untouched, which `get/send` reads its send index
  out of. Pushes therefore always carry `track_index, value` in the
  query-reply shape, and `stop` ends a subscription however the `start` was
  spelled. `return_track.py` was audited at the same time and is clean: every
  per-property pair there keys on the *parsed* index and the master triple on
  a `"master"` sentinel, so no extra argument is ever read. Downstream:
  **pin bump only** — Seshat sends `/live/track/start_listen/<prop>` with
  exactly one integer index and no track `stop_listen` at all. Pinned by
  `tests_unit/test_track_callback.py` and
  `tests_unit/test_track_listener_identity.py`.

- **`clip_slot.py` — logger format args.** Cherry-picked from upstream PR #213.
  `self.logger.info(track_index, clip_index, rv)` passes an `int` where a format
  string belongs, raising inside every clip-slot callback and flooding Live's
  `Log.txt`.

- **`handler.py` / `osc_server.py` — per-message resilience.** The behaviour is
  upstream PR #208's — one failing message no longer aborts the rest of that
  tick's queue, which matters because Seshat sends ordered multi-message
  sequences — but the mechanism has moved since it was first hand-applied.
  `process()` keeps its try/except inside the recvfrom loop, per #208. The
  handler-local catches are gone: `_call_method` and `_set_property` now let
  exceptions propagate, because every callback invocation is caught
  per-message by `OSCServer._dispatch`, which turns the failure into the
  structured `/live/error ("request", …)` envelope described below instead of
  an uncorrelatable log line. Later messages in the same bundle and later
  queued datagrams still execute; `tests_unit/test_handler_envelope.py` pins
  both properties without Live.

  **Not taken from #208:** its reply-to-sender-port routing. Listener pushes go
  to the fixed response port regardless, so that change buys nothing here and
  touches reply correlation.

- **`application.py` — the unsolicited startup datagram is gone.** Upstream's
  `ApplicationHandler.init_api` ended with
  `self.osc_server.send("/live/application/get/average_process_usage")` — a
  bare send, no arguments, not a reply to anything, fired at every
  initialisation and every `/live/api/reload`. On the wire it is
  indistinguishable from a getter reply that lost its payload, so a client
  correlating replies by address either mis-attributes it to a pending
  request or has to special-case it; `API.md` carried a ⚠️ telling clients to
  ignore it, which is documentation standing in for a fix. Removed
  2026-08-29. Startup traffic is now `/live/startup` alone, and that
  notification stays exactly where it was in `init_api`.

  The address itself is untouched — `/live/application/get/average_process_usage`
  still answers a query normally. Only the unrequested send is gone, so no
  correct consumer can notice: there was nothing to correlate it against.

  `tests_unit/test_application.py::test_construction_sends_only_startup`
  pins it, and the merge hazard is the one recorded against `application.py`
  in § "Additions to upstream's code" — taking upstream's file back restores
  this send silently, along with dropping every address added there.

- **`pythonosc/osc_message_builder.py` — the int32 window is the signed
  one.** `_get_arg_type` chose int64 only when `bit_length() > 32`. Python's
  `bit_length()` ignores the sign bit, so every value in `[2**31, 2**32)` —
  and its negative mirror `(-2**32, -2**31]` — was tagged `i`, and then
  `struct.pack(">i", …)` raised. `OSCServer.send` catches `BuildError` and
  only logs, so the **entire reply datagram** disappeared: no reply, no
  error address, nothing on the wire for the client to time out against
  except silence. The check is now the actual signed range
  (`-2**31 <= value < 2**31` → `i`, otherwise `h`), which is what upstream
  already did for anything wider.

  Reachable from any int-valued reply; the concrete case is Live's note ids
  on `/live/clip/get/notes_extended` and the id-keyed addresses, where
  `API.md` documents the width a client's decoder must tolerate.
  `tests_unit/test_int_encoding.py` pins tag selection at both boundaries
  and round-trips each one over the loopback socket.

  **Merge hazard.** `pythonosc/` is vendored, so a wholesale refresh from
  upstream pythonosc reintroduces the drop; the test above is the tripwire.

### Deliberate changes to upstream's behaviour

Not bug fixes and not extensions: places where upstream works as intended and
this fork intends something different. All of these are **security** changes,
so treat any merge that reverts one as a regression, not a preference.

- **`osc_server.py` — the OSC socket binds loopback only.** Upstream's
  `OSCServer.__init__` defaults `local_addr` to `('0.0.0.0', OSC_LISTEN_PORT)`,
  i.e. every local IPv4 interface. That is a reasonable default for upstream,
  whose users drive Live from phones, tablets and other machines on the LAN. It
  is the wrong default here: every OSC address can control Live, there is no
  authentication anywhere on the wire, and Seshat's only client is on the same
  machine. The default is now `('127.0.0.1', OSC_LISTEN_PORT)`. `Manager`
  constructs `OSCServer()` with no arguments and logs `_local_addr`, so the new
  bind is used and visible in `Log.txt` with no other change.

- **`osc_server.py` — the default reply address is never retargeted.** Upstream's
  `process()` reassigned `self._remote_addr` to the source of the most recent
  datagram, so listener pushes, `/live/startup`, `/live/error` and `/live/test`
  followed whichever client spoke last. (Upstream's own comment concedes this
  prevents listeners from more than one IP.) That assignment is gone; the default
  remote stays `('127.0.0.1', OSC_RESPONSE_PORT)` as constructed. The
  per-callback reply path in `process_message()` is untouched — it still answers
  the originating hostname on the response port, which after the bind change can
  only be loopback.

  **Merge hazard.** Either change is easy to lose: nothing fails, and locally
  everything keeps working, because loopback traffic is unaffected by both. The
  regression is silent remote exposure. Seshat's `vendored_addresses_test` greps
  this file's `osc_server.py` for the loopback default and for the absence of the
  `_remote_addr` assignment, and for this section of `SESHAT.md`. If a networked
  controller (TouchOSC and friends) is ever wanted, it gets an **explicit opt-in
  bind constant plus a security design** — do not restore the wildcard default.

- **The test harness — `tests/` is opt-in and inert, `tests_unit/` is the
  gate.** Upstream ships one test tree, `tests/`, whose `__init__.py`
  constructs an `AbletonOSCClient` and sends `/live/api/reload` **at module
  scope**. Collecting tests from the repository root — which is what
  `CONTRIBUTING.md` told contributors to do, `pytest` with no arguments —
  therefore bound the reply port and reloaded the bridge under whatever
  session the user had open, before a single test ran. The tests themselves
  assumed upstream's blank default template (exactly 4 tracks, 8 scenes, no
  clips, no devices on track 0), left mutated state behind whenever an
  assertion failed, and made every clip test depend on successfully recording
  live audio.

  In this fork:

  - `tests/__init__.py` is inert. It re-exports `TICK_DURATION` and
    `wait_one_tick()` and nothing else touches the network. It also puts the
    repository root on `sys.path` from `__file__` rather than upstream's
    cwd-dependent `sys.path.append(".")`, and imports the client absolutely
    (`from client import …`) rather than upstream's `from ..client import …`,
    which pytest cannot resolve when the checkout directory name is not a
    Python identifier — this working copy is `ableton-osc`.
  - New `tests/conftest.py` owns the only `AbletonOSCClient` in the tree, in a
    session-scoped fixture gated on **`ABLETONOSC_LIVE_TESTS=1`**. It skips —
    never errors — when the variable is unset, when reply port 11001 is busy
    (Seshat's `beam.smp` holds it whenever Seshat is running), and when Live
    does not answer `/live/test`. The reload happens there, once per opted-in
    session. It also holds the set-discovery fixtures (`num_tracks`,
    `num_scenes`, `num_return_tracks`, `midi_track`, `audio_track`,
    `empty_midi_slot`, `midi_clip`, `audio_clip`) and the
    `restored_*_property` context managers that put the set back in `finally`.
  - Every `tests/test_*.py` was rewritten to discover the set instead of
    assuming it, to stop its listeners and delete its clips in `finally`, and
    to `skip` when the open set cannot meet a precondition.
  - New `pytest.ini` sets `testpaths = tests_unit`, so bare `pytest` collects
    only the Live-free gate. New `requirements-dev.txt` (pytest only) and
    `.github/workflows/test.yml` (Python 3.11/3.12) make that gate CI.
  - `client/client.py` binds its reply socket to `127.0.0.1` instead of
    `0.0.0.0`, so the loopback-only policy above holds for the bundled client
    too. A busy port now raises `OSError` out of `__init__`, which the fixture
    turns into a skip.
  - `CONTRIBUTING.md`'s Tests section documents both suites and their real
    preconditions, and its Live-reloading section says `/live/api/reload`
    rather than the non-existent `/live/reload`.
  - `tests_unit/conftest.py`'s `Component` stub carries a **`song`**
    attribute, and the module offers **`bind_song(handler_class, song)`**.
    Live supplies a handler's song through
    `ControlSurface.component_guard()`, which `manager.py` constructs every
    handler inside — `Component.song` is a read-only property over the
    `song=` constructor argument — so `self.song` is populated from the first
    line of `init_state()`/`init_api()`. `SongHandler` and `ViewHandler` rely
    on that: they bind `self.song` and `self.song.view` into `partial()`s
    while the constructor is still registering addresses, which no
    post-construction `handler.song = ...` fixture could satisfy.
    `bind_song()` returns a per-test subclass whose `song` is a class
    attribute, which is the Live-free image of that guarantee; the stub keeps
    `song` a plain attribute rather than a property so the suite's existing
    post-construction assignments still work. Any future handler that reads
    `self.song` at registration time is testable the same way.

  The port collision with Seshat is deliberately *not* worked around: it is the
  interlock that stops this suite from firing `stop_listen` at properties
  Seshat is subscribed to. When Seshat is up, the suite skips itself.

  **Merge hazard.** See the merge-hazards section: `tests/__init__.py` is an
  upstream file, and a merge that takes upstream's version silently restores
  the import-time reload.

### Additions to upstream's code

- **`introspection.py` + `application.py` — `/live/application/dump_lom
  [path]`.** Upstream's `introspection.py` was an unused log-only helper;
  it is now the walker behind FORK_GAPS.md. The handler writes every class
  reachable from `Live` (members classified as property ro/rw, method,
  listener), Max for Live's `_MxDCore.LomTypes` exposure tables, and this
  server's registered addresses to one JSON file (default
  `logs/lom_dump.json`). `tools/lom_gaps.py` diffs the two sides into the
  generated inventory in `FORK_GAPS.md`. `manager.reload_imports` reloads
  `introspection` so the walker is hot-reloadable like the handlers, and
  `abletonosc/__init__.py` imports it eagerly so that line has an attribute
  to reload — it must never go back to being imported inside the `dump_lom`
  callback, which made the whole reload abort on any session where that
  address had not been fired. The walk records members registered directly on
  a module (Boost.Python free functions such as
  `Live.Conversions.audio_to_midi_clip`) under the module's qualname with
  `"kind": "module"`, alongside the classes; see `BLIND_SPOTS.md` for what
  dropping them used to hide. `tests_unit/test_lom_gaps.py` pins the report's
  module tables and signatures, constant rendering, enum/vector exclusions,
  Markdown escaping and separate totals.

  **`/live/application/dump_lom_instances` — the same module's second half.**
  Everything above records what Live *declares*. This address holds real
  objects and reads them, writing `logs/lom_instances.json`: each object's
  actual type, the value type behind each property, and what every read
  returned or raised. It is the only channel that can answer the second
  question — every one of Live's 894 properties has a getter and not one
  carries a docstring, so a property's value type exists nowhere in the
  interpreter and no static walk can reach it (`BLIND_SPOTS.md` blind spots 4
  and 5).

  Three things a merge or a refactor must not undo:

  - **It takes no path from the wire, and that is deliberate.** `dump_lom`
    above accepts one and is the fork's single outstanding violation of its
    own write-side rule (`issues.md`, Low; `API.md` § "Handlers that name a
    file to read"). The two addresses therefore state *different* policies for
    the same hazard, on purpose. A reader who "fixes" the inconsistency by
    giving the new address a path argument has doubled the violation rather
    than removed it; the fix runs the other way.
  - **It never calls a listener member.** `add_*_listener`,
    `remove_*_listener` and `*_has_listener` are recorded and skipped. This is
    what keeps the walk clear of a running consumer: Seshat subscribes to song
    tempo, signature, `is_playing`, `root_note`, `scale_name`, groove/swing,
    `tracks`, `return_tracks` and the master mixer params, and a stray
    `stop_listen` would unsubscribe it silently.
  - **A method is called only when it is provably argument-free.** The
    predicate is a `get_`/`is_`/`has_`/`can_` prefix, plus a Boost.Python
    docstring parsing to a signature that takes only the receiver, plus
    absence from `READ_METHOD_DENYLIST`. Measured 2026-08-30 against Live
    12.4.5: 44 of 589 methods carry a prefix, 18 take only the receiver, and
    three of those 18 are `Live.Licensing.PythonLicensingBridge` methods that
    this fork's own "reachable is not desirable" rule shuts. The denylist
    holds *qualified* names for that reason.

  The output is **set-scoped**, unlike `lom_dump.json`, and deliberately a
  separate file: `tools/lom_gaps.py` does not read it and `FORK_GAPS.md` is
  not generated from it. `tests_unit/test_instance_walk.py` pins the
  predicate, the cycle guard, the depth bound, full traversal of structural
  vectors, the recursion cap for note/warp-marker payload vectors, the
  never-call-a-listener rule and the record shape.

- **`application.py` — the application-level address table, and the
  `get_application()` seam.** Upstream registers three addresses out of a
  21-member `Live.Application.Application`: `get/version` (major and minor
  only), `get/average_process_usage`, and — this fork — `dump_lom`. Added
  here, all read-only except the last two:

  - **Dialog state.** `get/open_dialog_count`, `get/current_dialog_message`,
    `get/current_dialog_button_count`, plus a listen pair on the count. The
    July 2026 audit recorded "dialog detection needs AX" as a Live
    limitation; it was this fork gap. See `API.md` § "Detecting dialogs" for
    the listen-the-count-then-read pattern, which exists because only
    `open_dialog_count` is observable.
  - **Exact version identity.** `get/version_string`, `get/bugfix_version`,
    `get/build_id`, `get/variant` — upstream's `get/version` answers "12.4",
    which does not say which bugfix release or which edition is running, and
    the edition decides which LOM members exist at all.
  - `get/has_option` — an **option-key lookup**, echoing the key verbatim so
    a burst can be correlated. It shipped on 2026-08-29 documented as an
    Options.txt query and is not one: measured against Live 12.4.5 the same
    day, `Application.has_option` takes exactly 64 hexadecimal characters —
    a digest of an internal option name, with no public name→key mapping —
    and rejects everything else. The address was **kept rather than removed**
    (a well-formed key does answer, and `FORK_GAPS.md`'s doctrine is that no
    gap is out of scope for want of a consumer asking for it); what was wrong
    was the documentation. Three fork divergences follow, none of them
    upstream's: the key is validated **at the handler** — 64 chars,
    `[0-9a-fA-F]`, no case-folding — so Live's unusable C++ rejections
    (`basic_string`, `Key contains non-hex characters`) are unreachable
    through this address; the rejection is a `ValueError` **on purpose**,
    because that is in `OSCServer.WILDCARD_SKIP_EXCEPTIONS`, so a
    `/live/application/get/*` sweep carrying a non-key string skips this
    endpoint instead of emitting a `/live/error` nobody asked for; and the
    ok path **logs its answer** at `info`, where every other custom
    application getter logs nothing, because the reply port is not always
    bindable and an unreadable address is how the wrong contract shipped
    unnoticed (see `API.md` § "The no-probe variant", whose "custom handlers
    log nothing" bullet now carries this exception). Also
    `get/peak_process_usage` (+ listen pair),
    `get/number_of_push_apps_running`, `get/unavailable_features` and
    `get/control_surfaces` — the last two flattened into a single reply with
    no count prefix, exactly like
    `/live/track/get/available_input_routing_types`. `control_surfaces`
    returns **class names only**: the audit found the objects had no value to
    Seshat, and an object-valued element could not be encoded at all.
  - `show_message` and `show_on_the_fly_message`, each called with the text
    and **nothing else**, so Live's `buttons` parameter keeps its
    `OK_BUTTON` default. `press_current_dialog_button` is deliberately absent
    from the wire (a dialog may guard unsaved work), so the bridge must never
    raise one offering choices the remote cannot make. The two decisions are
    one decision; widening the call reopens both.

  **The seam.** All of the above bind the application object into their
  callbacks at `init_api()` time, and it is resolved through a one-line
  module-level `get_application()` rather than by calling
  `Live.Application.get_application()` inline. That exists for testability:
  `tests_unit/` substitutes the seam with a fake before constructing the
  handler — the application-object image of conftest's `bind_song()` — which
  is what keeps that suite's `Live` stub *empty*, with no pretend Live
  behaviour in it. Resolving during construction is safe in production
  because `manager.py` builds every handler inside
  `ControlSurface.component_guard()`, with Live fully up, and ableton.v2's
  own components call `Live.Application.get_application()` while
  constructing.

  Upstream's own `get_version` and `get_average_process_usage` callbacks are
  left byte-identical and still reach Live inline, so they bypass the seam
  and are not exercised by `tests_unit/` — a deliberate trade that keeps the
  upstream block conflict-free.

  **Merge hazard.** A merge that takes upstream's `application.py` wholesale
  deletes every address above *and* the seam, and silently restores the stray
  startup datagram (see § "Fixes to upstream's own code"). Nothing else in
  the fork imports these addresses, so nothing would fail to load and no
  existing test would notice their absence on its own. The tripwire is
  `tests_unit/test_application.py`, which constructs the real handler and
  asserts the registration table by *equality*
  (`test_registration_table_is_exactly_this`), so a dropped address fails
  there and an undocumented new one does too. A narrower merge — one that
  keeps `has_option` registered but reverts its handler body, silently
  dropping the key validator and the ok-path log line — passes that
  equality check unnoticed; `test_has_option_rejects_a_malformed_key` is
  the tripwire for that case.

- **`clip.py` — `quantize` in the generic methods list.** From upstream PR #198
  (that PR's warp-marker and extended-note work is not taken). Gives
  `/live/clip/quantize track_id, clip_id, grid, amount` via the existing
  `_call_method` path. `grid` is Live's `GridQuantization` enum — **not**
  `RecordingQuantization`, and **not** what this file said until 2026-07-31.
  The enum was measured against a running Live on that date (one clip per
  value, probe notes chosen so every candidate grid lands distinguishably,
  `amount` 1.0, read back with `/live/clip/get/notes`, identical in 4/4 and
  6/8):

  | Value | Grid | | Value | Grid |
  |---|---|---|---|---|
  | 0 | no grid | | 5 | **1/16** |
  | 1 | 1/4 | | 6 | 1/16 triplet |
  | 2 | 1/8 | | 7 | 1/16 triplet |
  | 3 | 1/8 triplet | | 8 | 1/32 |
  | 4 | 1/8 triplet | | ≥9 | invalid — nothing moves |

  So sixteenths is **5**, not `8`. The previous claim here (`g_8_bars=1 …
  g_half=5, g_quarter=6, g_eighth=7, g_sixteenth=8, g_thirtysecond=9`) was
  wrong in every row, as was the matching claim that there are no triplet
  grids — 1/8T and 1/16T are reachable, and only this way. There is no 1/2
  grid and no bar-length grid. Whether the song's `swing_amount` colours the
  result is **unverified** — the property is now settable (see the `song.py`
  entry below), so this is finally testable, but it has not been tested.

  Seshat's `quantize_clip` never puts these integers in front of the model: it
  takes a string grid (`"1/16"`, `"1/8T"`, …) and maps it in one private
  function, `Seshat.Tools.Handlers.grid_quantization/1`, so a future
  correction is a one-line change. The address **never replies**, so a wrong
  integer is silent everywhere except in Live.

- **`song.py` — `swing_amount` in `properties_rw`.** One line in the existing
  list, which the generation loop turns into `/live/song/get/swing_amount`,
  `/live/song/set/swing_amount`, and the matching `start_listen`/`stop_listen`.
  Upstream lists `groove_amount` but not `swing_amount`, and the two are not
  interchangeable: `Song.groove_amount` (LOM, 0.0–1.3 in practice — Ableton's
  own Move script clamps it to `GROOVE_AMOUNT_MAX = 1.3125` and renders it as
  `round(min(x, 1.3) * 100)`%) only *scales* grooves already assigned to clips
  from the Groove Pool. Until D-2 nothing in this bridge could assign one
  (`Clip.groove` is an unserializable LOM object, commented out in `clip.py`'s
  TODO list with upstream's observed failure), so on a set with no grooves
  assigned upstream's knob did nothing at all; `/live/clip/set/groove` is what
  makes it mean something now — see the groove-family entry below.
  `Song.swing_amount` (LOM: float, get/set/observe, 0.0–1.0, "affects MIDI
  Recording Quantization and all direct calls to `Clip.quantize`") is the
  property that makes plain MIDI swing, and it is what Seshat's
  `set_swing_amount` and its session mirror need. The property is present in
  Live 12 Suite's own LOM table (`_MxDCore/LomTypes.pyc`) and both read and
  written by Ableton's Push code (`pushbase/quantization_component.pyc`, which
  also holds a `@listens('swing_amount')` slot — so the generated listener is
  sound), where the user-facing encoder clamps it into 0.0–0.5.

  Because these addresses are generated by a loop rather than written as
  literals, Seshat's `vendored_addresses_test` cannot see them the usual way;
  it greps this file's `song.py` for `swing_amount` instead. An upstream merge
  that drops the line is otherwise invisible — every other song address still
  answers, and swing sets fail the silent way all OSC fails.

- **`track.py` — `insert_device` in the generic methods list.** One quoted
  string in the list upstream already keeps `delete_device` and
  `stop_all_clips` in, registering `/live/track/insert_device
  [track_id, device_name[, position]]`. Added by A-3 alongside the return and
  master forms in `return_track.py`, so `Track.insert_device` (a Live 12.3+
  member) is reachable on all three track categories rather than on two of
  them. The existing loop supplies dispatch, the `*` wildcard fan-out and the
  structured `/live/error` on failure, so the regular-track form stays silent
  on success like every other `/live/track/<method>`; only the return and
  master forms reply, because those are the ones whose callers need the new
  device's index. See § Merge hazards — it is the only fork-owned entry in
  that list.

- **`song.py` — `begin_undo_step` and `end_undo_step` in the generic methods
  list.** Two lines in the existing list, which the loop turns into
  `/live/song/begin_undo_step` and `/live/song/end_undo_step` (no arguments, no
  reply, exactly like `undo`). `Song.begin_undo_step()` / `Song.end_undo_step()`
  demarcate one undo step explicitly: everything a control-surface script
  changes between the two calls collapses into a single entry in Live's undo
  history. It is the same mechanism Ableton's own Push script uses
  (`pushbase/undo_step_handler.pyc` in Live's shipped Remote Scripts).

  Without them, Live groups script-driven mutations into undo steps by its own
  rules, and those rules are activity-sensitive: measured on Live 12.4.3
  (2026-08-01), `create_track` then `write_midi_notes` collapsed into **one**
  undo step — a single undo deleted the whole track, notes and all — while the
  same pair with an intervening timed-out call landed as two. Seshat wraps every
  tool dispatch in a `begin`/`end` pair (`Seshat.Tools.Handlers.call/2`) so one
  tool call is exactly one undo step.

  Behaviour measured on Live 12.4.3 (2026-08-01) and relied upon by the Elixir
  side: an empty `begin`/`end` pair leaves the undo history untouched (so
  read-only tools can be wrapped too, and no mutating-tool list has to be kept
  in sync); an unmatched `end` is logged as an ordinary method call with no
  exception and no history effect; and `begin` does **not** refcount — with two
  outstanding, the first `end` closes the step. A leaked `begin` therefore
  self-heals at the next wrapped call's `end`.

  Because these addresses are generated by the loop rather than written as
  literals, Seshat's `vendored_addresses_test` cannot see them the usual way; it
  greps this file's `song.py` for both names instead, the same way it does for
  `swing_amount`. An upstream merge that drops either line is otherwise
  invisible — the sends still go out, nothing answers them anyway, and undo
  silently goes back to reverting whole conversations.

- **`view.py` — `/live/view/show_view`, `/live/view/hide_view`,
  `/live/view/focus_view`, `/live/view/get/is_view_visible`,
  `/live/view/set/detail_clip`, the selected-track identity trio, A-4's four
  object-valued `get/` rows, and the focus-and-selection reads
  (`get/focused_document_view` + its listen pair, `get|set/highlighted_clip_slot`).**
  The first Seshat addresses to live in an
  upstream file rather than in a handler of our own: they belong to the View
  API by every other measure, and splitting them into a fourth module would
  put two `ViewHandler`s in `manager.py`. Upstream can
  *select* a track, scene, clip or device but cannot bring the pane those live in
  into view, put a pane away, or report which panes are open —
  `Application.View.show_view`, `.hide_view`, `.is_view_visible` and
  `song.view.detail_clip` have no OSC address at all. Seshat's view steering
  (every mutating tool ends by showing what it changed) needs the first:
  selecting a clip nobody can see is not confirmation that anything happened.

  The three setters are **silent**, like upstream's setters — an unknown view
  name or an empty clip slot is logged to `Log.txt` and nothing goes on the wire,
  because a steering send must never fail or delay the tool it follows.
  `get/is_view_visible` is the exception and follows the fork's getter rule
  instead: it **always replies**, `[view_name, "ok", 1|0]` or
  `[view_name, "error", message]`, echoing the name it was asked about, because
  a caller waits on it and silence must mean only "this extension isn't
  installed". Live raises on an unrecognised name there — unlike `show_view`,
  which ignores one — so the error arm is reachable and costs a fast reply
  rather than a guard timeout.

  `hide_view` passes its name through verbatim like the others, but only
  `Browser` and `Detail` truly hide (measured against Live 12 Suite,
  2026-07-31): hiding `Session` shows Arranger and vice versa, and hiding
  `Detail/Clip` or `Detail/DeviceChain` flips the detail panel to its other tab
  rather than closing it. Seshat's `hide_view` tool therefore offers a narrower
  enum than this file accepts.

  **The identity trio — `/live/view/get/selected_track_identity` and its
  `start_listen` / `stop_listen` pair — plus a behavioural change to three
  upstream getters in the same file.** `song.view.selected_track` accepts a
  regular track, a return track or the master, and this fork can put any of the
  three there (`/live/view/set/selected_track`, `/live/return_track/select`,
  `/live/master/select`). Upstream's getters resolve it through `song.tracks`
  alone — `list(self.song.tracks).index(...)` — so the fork could *put*
  selection on a return or the master but not *report* it: `get/selected_track`,
  `get/selected_clip` and `get/selected_device` all raised `ValueError` instead
  of replying, and `start_listen/selected_track`'s push raised **inside Live's
  listener callback**, which is outside `OSCServer._dispatch`'s per-message
  catch, so no push and no `/live/error` went out at all — just a traceback in
  `Log.txt`. `get/selected_device` raised the same way whenever a regular track
  was selected but no top-level device was.

  The identity getter answers `(category, index)`, where `category` is the
  address-family prefix that reaches that track (`"track"`, `"return_track"`,
  `"master"`; the master is always index 0). The three legacy getters keep their
  shapes and answer `-1` outside their index space — `-1`, `(-1, scene)`,
  `(-1, -1)`, and `(i, -1)` for a regular track with no top-level device (none
  selected, or one nested inside a rack chain). Full contract in `API.md`
  § Selected-track identity. This is a **behavioural divergence inside an
  upstream file**: upstream raises where the fork now answers, so a merge that
  takes upstream's three getter closures reverts it silently — every address
  still exists, and a client only sees errors return the moment a return or the
  master is selected.

  Two structural consequences:

  - **New module `abletonosc/track_identity.py`** holds the whole resolution
    (`identify_track`, `selected_track_identity`, `selected_track_index`,
    `selected_device_indices`), importing nothing Live-side, on the
    `track_callback.py` model: at the time, `view.py` imported `Live` at module
    scope, so logic left as a closure inside `ViewHandler.init_api` could never
    have been reached by `tests_unit/` — the extraction predates the loaders
    that later made the module reachable (see the A-4 entry's Live-free
    tripwires paragraph below). `tests_unit/test_track_identity.py` drives the
    shipped module directly. It is also the module the inverse resolvers landed in —
    `resolve_track` / `resolve_device`, added by A-4's object-valued reads
    (see that entry below), and what A-3 (return/master `Track` parity) will
    build on.
  - **`manager.py` reloads `abletonosc.track_identity` before
    `abletonosc.view`**, for the same reason it reloads `track_callback` before
    `track`: `view.py` does a `from` import of the resolvers, so reloading it
    afterwards is what rebinds them.

  The listen pair observes the same single LOM property as the legacy
  `selected_track` listener and pushes under its own name, via the base class's
  `lom_property` alias (see the `handler.py` aliasing bullet above). The two
  coexist: distinct bookkeeping keys, one LOM property, two callbacks, and
  stopping one does not touch the other.

  `/live/view/set/selected_device`'s reply — the one view setter that echoes —
  is **kept, deliberately, settled 2026-08-27**. It is upstream's own behaviour;
  silencing it would be a permanent behavioural divergence in an upstream file
  with breakage risk for non-Seshat clients, to remove one datagram. Seshat's
  `FollowCam` ignores it.

  **`focus_view`, and the two focus-and-selection reads that answer it.**
  `Application.View.focus_view` is *not* `show_view`: `show_view` makes a pane
  visible, `focus_view` gives it keyboard focus, and Live's menu-command
  validation reads focus rather than visibility — measured 2026-08-30, when
  `Create > Convert Melody to New MIDI Track` stayed disabled after
  `show_view("Session")` plus an OSC clip selection and enabled only once the
  Session grid was clicked. `FORK_GAPS.md` had dismissed the member as
  overlapping `show_view`, which is what kept it closed; that note is corrected.
  The handler is **silent**, like `show_view`/`hide_view`.

  Because `focus_view` is fire-and-forget, two reads exist to check it and the
  selection it steers, and both are fork-only:

  - **`/live/view/get/focused_document_view`** follows the fork's *getter*
    rule, not the silent-setter rule: it always replies, `["ok", name]` or
    `["error", message]`, so silence keeps meaning only "this extension is not
    installed". ⚠️ **Partial verification.** Live answers `Session` or
    `Arranger` and nothing else, so it cannot report that the Browser or a
    Detail pane holds focus — `focus_view("Browser")` left this read unchanged
    (measured 2026-08-30). It proves focus is on the *wrong* document view; it
    can never prove focus is right, and `API.md`'s row is the only place that
    says so.
  - **Its `start_listen`/`stop_listen` pair is the one pair in `view.py` whose
    subject is `Application.View`, not `Song.View`**, and it is the reason the
    two wrappers exist instead of two `partial()`s. `Live` is an *empty stub*
    under `tests_unit/`, so this file's contract with that suite is that every
    `Live` dereference happens at **call** time; binding
    `Live.Application.get_application().view` into a `partial()` at
    registration time would raise `AttributeError` while constructing the
    handler and take the whole Live-free suite down.
    `test_constructing_the_handler_never_touches_live` asserts that contract
    directly. `_start_listen` itself is untouched — it already takes its target
    as a parameter, keys on `(prop, params)` and unbinds from the *stored*
    target, so a subject that is not `Song.View` costs the shared helper
    nothing. ⚠️ `add_focused_document_view_listener` is **unmeasured**: the
    inventory's `obs: yes` is the usual evidence, but if Live does not expose
    the accessor, `start_listen` raises into a `"request"` error. The getter
    does not depend on it.
  - **`/live/view/get/highlighted_clip_slot`** is an object-valued read in the
    A-4 sense — the LOM member is a `ClipSlot` — answered as the ordinary
    `(track_index, scene_index)` coordinate by the new
    `track_identity.clip_slot_indices`, with `-1, -1` for none. Live documents
    the member as `None` for the Main and Send tracks; that is the none-pair,
    not an error. **No listen pair**: the member is not observable, which makes
    it the *second* object-valued read that could not have one — `API.md`'s
    §Object-valued reads used to say `Track.group_track` was the only such
    member, and now names both. It is a second, independent confirmation that a
    selection landed: `get/selected_clip` reports the ring, and if the ring and
    the highlighted slot can ever disagree, a menu press acts on something other
    than what the caller believes is selected.
  - **`/live/view/set/highlighted_clip_slot` validates rather than indexes**,
    which is the A-4 setter rule (`set/appointed_device`, `set/groove`) and
    deliberately *not* the `set/selected_*` idiom sitting directly above it in
    the same file. `-1, -1` is exactly what its own getter answers for "nothing
    highlighted", so a client round-tripping its own snapshot through a
    subscripting setter would silently highlight the last scene of the last
    track with nothing on the wire to say so. `-1` is an answer, never an
    argument, and a new address has no upstream-compatibility reason to inherit
    the legacy wrap-around. The setter is expected to be redundant with
    `set/selected_clip` — Live documents the slot as "defined via the selected
    track and scene" — and is carried as insurance, not as a fix. A merge that
    replaces the validation with a subscript reverts this **silently**: every
    address still exists and every good request still works.

  Live-free tripwire for all five: `tests_unit/test_view_focus_reads.py`
  (`clip_slot_indices` itself is `tests_unit/test_track_identity.py`).

  **Downstream: pin bump only.** Six addresses added, none renamed or removed,
  no reply shape changed and no listener push gaining fields, so Seshat's
  `vendored_addresses_test` picks the literals up from `view.py` with no
  decoding change. The reads are worth *wiring* on the Seshat side — a
  `focus_view` steer has no other confirmation — but nothing breaks if they
  are not.

- **`osc_server.py` + `manager.py` — `/live/error` carries the request that
  failed.** Upstream catches a raising callback nowhere near the callback: the
  exception unwinds out of `process_message()` into `process()`'s per-datagram
  `except`, which is the only place it is logged, and by then `message.address`
  and `message.params` are long out of scope. The log record is relayed onto
  `/live/error` by `manager.py`'s `LiveOSCErrorLogHandler`, so what reaches a
  client is one formatted string — `"Error handling OSC message: Index out of
  range"` — with nothing in it to say *which* request died. A client that just
  sent a query cannot tell whether that error is its own, so it can only wait
  out its timeout. For Seshat, whose whole query pipeline is serialized behind
  one in-flight request, a vanished track index therefore stalled every OSC read
  in the process for a full five seconds.

  Both dispatch branches now funnel through one private helper,
  `OSCServer._dispatch`, which invokes the callback with both halves of the
  request still in hand and sends a two-shape contract on the same address:

  | Payload | Meaning |
  |---|---|
  | `["request", address (s), message (s), arg_count (i), *request_args]` | The request `address` + `request_args` failed in its handler callback; `message` is the exception text. `address` is always the address **the client actually sent** — for a wildcard request that is the pattern, the only address the client can correlate a pending request against, and the concrete callback address rides in `message` as `"in <callback_address>: <detail>"`. Sent **instead of** a reply — the request gets no other answer. |
  | `["log", message (s)]` | An AbletonOSC error with no originating request (parse failures, socket errors, reload failures, a handler's own internal error logs). Never correlatable. |

  The correlated contract covers exactly: uncaught exceptions from ordinary
  callbacks (both direct and wildcard dispatch), exceptions from the generic
  `_call_method` path, exceptions from the generic `_set_property` path, and
  invalid handler return values (anything that is not a tuple, a list of
  tuples, or `None`). It does **not** cover
  every semantic rejection in the fork — see the scope note below.

  `arg_count` makes the variable tail explicit and keeps a zero-argument request
  from needing a special case. `request_args` are `message.params` echoed back
  through `OscMessageBuilder`, so each keeps its wire type — note that an OSC
  `f` is 32-bit, so a client comparing the echo against what it sent must
  round-trip its own value through 32 bits first.

  The structured send goes out **directly via `self.send`**, not through the log
  relay, because the relay has no request context; the record is marked
  `extra={"osc_request_error": True}` and `LiveOSCErrorLogHandler.emit` skips
  marked records, so one failure produces exactly one datagram. (Measured on
  Live 12.4.3, 2026-08-03: the embedded `logging` does deliver `extra` through
  to a sibling handler's `record`.) The file log keeps its error-level line
  either way, now with the offending address in it. `str(e) or
  type(e).__name__` guards the empty-message case: a bare `Exception()`
  stringifies to `""`, which would render as a blank rejection in a client.

  **Wildcard matching is escaped and anchored.** Upstream compiled the raw
  request address as a regex (`address.replace("*", "[^/]+")`, matched with
  `re.match`), so `/live/*/get/tempo` also reached
  `/live/scene/get/tempo_enabled`, `/live/track/get/*` reached
  `/live/track/get/clips/name`, and any regex metacharacter in a pattern was
  interpreted as regex. Patterns now compile as
  `"[^/]+".join(re.escape(part) for part in address.split("*"))` and are
  matched with `fullmatch`. The contract this encodes: **`*` is the only
  supported metacharacter** (OSC's `?`, `[]`, `{}` and every regex character
  are literal — a documented non-goal, not an accident); `*` matches **one or
  more** non-`/` characters within a single address segment (`[^/]+` is kept
  deliberately — switching to OSC-1.0's zero-or-more would silently widen what
  existing Seshat patterns match); and patterns match **complete registered
  addresses only**. Replies from wildcard fan-out still go out on the concrete
  callback address, as before.

  **Wildcard fan-out failures are isolated.** Upstream ran matches in one
  try-free loop, so a matched callback raising anything outside
  `ValueError`/`AttributeError` aborted the remaining matches. Each match now
  dispatches independently through `_dispatch` and a failure never terminates
  the loop. The legacy skip set — endpoints that simply don't apply to the
  pattern request — is preserved **narrowly**: `ValueError`, `AttributeError`,
  and (new, the confirmed abort case) `IndexError`, when a matched endpoint
  reads a positional argument the pattern request omitted. Skips are logged at
  debug naming the concrete callback and send nothing. `TypeError` and
  `KeyError` are deliberately **not** in the set — both commonly indicate a
  real handler defect, and no broad exception class proves an argument-shape
  mismatch — so they, and every other exception, become the structured
  `("request", <pattern>, "in <callback>: <detail>", …)` error above while the
  remaining matches still run. Widening the skip set waits on per-route
  argument schemas (`issues.md`, endpoint contract inventory). The former "legacy uncorrelated error" outcome
  for wildcard failures is gone entirely.

  **`IndexError` is qualified by argument count** (`_is_wildcard_skip`), because
  the class alone carries both meanings. Live's LOM raises
  `IndexError("Index out of range")` from an out-of-range collection subscript
  — verified in `logs/abletonosc.log`, traceback through `track.py`'s
  `self.song.tracks[track_index]` — and that is the single most common way a
  request is legitimately refused. An unqualified skip would answer
  `/live/track/get/* 99` with **nothing at all**: no reply, no error,
  indistinguishable from a pattern that matched no endpoint, on the fork's most
  frequent rejection. The reproduced abort case is the opposite shape — a
  pattern carrying *no* index reaching an endpoint that reads `params[0]` — so
  `IndexError` is skipped only when `message.params` is empty, and a bad index
  (which always arrives as the argument that produced it) always reports. The
  residual imprecision is deliberately one-sided: a multi-argument pattern
  reaching an endpoint that wants one argument more than it sent (e.g.
  `/live/device/get/* 0 0` and an endpoint reading `params[2]`) reports instead
  of skipping — a correlated error naming that endpoint, with every other match
  still replying. The endpoint-contract-inventory item's per-route schemas are what remove the guess.

  **Wildcards are a fan-out, not a query — do not reach for them as a batching
  shortcut.** A pattern produces one reply per matched endpoint, each on its own
  concrete address, plus possibly an error on the pattern address. Seshat's
  `Transport.query/3` awaits a single reply, and its `/live/error` clause is
  ordered first and cancels the timer, so a wildcard sent through it resolves on
  whichever datagram lands first and discards the rest — and one failing match
  fails the whole query even while the other endpoints reply successfully.
  Correlating the error on the pattern is still right (the concrete address has
  no pending request to match, which is exactly the uncorrelated error this
  change removed); the mismatch is cardinality, so a fully successful wildcard
  is just as wrong through `query/3`, only silently. `query_batch/2` over the
  concrete addresses is the answer. Nothing in Seshat sends a wildcard today.

  **The same applies to the track-index argument wildcard.**
  `/live/track/get/<prop> *` is also a fan-out — one reply per regular track,
  all on the *same* concrete address, `track_index` leading each payload — so
  it must not go through `Transport.query/3` either, and for the identical
  cardinality reason: the query resolves on whichever track's datagram lands
  first and drops every other track. Correlating on the address cannot
  disambiguate them, only the leading `track_index` can. `query_batch/2` over
  concrete track indices remains the answer, and it is what Seshat already
  does. Nothing in Seshat sends `*` in a track index today. If a
  one-round-trip multi-track read is ever wanted, `Transport` needs a
  fan-out-aware receive path (collect N replies keyed by `track_index`, with
  its own completion rule) — a consumer decision, not something this repo can
  supply.

  **Reply validation replaced the `assert`.** Upstream checked handler return
  values with `assert isinstance(rv, tuple)` — stripped under `python -O`, and
  an uncorrelated crash otherwise. An invalid return now raises an
  explicit `TypeError` inside the same boundary, so it comes back as the
  structured error naming the request and the offending handler, identically
  for direct and wildcard dispatch. The error deliberately names only the
  return's *type*, never its repr — an invalid return may be large, sensitive,
  or capable of pushing the error datagram past UDP limits. A `None` return
  still sends nothing; `()` still sends an empty reply.

  **A list of tuples is a multi-reply.** Fork-only, added with the track
  argument-wildcard repair below. A callback may return a `list` whose every
  element is a tuple, and `_dispatch` then sends **one datagram per element**,
  in list order, all on the same reply address (the concrete callback address
  under a wildcard pattern). An empty list sends nothing, exactly as `None`
  does. Validation covers the whole list *before* the first send, so a list
  containing a non-tuple yields the structured `TypeError` error and zero
  replies — never a partial fan-out. This is the mechanism, and the only
  mechanism, by which a single request produces several replies on one
  address; handlers never call `osc_server.send` for replies themselves,
  which would bypass `_dispatch`'s reply addressing.

  Bundles are covered for free, since `process_bundle` funnels every message
  through `process_message`. `process()`'s outer `try`/`except` stays, guarding
  parse errors; callback failures no longer reach it.

  **Scope: what still doesn't use the correlated envelope.** Audited 2026-08-04
  across every `logger.error` request path. Custom browser and
  return/master handlers deliberately reply with endpoint-specific tuples
  containing `"error"` (and their paired `logger.error` lines still relay a
  duplicate legacy `("log", …)` datagram for the same failure — known, left
  for the endpoint-contract-inventory item in `issues.md` as an explicit behaviour change rather than smuggled in
  here); view-steering setters deliberately log and stay silent;
  `song/get/track_data` can log and return partial output. Only the
  dispatcher boundary sets the `osc_request_error` marker — it means "a
  structured `/live/error` was already sent", and nothing else may claim it.

  **Fire-and-forget caveat.** Seshat sends generic setters and methods with
  `Transport.send_message/2`, which returns once UDP transmission succeeds. A
  structured error arriving later is broadcast for observability but cannot
  retroactively fail that completed tool step; only an address-and-argument
  match against an active `Transport.query/3` fails fast. Honest mutation
  acknowledgement/read-back is separate work. The gain from this change is
  context — which request died, with its arguments — not delivery semantics.

  **Companion Seshat update (required before this commit is consumed, not yet
  done as of 2026-08-04).** Seshat's `vendored_addresses_test.exs` greps this
  file's `osc_server.py` for the exact fragment
  `("request", message.address, detail, …)`, which the `_dispatch` refactor
  renamed (the send now reads `("request", error_address, detail, …)`), so the
  guard will fail against this commit until it is updated to assert the
  refactored send semantically. The same companion change must update
  `API.md` where wildcard failures are documented as
  uncorrelated `"log"` messages, record there that wildcards must not be sent
  through `Transport.query/3` (see the fan-out note above — `query_batch/2` is
  the answer), re-run the Transport and vendored-address tests, and bump the
  AbletonOSC submodule pointer / install verification.
  Record the compatibility result here when that lands.

  `LiveOSCErrorLogHandler.emit` also loses upstream's
  `message[message.index(":") + 2:]`, which raises `ValueError` on any error
  message with no colon in it — swallowed by `logging`, so the relay silently
  dropped that error rather than sending it. A `partition(": ")` strip keeps the
  whole message when there is no prefix.

  **Merge hazard.** Losing either half in a merge is completely invisible: every
  address still answers, every error still shows up in `Log.txt`, and clients
  just quietly go back to paying a full timeout per rejection. Seshat's
  `vendored_addresses_test` greps `osc_server.py` for the structured payload
  (historically the fragment `("request", message.address, …)`; after the
  `_dispatch` refactor its target must be the `("request", error_address, …)`
  send — see the companion-update note above), `manager.py` for the
  `("log", …)` tag and the `osc_request_error` check, and this file for this
  section. `tests_unit/test_osc_server.py` and
  `tests_unit/test_handler_envelope.py` pin the behaviour itself without Live.

- **`track.py`, `clip_slot.py`, `song.py`, `view.py` + `track_identity.py` —
  the nine object-valued reads (roadmap A-4, 2026-08-27).** Every LOM member
  whose value is another LOM object was unreadable over the wire: the generic
  property loops hand the OSC builder an unencodable value, which becomes an
  error or a `None`. Nine new addresses, all in this fork, none upstream:

  | Address | Reply |
  |---|---|
  | `/live/track/get/group_track` | `track_index, group_track_index` (`-1` ungrouped) |
  | `/live/clip_slot/get/clip` | `track_index, clip_index, clip_index_or_-1` |
  | `/live/song/get/appointed_device` | `category, track_index, device_index` |
  | `/live/song/set/appointed_device` | (silent) |
  | `/live/song/{start,stop}_listen/appointed_device` | pushes the getter's triple |
  | `/live/view/get/selected_chain` | `category, track_index, device_index, chain_index` |
  | `/live/view/get/selected_parameter` | `category, track_index, device_index, parameter_index` |
  | `/live/view/get/mod_mapping_device` | `category, track_index, device_index` |
  | `/live/view/get/mod_mapping_parameter` | `category, track_index, device_index, parameter_index` |

  The reply pattern — indices into the collections the existing address
  families already accept, prefixed by the `(category, index)` track identity,
  `-1` for "none or not representable at top level", the **reply-only**
  category `"none"` when the member itself is `None` — is documented in
  `API.md` § "Object-valued reads" and is what the later object-family items
  (groove, racks/chains, cue points) are specified against. Nothing existing
  changes shape: every address is new, so downstream needs a pin bump and
  nothing else.

  Four of the five files are **upstream files gaining fork-owned addresses**,
  the `begin/end_undo_step` precedent. The `appointed_device` trio is
  deliberately hand-written and kept *out* of `song.py`'s generic
  `properties_r` / `properties_rw` lists (a merge that absorbed it into one
  would change the address's shape, and those lists are already a merge
  hazard of their own). `clip_slot.py`'s `get/clip` is registered with
  `pass_clip_index=True` — without it the callee receives `params[2:]`, empty
  for a two-argument get, and would have no index to answer with; that flag's
  comment no longer says "the listen pair only".

  All the resolution lives in **`track_identity.py`** (`group_track_index`,
  `clip_slot_indices`, `owning_track_identity`, `device_identity`,
  `parameter_identity`, `chain_identity`, plus the inverse resolvers
  `resolve_track` / `resolve_device`, which `view.py` now imports too for
  `set/highlighted_clip_slot`), so it can be covered exhaustively as plain functions
  parameterised on `song`, with no handler or OSC server in the way.
  `owning_track_identity`
  climbs `canonical_parent` with a 16-level cap: the cap is what keeps a
  cyclic parent chain from hanging Live's UI thread, and exhausting it is a
  loud `ValueError` → `/live/error` rather than a sentinel. ⚠️ The ascent and
  cross-class `==` are **not yet measured against a running Live** (tier-2
  only: Live 12.4.3's own `Push2/track_selection` climbs `canonical_parent`
  off a `Live.Chain` to reach a track); see the plan's Live verification
  checks 3, 6 and 7.

  `set/appointed_device` is the only setter, and it *validates* rather than
  indexes: `"none"`, an unknown category, a negative or out-of-range index and
  a master index other than `0` are each a `ValueError`. That is a deliberate
  divergence from the legacy `/live/view/set/selected_track`, which inherits
  Python's negative indexing and silently selects the last track on a `-1`.
  New addresses have no upstream-compatibility reason to repeat that.

  `manager.py`'s `reload_imports` moves `abletonosc.track_identity` up, ahead
  of `song` and `track` as well as `view` — all three now `from`-import it.
  See § Merge hazards.

  The Live-free tripwires are `tests_unit/test_track_identity.py` (the
  resolvers), `tests_unit/test_object_reads.py` (the two wrapper-borne
  addresses, `/live/track/get/group_track` and `/live/clip_slot/get/clip`,
  dispatched through the real handlers) and — added afterwards, once the
  `Component` stub gained a `song` — `tests_unit/test_song_object_reads.py`
  and `tests_unit/test_view_object_reads.py`, which dispatch the other seven
  addresses through the real `SongHandler` / `ViewHandler`: the registrations,
  the reply shapes, the `getter=` push address, `stop_listen` bookkeeping
  across `clear_api()`, and every `set/appointed_device` rejection arriving as
  a structured `/live/error`. What none of them can prove is the behaviour
  against real LOM objects — the ⚠️ ascent and `==` questions above stay open
  until someone runs A-4's Live verification checks.

- **`device.py` — DeviceParameter description addresses.** Upstream's
  parameter surface is numeric: `get/parameters/{name,value,min,max,is_quantized}`,
  the singular `get/parameter/{value,value_string,name}` and the two setters.
  That is enough to *move* a parameter and not enough to *explain* one, so
  seventeen fork-owned addresses were added to `init_api`, closing ten
  `Live.DeviceParameter.DeviceParameter` member gaps (FORK_GAPS § Closed,
  "Device parameters — numeric only"):

  | Bulk (one element per parameter) | Per parameter |
  |---|---|
  | `get/parameters/display_value` | `get/parameter/display_value`, `set/parameter/display_value` |
  | `get/parameters/state` | `get/parameter/state` |
  | `get/parameters/is_enabled` | `get/parameter/is_enabled` |
  | `get/parameters/automation_state` | `get/parameter/automation_state` |
  | `get/parameters/default_value` | `get/parameter/default_value` |
  | `get/parameters/original_name` | `get/parameter/original_name` |
  | — | `get/parameter/value_items`, `get/parameter/short_value_items` |
  | — | `parameter/begin_gesture`, `parameter/end_gesture` |

  All seventeen are new, all under `/live/device/` (regular tracks only, like
  the rest of the family), all hand-written callees under
  `create_device_callback` with no `include_ids`. **Nothing existing changes
  shape**: no reply, push or error envelope moves, and no listener is added or
  changed — downstream needs a pin bump and nothing else.

  Three decisions worth keeping:

  - **Parallel bulk lists, not a combined record address.** A record buys no
    latency — `API.md` § "Round trips cost ticks, not datagrams" measured a
    burst of N addresses answering inside one tick, identical to a single bulk
    endpoint — and `value_items` is variable-length per parameter, so it could
    not sit in a fixed-arity record. Parallel lists are also what Seshat's
    `get_device_parameters` already zips.
  - **Two graceful-empty rules, both deliberate divergences from "let it
    raise".** `value_items` / `short_value_items` on a non-quantized parameter
    answer the three indices and no items instead of a `/live/error` (Live
    raises on that read, and a client describing a whole device would collect
    one error per continuous parameter on its reply socket);
    `default_value` that raises becomes OSC nil in that parameter's own slot,
    so one such parameter cannot poison a bulk reply or shorten it out of
    alignment with `get/parameters/name`. Both are broader than upstream's own
    `_get_property` (`handler.py`), which catches only `RuntimeError` for the
    same "does not apply" case; these two catch bare `Exception`, deliberately,
    for the reason above, and log the exception at debug level rather than
    `_get_property`'s info level, so it stays out of the way on the ok path
    but is still visible if a future Live starts raising here.
    A bad *index* is still a structured error either way.
  - **Every address is registered with a literal string, never built in a
    loop.** Seshat's `vendored_addresses_test` scrapes
    `add_handler("/live/...")` literals plus the `methods` / `properties_r` /
    `properties_rw` lists, and checks each address it finds appears verbatim in
    `API.md`. An address assembled from a format string would be invisible to
    that tripwire, so the block is seventeen literal registrations.

  `state` and `automation_state` are Boost.Python enums (int subclasses) and go
  on the wire as integer codes, cast with an explicit `int()` — the same
  convention as `/live/device/get/type`. ⚠️ The codes, the exception
  `value_items` raises, `default_value` on a parameter without one, what
  `display_value =` does with an unparsable string, and an unmatched
  `end_gesture` are all **unmeasured**: measurement needs a probe in the
  installed copy, which the environment refused. `API.md` § "Parameter
  description" carries the same ⚠️ markers and the Live verification checks are
  in the archived plan. The Live-free tripwire is
  `tests_unit/test_device_parameters.py` (55 cases: reply shapes and OSC types
  for all seventeen, both graceful-empty rules, float-index normalisation, the
  structured errors, and that the pre-existing numeric addresses still answer
  unchanged). See § Merge hazards.

- **`clip.py` — the extended-notes block (twelve addresses).** Upstream
  describes a note as five numbers: `/live/clip/get/notes` calls
  `get_notes_extended` and then flattens each `MidiNote` to
  `(pitch, start_time, duration, velocity, mute)`, and `/live/clip/add/notes`
  builds a five-field `MidiNoteSpecification`. Everything else Live knows about
  a note — the `note_id` it assigned, `probability`, `velocity_deviation`,
  `release_velocity` — was thrown away on the way out and unwritable on the way
  in, and without an id on the wire the whole id-keyed half of Live's note API
  was unreachable, including the `/live/clip/remove_notes_by_id` upstream
  already registers. Added here, in one fork-owned block after the existing
  notes handlers: `get/notes_extended`, `add/notes_extended`,
  `get/selected_notes_extended`, `get/selected_notes`, `get_notes_by_id`,
  `apply_note_modifications`, `duplicate_notes_by_id`, `select_notes_by_id`,
  the deprecated `replace_selected_notes` / `set_notes` pass-throughs, and
  `select_all_notes` / `deselect_all_notes` in the generic `methods` list.
  `API.md` § "Extended notes (note ids)" is the wire contract.

  Decisions worth keeping:

  - **One canonical field order, defined once.** `EXTENDED_NOTE_FIELDS` at
    module scope is `(pitch, start_time, duration, velocity, mute, probability,
    velocity_deviation, release_velocity)`, and every replier and parser in the
    block derives its order from it, so no two addresses can disagree about
    what the sixth number means. The first five are exactly upstream's order,
    which is what lets a client upgrade by widening its stride; `note_id` is
    appended last on replies rather than living in the tuple, which makes the
    *add* form the same group truncated to eight — Live assigns the id, so it
    is never sent. A matching `EXTENDED_NOTE_COERCIONS` table types the fields
    on the way in (int pitch, float times and velocities, `bool(int(...))`
    mute), so a float-sending client such as TouchOSC needs no conversion of
    its own. Upstream's `clip_add_notes` coerces nothing and is deliberately
    left that way — its wire behaviour must not change.
  - **The old addresses were not edited at all.** `clip_get_notes`,
    `clip_add_notes` and `clip_remove_notes` are untouched, which is why their
    replies are byte-identical rather than carefully kept so;
    `tests_unit/test_clip_notes.py` pins the five-field reply against notes
    that *do* carry the extended fields, so a future "tidy-up" that routes the
    old address through the new flattener fails.
  - **`add/notes_extended` is silent, on purpose.** `add_new_notes`' return
    value is unmeasured, so a reply would be a guess; clients read the new ids
    back with one `get/notes_extended`. If a measurement later shows Live
    returns the new notes, giving the address a reply is a follow-up item, not
    a correction.
  - **`apply_note_modifications` validates before it mutates.** The handler
    fetches the cited ids with `get_notes_by_id`, checks that Live returned
    every id the request named *before* setting a single field, then mutates
    the fetched objects and hands the same vector back — so an unknown id is a
    `/live/error` naming it with the clip untouched, rather than a half-applied
    edit. This is the path Live's own Push code takes (fetch → mutate → apply),
    and it is what lets Seshat's `edit_notes` stop composing remove + add,
    which destroys probability, deviation and release velocity on every edit
    and changes the note's id.
  - **A negative `destination_time` is the `None` sentinel** for
    `duplicate_notes_by_id`, because OSC has no null. `-1` is the documented
    spelling and any negative value means the same, so duplicating a note *to*
    a negative beat is not expressible — recorded in `API.md` rather than
    worked around.
  - **The two deprecated members are exposed as pass-throughs**, for LOM
    parity, with the coercions applied and a comment marking them deprecated.
    `get/selected_notes` does *not* call Live's deprecated
    `get_selected_notes`: it flattens the extended vector to five fields, so
    the old shape is available without the old member.
  - **Every address is a literal `add_handler` string** (or a name in the
    `methods` list), for the same reason as the device block: Seshat's
    `vendored_addresses_test` scrapes those literals and checks each appears in
    `API.md`.

  Everything rides the fork's own `create_clip_callback` (§ Merge hazards), so
  indices are normalised, replies get `(track_index, clip_index, *rv)`
  prepended and failures become the structured `/live/error ("request", …)`
  envelope. No listener is added or changed. ⚠️ Whether
  `MidiNoteSpecification` takes the three extended fields as constructor
  keywords, whether a real `MidiNote`'s attributes are writable, what
  `get_notes_by_id` does with an unknown id, what the deprecated members
  actually do, and whether the selection API needs the clip in the detail view
  are all **unmeasured** — measurement needs a probe in the installed copy,
  which the environment refused (the same wall B-2 hit). `API.md` carries the
  same ⚠️ markers and the Live verification checks are in the archived plan.
  The Live-free tripwire is `tests_unit/test_clip_notes.py` (52 cases). See
  § Merge hazards.

- **`song.py` — the `Song` remainder (roadmap C-1, 2026-08-29).** Fifty-eight
  new addresses closing 25 `Live.Song.Song` member gaps: the long tail of
  scalar `Song` state a client could not see or set at all — count-in and
  automation state, scale mode and intervals, Link Start/Stop Sync, tempo
  follower, set identity and time, the mixer preferences, track visibility,
  and five methods. Nothing existing changes shape, so downstream needs a pin
  bump and nothing else.

  | Shape | Members |
  |---|---|
  | `properties_rw` (get/set/listen) | `is_ableton_link_start_stop_sync_enabled`, `overdub`, `scale_mode`, `session_automation_record`, `start_time`, `tempo_follower_enabled` |
  | `properties_r` (get/listen) | `can_capture_midi`, `count_in_duration`, `exclusive_arm`, `is_counting_in`, `re_enable_automation_enabled` |
  | get only, **no listen pair** | `exclusive_solo`, `file_path`, `last_event_time`, `select_on_launch` |
  | hand-written reads | `scale_intervals`, `visible_tracks`, `num_visible_tracks` |
  | fire-and-forget methods | `play_selection`, `scrub_by`, `sync_parameter_changes` |
  | method queries (hand-written, they reply) | `get_beats_loop_start`, `get_beats_loop_length`, `get_current_smpte_song_time`, `move_device`, `find_device_position` |

  Decisions worth keeping:

  - **The list additions are appended as contiguous fork-owned blocks**
    (`properties_rw = properties_rw + [...]`, and a second methods loop after
    upstream's) rather than interleaved with upstream's strings. Those lists
    are upstream's and upstream edits them, so every fork-owned string inside
    one is dropped by a merge that takes upstream's version, silently — the
    hazard § Merge hazards already has to name `swing_amount`,
    `begin_undo_step` and `end_undo_step` for. Eleven more scattered strings
    would multiply it; two commented blocks keep the divergence visible at
    once. See § Merge hazards.
  - **Four members are registered get-only, with no listen pair at all.**
    `exclusive_solo`, `file_path`, `last_event_time` and `select_on_launch`
    have no `add_<name>_listener` in Live 12.4.3, so registering them through
    the loop would manufacture `start_listen` addresses that can only ever
    answer `/live/error AttributeError`. Unregistered, the same send is an
    unknown address: logged, unanswered, honest. This is `application.py`'s
    split `properties_r` / `properties_listen` (C-3) inverted — there the
    exception was the listen list, here the get-only one.
  - **`scale_intervals` and `visible_tracks` are hand-written, and their
    listen pairs go through `_start_listen`'s `getter=` hook** — without it
    the push would carry the raw Boost vector, which the OSC builder cannot
    encode. `scale_intervals` flattens to ints with no count prefix, like
    `/live/application/get/unavailable_features`; `visible_tracks` answers
    **indices into `song.tracks`**, the index space every `/live/track/*`
    address already uses, resolved in one pass over `song.tracks` so the reply
    keeps track order. Membership is tested with `in` (identity first, then
    `==`), the same comparison upstream's own `song_get_track_data` relies on
    to map a `Track` to its index — Live may hand back a distinct wrapper per
    access, so `is` alone would be wrong.
  - **The method queries keep the LOM method name verbatim in the address**
    (`/live/song/get_beats_loop_start`, not `get/beats_loop_start`), so
    `tools/lom_gaps.py`'s segment-equality matcher counts the members closed
    with no `ALIASES` entry — the same convention the extended-notes block
    uses. `_call_method` discards return values, which is why these five could
    not ride the methods loop.
  - **`move_device` / `find_device_position` take identities, not objects.**
    The device arrives as the A-4 `(category, track_index, device_index)`
    triple and the target as the `(category, index)` track identity, both
    validated by `track_identity.resolve_device` / `resolve_track` rather than
    used as subscripts, so `"none"`, an unknown category or an out-of-range
    index is a `ValueError` on `/live/error` and never a negative-index
    wrap-around. **Track-level targets only** — a chain has no address in this
    fork until A-1, exactly as `resolve_device` reaches top-level devices only.
    The reply echoes the target identity before Live's return value so several
    can be in flight at once. `song.py` now imports `resolve_track` as well as
    `resolve_device` (the `reload_imports` ordering hazard in § Merge hazards
    already covers that import).

  ⚠️ **Unmeasured**, because the environment denied both the installed-copy
  writes and the UDP sends a measurement needs (Live 12.4.3 *was* running):
  the `count_in_duration` index mapping, the `BeatTime`/`SmpteTime` attribute
  names, the `Live.Song.TimeFormat` int mapping, what the two device-position
  methods return and whether `find` is non-mutating, `overdub`'s relationship
  to `session_record`, `file_path` on a never-saved set, and what
  `sync_parameter_changes` does at all. `API.md` § "Song: method queries"
  carries the same ⚠️ markers and the Live verification checks are in the
  archived plan. A wrong struct attribute name fails loudly (`AttributeError`
  on `/live/error`), never as a plausible wrong number. The Live-free tripwire
  is `tests_unit/test_song_remainder.py` (103 cases: every registration, the
  four absent listen pairs, reply shapes and OSC types, the flattened vector
  reads and their pushes, the struct decodes, and every resolver rejection).

- **The Groove Pool family (D-2)** — one new module, two upstream files gaining
  fork-owned addresses, and the wire-in. Upstream has no groove surface at all
  beyond `Song.groove_amount` in its generic property loop, and that dial only
  *scales* grooves already assigned to clips: `Clip.groove` holds a
  `Live.Groove.Groove`, so it could never ride the generic loops and upstream
  left it commented out in `clip.py`'s `properties_r` TODO list with the
  failure it observed ("Infered arg_value type is not supported"). On a set
  where no human has dragged a groove onto a clip, the knob therefore does
  nothing at all.

  | File | What it gains |
  |---|---|
  | `abletonosc/groove.py` (**new**) | `GrooveHandler` (`class_identifier = "groove"`) — get/set for `name`, `base` and the four amounts, listen pairs for the five observable ones — plus the Live-free pool helpers `GROOVE_FIELDS`, `GROOVE_FIELD_COERCIONS`, `NO_INDEX`, `resolve_groove`, `groove_index`, `clip_groove_index`, `groove_pool_dump` |
  | `abletonosc/song.py` | `/live/song/get/groove_pool` and its listen pair, hand-written beside the `appointed_device` block |
  | `abletonosc/clip.py` | `/live/clip/get|set/groove` and its listen pair, hand-written after the extended-notes block; the `##"groove"` TODO line replaced by a pointer to it |
  | `abletonosc/__init__.py`, `manager.py` | the export, the handler-list entry, and a `reload_imports` entry ordered *before* `clip` and `song` |
  | `tests_unit/` | `test_groove.py` (73 cases), a `load_groove_module()` loader, and the `groove.py` row in the subclass-identifier map |

  Decisions worth keeping:

  - **A handler class of its own, not a block in `song.py`.** Listener pushes
    go out on `/live/<class_identifier>/get/<prop>`, so a `/live/groove/*`
    family structurally requires its own `class_identifier`; folding it into
    `SongHandler` would either mangle the push addresses or mean hand-rolling
    the push path inside an upstream file. Six properties × get/set with five
    listen pairs over one flat indexed collection is exactly `scene.py`'s
    shape, and the handler is written against it.
  - **The resolution lives at module scope**, parameterised on `song` — the
    `track_identity.py` pattern — so `song.py` and `clip.py` can
    `from .groove import ...` (no cycle: `groove.py` imports only `logging`,
    `typing` and `.handler`) and `tests_unit/` can drive the resolvers as plain
    functions. `groove_index` deliberately does **not** import
    `track_identity._index_of`: that helper is private to that module's
    contract, and the `==` scan is three lines.
  - **`-1` is an answer, never an argument — with no exceptions.**
    `/live/clip/set/groove -1` was once specified to clear the assignment, as
    a documented exception to that rule rather than a relaxation of it. **That
    exception has been withdrawn.** Measured against Live 12.4.5 on
    2026-08-29, `clip.groove = None` raises `Boost.Python.ArgumentError` —
    Live's setter is `None(TPyHandle<AClip>, TPyHandle<AAbstractGroove>)` and
    refuses `NoneType` — and no other spelling for "no groove" is documented
    in the LOM (searched, not measured: `GroovePool` has only `grooves`,
    `Clip` has no `remove_groove`/`clear_groove`/`commit`, and the manual's
    **Commit** button has no LOM equivalent). Assignment is therefore one-way,
    and exactly `-1` is now rejected by this fork with a `ValueError` whose
    detail carries `cannot be cleared`, instead of being forwarded to Live for
    a Boost signature traceback. `-2` and below and anything past the end of
    the pool keep `resolve_groove`'s out-of-range `ValueError`, and only a
    validated `>= 0` reaches the collection. This fork now has **no** address
    where `-1` is an argument.
  - **The read is gated on `Clip.has_groove`, not on `clip.groove`'s value.**
    `clip_groove_index(song, clip)` — not `groove_index(song, clip.groove)` —
    is what `/live/clip/get/groove` and its listener push both call, so a read
    and a push of the same clip can never disagree. Live never hands back
    `None` for `Clip.groove`; the flag exists precisely because the member
    always holds an object, so the `is None` guard that works for
    `Track.group_track` (measured: `/live/track/get/group_track 0` answers
    `-1` for an ungrouped track) can never fire for a groove, and an `==` scan
    alone answers a pool index for an ungrooved clip — `0`, indistinguishable
    from a real assignment, which made replaying a read *assign* a groove.
    Identity (`is`) is not a candidate either: Boost.Python hands back a fresh
    proxy on every attribute access, so an `is` scan would collapse every read
    to `-1`. ⚠️ **The gate itself is assumed, not measured** — see the
    measured paragraph below and `FORK_GAPS.md` § `Clip.groove`. `API.md`
    § "Groove API", "Assignment is one-way", carries the wire contract.
  - **`/live/groove/stop_listen/*` resolves nothing.** Every other address in
    the family goes through `resolve_groove`, which validates the index against
    the current pool. Stop deliberately does not: the base `_stop_listen`
    unbinds from the object in `listener_objects`, ignoring whatever target it
    is handed, so resolving first buys nothing and loses the case that matters
    — a groove removed from the pool renumbers it, and an index that has fallen
    out of range would raise, answer `/live/error`, and strand a live listener
    bound to a groove the pool no longer holds until `clear_api`. Stop keys
    straight off the normalised index instead; an index carrying no
    subscription is silent, the way every other handler's stop is. Nothing is
    indexed on that path, so the negative-index wrap `resolve_groove` exists to
    prevent is unreachable there by construction.
  - **`Groove.base` is excluded from the pool dump and has no listen pair.** Its
    wire type is unverified, and the OSC builder drops an entire reply it cannot
    encode — so keeping it out of the five-field dump means an encoding surprise
    breaks one address instead of the whole pool read. It is also the one
    `Live.Groove.Groove` member with no `add_<name>_listener`, so its listen
    addresses are simply not registered (the `properties_r_no_listen` split in
    `song.py`, applied to a rw member).
  - **The pool listener rides the `lom_property` alias.**
    `/live/song/start_listen/groove_pool` subscribes `grooves` on
    `song.groove_pool` while keying and pushing under `groove_pool`, so it fires
    on pool **membership** changes and not on amount edits — subscribe
    `/live/groove/start_listen/<prop>` per groove for those. The alias is the
    mechanism built for `selected_track_identity`; `getter=` is what makes the
    push carry the flattened dump rather than the unencodable collection.
    The pool object is dereferenced at *call* time, not bound into a partial at
    registration, because `Song.groove_pool` is itself observable — Live can
    hand back a different pool object, and a bound partial would go on
    subscribing the one that existed when the script loaded.
  - **Coercion on the way out.** `groove_pool_dump` applies `str` to the name
    and `float` to the four amounts, the same defence `flatten_notes_extended`
    applies: pythonosc infers an OSC type from the Python type and silently
    drops a whole reply it cannot type.

  **Measured against Live 12.4.5 on 2026-08-29.** `clip.groove = None` is
  **rejected** by Live — the reason the `-1` argument was withdrawn, see the
  bullet above. `Groove.base` encodes fine: it is a plain string (`gb_sixteen`
  on a stock "Swing 16ths 66"), so the fear that drove its exclusion from the
  pool dump was unfounded, though the exclusion stays because moving a field
  into the dump is a wire-contract change. The amounts are on a **0–100**
  scale, not the assumed 0.0–1.0 (`timing_amount` read `100.0`). An `==` scan
  over LOM proxies does resolve correctly for at least one class:
  `/live/view/get/selected_clip` answered `(0, 2)` with the selection on scene
  2, and the scene half of that getter — it composes a track index with a
  scene index — is `list(song.scenes).index(...)`.

  ⚠️ **Still unmeasured:** whether `Clip.has_groove` is false for a clip Live's
  UI shows as ungrooved — the premise of the read gate, and never seen to
  answer `False` from this fork; whether `Groove.__eq__` compares the
  underlying object or matches the first pool member (both need a pool holding
  two grooves, which cannot be built over this bridge); how `base`'s values map
  to the 1/4…1/32 grids, `velocity_amount`'s sign at its extremes, whether an
  `.agr` file is reachable through `/live/browser/*` at all, and whether the
  `Clip.groove` observer fires when the pool *renumbers* around an unchanged
  assignment.
  `API.md` § "Groove API" carries the same ⚠️ markers and the Live verification
  checks are in the archived plan. The Live-free tripwire is
  `tests_unit/test_groove.py`.

- **`clip_slot.py` + `track.py` + `device.py` + new `path_safety.py` — three
  addresses that name a file for Live to read, and one rule for all of them.**
  Upstream exposes no way to import an audio file at all: `Track.create_audio_clip`,
  `ClipSlot.create_audio_clip` and `SimplerDevice.replace_sample` are all
  unreachable in stock AbletonOSC, and it has no equivalent of the rule below.
  This fork adds:

      /live/clip_slot/create_audio_clip [track_index, clip_index, name]
        -> [track_index, clip_index, "ok", length]
        -> [track_index, clip_index, "error", message]

      /live/track/create_audio_clip [track_id, name, position]
        -> [track_index, "ok", position, length]
        -> [track_index, "error", message]

      /live/device/replace_sample [track_index, device_index, name]
        -> [track_index, device_index, "ok", file_path]
        -> [track_index, device_index, "error", message]

  Full contract in `API.md` § "Handlers that name a file to read" and the three
  address tables.

  **The wire never carries a path.** `name` is a name *relative to one fixed
  root* — `~/.seshat/generated` — and the handler builds the absolute path
  itself, resolving both sides with `realpath` and requiring the result to be a
  regular file strictly under the resolved root. Nothing is opened and no Live
  method is called on a refused name. Given a fixed root, an absolute argument
  could only name files the relative form already names, so accepting one would
  buy the caller nothing while keeping the "caller-supplied path opened with
  Live's privileges" shape the rule exists to remove.

  This is the fork's **read**-side answer, and it is deliberately not
  `/live/browser/export`'s. `export` is the **write**-side rule: take no
  destination from the wire at all, choose one inside a private root, reply with
  what was written. A read has to name *which* existing file; a write does not.
  `EXPORT_ROOT` is `abspath` + `expanduser` and explicitly **not** `realpath`
  because Seshat re-derives that exact string in Elixir with `Path.expand/1`;
  `IMPORT_ROOT`'s resolved form never leaves the handler, so it can and must
  resolve both sides. One address still violates the write-side rule and is not
  covered here: `/live/application/dump_lom` still writes an arbitrary wire path
  (`issues.md`, Low).

  All three **always reply**, including on every refusal — the `browser.py`
  convention, not the silent-on-success convention of the generic
  `/live/track/<method>` and `/live/clip_slot/<method>` loops they sit beside.
  The `"ok"`/`"error"` discriminator is at a fixed index (2, 1, 2); arity is
  **not** the invariant, and the track address's refusal is three fields against
  its four-field success on purpose. Index errors stay on the structured
  `/live/error` envelope (they raise in the wrapper, before the worker runs);
  everything the worker decides is an `"error"` reply on the request address.

  Structural consequences:

  - **New module `abletonosc/path_safety.py`** (`IMPORT_ROOT`,
    `ImportPathError`, `resolve_import_path`) holds the whole rule, importing
    only `os` and `typing`, on the `track_callback.py` / `track_identity.py`
    model: `browser.py`, the obvious place for it, does `import Live` at module
    scope and has no `tests_unit/` loader, so a rule living there could never be
    tested. `tests_unit/test_path_safety.py` drives the shipped rule directly;
    `tests_unit/test_audio_clip_import.py` drives all three addresses end to end.
    `IMPORT_ROOT` is one constant on one line because Seshat's
    `vendored_addresses_test` asserts that literal, as it does `EXPORT_ROOT`.
  - **`manager.py` reloads `abletonosc.path_safety` before `clip_slot`,
    `device` and `track`**, for the same reason it reloads `track_identity`
    before `view` and `track_callback` before `track`: all three do a `from`
    import of the resolver, so reloading them first would leave the previous
    edit's rule deciding which files Live opens, while the reload logged success.
  - **`tools/lom_gaps.py` gains one `ALIASES` entry**,
    `Live.SimplerDevice.SimplerDevice.replace_sample -> /live/device/replace_sample`:
    the `device` prefix's class list does not include `SimplerDevice`, so
    without it the shipped member would keep being counted a gap. The two
    `create_audio_clip` members need no alias.

  ⚠️ **Unmeasured, and marked so in `API.md`:** what Live raises for a
  non-audio or unreadable file, for a MIDI track's slot, or for an occupied slot
  (the fork refuses an occupied slot itself, on `has_clip`, rather than finding
  out); whether the returned `Clip` is readable synchronously (the reply carries
  `-1.0` for `length` if not); `position`'s units for the Arrangement form
  (assumed beats, passed to Live unmodified, so a wrong assumption is a
  documentation error rather than a code one); and whether
  `device.sample.file_path` reflects the new sample immediately (the reply
  carries `""` if it cannot be read). The Live verification checks are in the
  plan.

  **Merge hazard** — also listed under § Merge hazards: `clip_slot.py`,
  `track.py`, `device.py` and `manager.py` are upstream files this fork now
  edits. A merge that takes upstream's `init_api` for any of the three handlers
  wholesale drops both the registration *and* the path rule with it, and the
  address simply stops existing — which over fire-and-forget UDP looks like
  nothing at all. `tests_unit/` is the tripwire.

### Seshat's own handlers

Four modules that upstream has no equivalent of. Each carries its own header
comment explaining what it adds and why. They are registered at the end of
`manager.py`'s handler list; position is not load-bearing. (`groove.py` is
another fork-owned handler module, documented in the Groove Pool entry above
instead of here because it is inseparable from the `song.py` and `clip.py`
edits it serves. `conversions.py` is one too, documented in its own docstring
and in `API.md` § "Conversions".)

- **`abletonosc/browser.py`** — `/live/browser/*`. Upstream exposes no browser
  API at all. Indexing, search, load-onto-track, bulk export to JSON, and
  preview. `load_item`'s ok reply carries the loaded device's **index** as well
  as its name — `[track_index, uri, "ok", name, device_index]`, where
  `device_index` is the position in `track.devices` that
  `/live/view/set/selected_device` and the `/live/device/*` addresses take, and
  `-1` when the device isn't on the chain yet (asynchronously instantiating
  VST/AU plugins). `load_item` does not always append at the end (an
  instrument lands *before* existing audio effects), and a same-named device
  can already be on the chain, so `_loaded_device` disambiguates by diffing
  the post-load chain against a snapshot taken immediately before the load —
  the device that's new — falling back to a name match, then the last device,
  when diffing doesn't resolve it. Without the index, steering the view onto a
  freshly loaded device would cost a second round trip to re-read the whole
  chain.

  `/live/browser/load_item_on_return [return_index, uri]` and
  `/live/browser/load_item_on_master [uri]` are the same load aimed at the two
  chains upstream can't reach — `browser.load_item` loads onto
  `song.view.selected_track`, which accepts a return or the master perfectly
  well, so all three endpoints share one implementation and differ only in
  target resolution and reply shape. They are separate addresses rather than a
  widened `load_item` so the shipped address keeps its exact shape and the reply
  arity says which index space was targeted:
  `[return_index, uri, "ok", return_name, device_name, device_index]` and
  `[uri, "ok", device_name, device_index]`. The return's name is read back
  **after** the load, because Live renames an empty return the moment its first
  device lands (`A-Return` → `A-Reverb`, measured 2026-07-31).

  Both carry a guard `load_item` doesn't need. Measured 2026-07-31 on both a
  return and the master: loading a *non-effect* item with one of them selected
  does not fail — Live silently creates a new MIDI track and loads the
  instrument there, leaving the target chain untouched. So a return/master load
  is verified twice, by the set's track count being unchanged and by the
  target's chain having gained a device; either check failing is an error reply
  naming what actually happened. The stray track is deliberately **not** deleted
  — reporting it and letting the caller offer to remove it is the lesson of
  Seshat's removed `create_project`.

  `/live/browser/export` takes **no arguments** and chooses its own destination:
  it creates a uniquely named file with `tempfile.mkstemp` inside
  `~/.seshat/browser-exports` (owner-only, created on demand) and returns the
  absolute path it wrote — `[export_path, "ok", total_items]`, or
  `["", "error", message]`, which never names a partial file. It used to take a
  `dest_path` and open it with Live's privileges; that request form is now
  rejected with an error reply and an error-level log line, and nothing is
  written. Since only this handler knows an export's name, it is also the only
  thing that can sweep up an export whose reply never reached the caller: a
  startup-and-pre-export sweep deletes matching **regular** direct children of
  the export root (`os.lstat`, so a symlink is skipped rather than followed) that
  are at least ten minutes old. The age gate keeps an overlapping caller's
  finished export alive — the caller reads the file only after its reply
  arrives, outside any transport ordering, so a later export's pre-sweep can
  run mid-read — while
  bounding how long an orphaned multi-megabyte file survives. The export root is
  derived with `expanduser` + `abspath`, **not** `realpath`, because the Elixir
  consumer derives the same string with `Path.expand/1` and validates the reply
  path against it.
- **`abletonosc/return_track.py`** — `/live/return_track/*` and `/live/master/*`.
  Upstream's track addresses resolve through `song.tracks` only, so return
  tracks and the master are unreachable. `/live/return_track/select` is the same
  gap one level up: `/live/view/set/selected_track` indexes `song.tracks` too, so
  no upstream address can select a return. `song.view.selected_track` itself
  accepts any track — the master included — so that handler is the lookup and
  nothing more, and it is silent, for the same reason as the two view addresses
  above.

  The file covers the whole mixer (name, volume, panning, mute and solo per
  return; volume, panning and cue volume on the master) and the whole **device
  chain**, because every `/live/device/*` address, `/live/track/delete_device`
  and `/live/view/set/selected_device` resolves through `song.tracks` as well:
  `get/devices`, `device/get/name`, `device/get/parameters`,
  `device/get|set/parameter/value`, `device/get/parameter/value_string`,
  `delete_device` and `select_device`, each in a return-indexed and a master
  form. Two departures from upstream's spelling are deliberate. The list getters
  **combine** what upstream splits — one `get/devices` reply carries
  `count, (name, type, class_name)×N` where upstream needs three round trips,
  and one `device/get/parameters` reply carries
  `device_name, count, (name, value, min, max)×N` where upstream needs five —
  because the caller wants all of them together and assembling parallel lists
  from separate replies risks describing two different devices. And
  `delete_device` **replies** (`[…, "ok", remaining]`) where upstream's is
  silent: it is a method with a real failure path, and the alternative is
  sandwiching it between two count reads.

  The master deliberately offers no `mute`, `solo` or `arm`: reading one raises
  `RuntimeError("Main track has no 'mute' property!")` rather than returning
  something falsy (measured 2026-07-31), so `hasattr` feature-detection is
  unsafe on a LOM object and the addresses simply do not exist. Returns have no
  `arm` either.

  The mixer listeners are keyed `(index, "volume")` / `(index, "panning")` /
  `("master", "cue_volume")` and so on, **not** by the bare index. The base
  class's `_stop_listen` derives `remove_value_listener` from the *prop* half of
  the key, which forces every DeviceParameter listener to register under
  `"value"` — so the discriminator has to live in the params half, or
  subscribing a return's pan would silently evict its volume listener.

  Roadmap item **A-3** brought the file up to `Track` parity, adding
  fifty-eight addresses: colour and colour index, the four `has_*_input/output`
  reads, the three output meters, output routing (both `available_*` lists and
  both get/set pairs), the returns' own `mixer_device.sends`, and
  `insert_device` — each in a return-indexed and a master form, except the
  sends (the master has none). Four decisions are worth carrying:

  - The scalar and routing surfaces are **table-driven**: `SCALAR_PROPERTIES`
    and `ROUTING_PROPERTIES` at module scope, each row walked twice — once
    index-keyed for returns, once index-less for the master — through shared
    generic callbacks. Adding a property is adding a row; sixty hand-written
    methods would have said the same thing sixty times.
  - Every *new* master getter carries the **ok/error envelope**, though the
    shipped master getters (`volume`, `panning`, `cue_volume`, `devices`) reply
    with the bare value. Those read a fader and cannot fail; these read members
    the Main track may refuse the way it refuses `mute`, and only an envelope
    can say so. Every getter wraps the read and answers
    `"error", "could not read <prop>: …"` rather than a bare `None`.
  - **No listen pairs for the four `has_*` reads** (constants on a return and
    on the master — the values cannot change; regular tracks have those pairs
    only because upstream's loop registers pairs blindly) and **no input
    routing** (neither has an input section in Live's UI). Both are recorded in
    `API.md` rather than shipped as dead wire surface.
  - The master's plain-property listeners go through
    `_listen_to_track_property`, the mirror image of `_listen_to_mixer_param`:
    there the *object* was wrong, here the *address* is — the base class
    derives it from `class_identifier`, which is `return_track`, so the
    master's pushes would go out on `/live/return_track/get/color`. It writes
    the base class's own bookkeeping dicts, keyed `(prop, ("master",))`, so
    `_stop_listen` and `_clear_listeners` work on it unchanged and need no
    `lom_property` alias (the key's prop half *is* the LOM name).

  `insert_device` **replies** for the same reason `delete_device` does, with
  its `device_index` re-read from the chain (`-1` when the returned device is
  not on it yet, the `load_item` convention). Its regular-track counterpart is
  one string in `track.py`'s generic `methods` list — see the additions section
  above — so `Track.insert_device` is reachable on all three track categories
  rather than on two of them.
- **`abletonosc/song_structure.py`** — `/live/song/{start,stop}_listen/tracks`
  and `.../return_tracks`. Upstream can only listen to *scalar* song properties,
  so nothing fires when tracks are added, deleted or reordered by hand.
- **`abletonosc/clip_envelope.py`** — `/live/clip/add/envelope_events`,
  `/live/clip/get/envelope_events`, `/live/clip/remove/envelope_events` and
  `/live/clip/clear_envelope`. Upstream has no way to create, read or remove a
  clip's automation. The contract is in `API.md` § "Clip envelopes
  (automation)"; what a maintainer needs to keep:

  - **Every address replies in-band**, `"ok"` or `"error", message`, echoing as
    much of the identity as was parsed. Rejections log at `warning`, because an
    `error` record is relayed to the client as a second datagram.
  - **`add` replaces rather than stacks.** Live stacks a second event at an
    existing time and raises on a third, so passing events straight through
    would turn a re-sent datagram into a stray step and then a failure part-way
    through the list.
  - **Values are read through `Envelope.value_at_time`**, not from
    `EnvelopeEvent.value`, which reads back in different units from the ones
    `create_event` takes.
  - **Seshat's pin bump needs a companion edit.** Its
    `test/seshat/osc/vendored_addresses_test.exs` fails on any registering fork
    file it does not list, so the bump must add
    `@clip_envelope_file "priv/AbletonOSC/abletonosc/clip_envelope.py"` to
    `@handler_files`. That test finds addresses by matching a literal
    `add_handler("/live/...")`, which is why the module does not register them
    in a loop. No Seshat runtime code changes.

  Upstream files touched: `abletonosc/__init__.py` (one import), `manager.py`
  (the handler list and the reload list) and `abletonosc/clip.py` (the comment
  above `has_envelopes`).

`browser.py`'s `preview_item` / `stop_preview` use the Live API calls proven by
upstream PRs #204 and #192, with Seshat's own URI resolution and reply envelope.

## Merge hazards

Read this before merging anything from upstream.

Remotes are local config, so a fresh checkout of this repo (including the
submodule checkout `git submodule update --init` creates in Seshat) has only
`origin`. Merging or cherry-picking from upstream needs, once per clone:

    git remote add upstream https://github.com/ideoforms/AbletonOSC.git

- **PRs #182 / #185 rename `/live/clip_slot/duplicate_clip_to` to
  `duplicate_to`, with no alias.** Seshat's `duplicate_clip` tool depends on the
  old name. Merging either PR silently breaks it — silently, because OSC is
  fire-and-forget UDP and an unknown address just does nothing. If you take
  those PRs, either keep an alias registration or update Seshat in the same
  change. Seshat's `audit-osc` workflow is the verifier: it checks every
  `/live/` address in Seshat's `lib/` against the API docs.

- **`clip_slot.py`, `track.py` and `device.py`'s `init_api`, and
  `manager.py`'s reload list — the three file-reading addresses.**
  `/live/clip_slot/create_audio_clip`, `/live/track/create_audio_clip` and
  `/live/device/replace_sample` are hand-written registrations inside otherwise
  upstream `init_api` bodies, and each one resolves its argument through
  `abletonosc/path_safety.py`. A merge that takes any of those three upstream
  files wholesale drops the registration *and* the path rule together: the
  address stops existing, which over fire-and-forget UDP looks like nothing at
  all, and the consumer's import just silently never happens. A merge that
  reorders `manager.py`'s reload list so `path_safety` no longer precedes those
  three is worse than silent — `/live/api/reload` would log success while the
  previous edit's rule kept deciding which files Live opens.
  `tests_unit/test_audio_clip_import.py` and
  `tests_unit/test_path_safety.py` are the tripwires for the registrations and
  the rule; nothing Live-free can catch the reload ordering, so read the
  comments in `manager.py`.

- **`abletonosc/__init__.py`'s imports and `manager.py`'s handler list, for
  `clip_envelope.py` and `conversions.py`.** Both modules live entirely in
  fork-owned files and are wired in only by those two upstream ones. Taking
  either upstream file wholesale unregisters their addresses, and over UDP a
  missing address looks like nothing at all. The unit tests construct the
  handlers directly, so they do not catch a dropped handler-list entry; check
  both files by eye.

- **Anything touching `OSCServer.__init__`'s defaults or `process()`.** The
  loopback bind and the removed reply retargeting are both one-liners against
  upstream, and reverting either is invisible from the machine Live runs on —
  loopback keeps working exactly as before. See the deliberate-changes section
  above.

- **`client/client.py`'s reply socket bind.** Also a one-liner against
  upstream (`127.0.0.1` in place of `0.0.0.0`), and also invisible on the
  machine Live runs on: loopback traffic to this fork's own server is
  unaffected either way. A merge that takes upstream's `client.py` unchanged
  silently re-exposes the reply port on every interface — the same regression
  as the `osc_server.py` bullet above, just on the client side.
  `tests_unit/test_live_suite_inert.py::test_client_reply_socket_binds_loopback_only`
  greps this file for `0.0.0.0` for exactly this reason — run
  `python3 -m pytest tests_unit/` on every merge. See the deliberate-changes
  section above.

- **Anything touching `process_message()`, `_dispatch`, or
  `LiveOSCErrorLogHandler.emit`.** The structured `/live/error` payload lives
  in `OSCServer._dispatch` and `manager.py`'s relay and nowhere else. A merge
  that takes upstream's `process_message` drops `_dispatch` wholesale — the
  `("request", …)` send, the escaped/anchored wildcard matching, the fan-out
  isolation, and the reply-type validation — including the multi-reply
  list-of-tuples contract that the track argument wildcard depends on, whose
  loss would turn every `/live/track/get/<prop> *` reply into a structured
  `TypeError` error — and it reintroduces the handler
  exceptions that `handler.py` no longer catches locally (turning every
  generic method/setter failure back into an aborted tick queue). One that
  takes upstream's `emit` drops the `("log", …)` tag and the
  `osc_request_error` skip, which leaves the structured send *and* a duplicate
  legacy line going out for the same failure. Neither is loud: errors still
  reach `Log.txt` and `/live/error`, and clients just go back to timing out.
  `tests_unit/` fails loudly on most of this — run it on every merge. See the
  additions section above.

- **`device.py`'s `create_device_callback` and its property registration
  loop.** Upstream registers the three `{start,stop}_listen/<prop>` pairs
  without `include_ids` and passes raw OSC arguments through the `include_ids`
  branch, with no `id_count` concept at all. A merge that takes upstream's
  `init_api` reverts every layer of the listener-identity fix **silently**:
  the `name` push goes back to carrying a bare value with no device to
  attribute it to, every device collapses onto one process-wide subscription
  per property, float-indexed parameter subscriptions start failing and
  leaking again, and — the layer `id_count` added — a trailing extra argument
  on the property pair once again keys a bogus subscription that a
  well-formed two-argument stop can never reach. Nothing errors, nothing
  logs, and a client only notices that its mirror is wrong.
  `tests_unit/test_device_listeners.py` is the tripwire — run
  `python3 -m pytest tests_unit/` on every merge. See the deliberate-changes
  section above.

  The same bullet covers the **DeviceParameter description block**: a merge
  that takes upstream's "Get/set individual parameters" section wholesale drops
  all seventeen registrations added above it, with no conflict and no error —
  the addresses simply stop existing and clients go back to timing out.
  `tests_unit/test_device_parameters.py` is that block's tripwire.

- **`scene.py`'s `create_scene_callback`, `clip.py`'s `create_clip_callback`
  and `clip_slot.py`'s `create_clip_slot_callback`.** Upstream's versions of
  all three pass the *raw* OSC arguments into `_start_listen`/`_stop_listen`
  (`params[0:]` / `tuple(params[0:])`) rather than the normalised, truncated
  identity this fork builds. A merge that takes upstream's file reverts the
  identity fix **silently**: pushes go back to echoing float ids where the
  query reply echoes ints, a non-integral index subscribes one object while
  keying and pushing another, and a stray trailing argument keys a
  subscription no well-formed stop can end. Nothing errors and nothing logs —
  a client only notices that its mirror drifts. The three edits are one line
  each and easy to lose in a conflict resolution.
  `tests_unit/test_listener_identity.py` is the tripwire.

  The `clip.py` half of that bullet also covers the **extended-notes block**:
  a merge that takes upstream's `clip.py` wholesale drops the twelve addresses
  and the module-level `EXTENDED_NOTE_FIELDS` / helper functions above the
  class, with no conflict and no error — the addresses simply stop existing.
  Watch upstream **PR #198** in particular: this fork took its `quantize`
  method and deliberately left its extended-note work (see the additions
  section), so merging that PR now means reconciling two different extended
  note contracts, not adding a missing one. `tests_unit/test_clip_notes.py` is
  that block's tripwire.

  Since D-2 the same file also carries the hand-written **groove block** —
  `/live/clip/get|set/groove` and its listen pair, plus the
  `from .groove import ...` at the top and the replaced `##"groove"` TODO line
  inside upstream's `properties_r` literal. A merge that restores that TODO
  line is the dangerous half: it is a *comment*, so nothing conflicts and
  nothing fails, but the file then documents an address as impossible while the
  block below it registers that same address. `tests_unit/test_groove.py` is
  the tripwire for the block itself.

- **Anything touching `track.py`'s `create_track_callback`, or
  `manager.py`'s `reload_imports` list.** In this fork `create_track_callback`
  is a small local helper delegating to `abletonosc/track_callback.py`; a
  merge that takes upstream's nested closure restores the early `return` and
  every `/live/track/get/<prop> *` silently goes back to answering for track 0
  only — one plausible-looking reply, no error, nothing in a log to notice.
  Losing `track_callback.py` itself fails loudly (the import breaks), but
  losing the *delegation* does not. `tests_unit/test_track_callback.py` fails
  on that hazard — run it on every merge.

  A merge that restores upstream's nested closure now reverts **two** fork
  behaviours, not one: the wildcard collection above, and the listener
  identity truncation. The truncation lives in `track_callback.py`'s
  `include_track_id` branch, which hands the callee `(track_index,)` where
  upstream's closure appends the raw params tail — so losing it silently
  reopens the key-poisoning leaks described under § Fixes, for the plain and
  mixer listen pairs alike, and for every track at once through `*`. It is a
  one-line difference inside a branch that otherwise reads identically, which
  is exactly the kind of thing a conflict resolution takes from upstream
  without noticing. `tests_unit/test_track_callback.py` and
  `tests_unit/test_track_listener_identity.py` are the tripwires.

  `reload_imports` is a separate hazard on the same list. It is **no longer
  uncovered**: `tests_unit/test_reload_list.py` reads `manager.py` with `ast`
  and fails if a module in `abletonosc/` is named in neither the reload
  sequence nor `RELOAD_EXEMPT`, if the sequence names a module that does not
  exist, or if any reloaded module is reloaded before something it
  `from`-imports — the last derived from the sources themselves, so it covers
  the `track_callback`, `track_identity`, `path_safety` and `groove` ordering
  rules without restating them. `constants` is deliberately in
  `RELOAD_EXEMPT`: the running `OSCServer` has already copied both ports and
  bound its socket, so a port edit requires a Remote Script restart rather
  than a reload that falsely reports the old ports as changed. Nothing outside
  Live can *call* `reload_imports`, so the test proves the shape of the list,
  not that a reload works; the in-code comments remain the record of why each
  position is what it is. The list is one upstream also edits, and dropping its
  `abletonosc.track_callback` line is invisible until someone edits the
  wrapper and `/live/api/reload` appears not to take.

  The list also names its modules as **strings**, passed to a local
  `_reload()` helper, rather than as `importlib.reload(abletonosc.x)`
  attribute expressions. That is deliberate and load-bearing: it lets the
  failure name the module it stopped at even when the failure is the
  attribute lookup itself, which is how `abletonosc.introspection` used to
  abort the whole sequence on a fresh session while the log still reported
  success. A merge that restores the attribute form loses both the naming and
  the test's parser. The same list carries a second fork-owned line,
  `abletonosc.track_identity`, which must stay *before* `abletonosc.song`,
  `abletonosc.track` **and** `abletonosc.view` — all three `from`-import its
  resolvers (the selection resolvers in view.py, the object-valued read
  resolvers in song.py and track.py since A-4). A `from` import binds function
  objects at import time, so any of the three reloaded first keeps calling the
  *previous* edit's resolvers while `/live/api/reload` reports success — same
  silent failure mode, and the same missing test coverage. Since D-2 there is a
  third such line, `abletonosc.groove`, which must stay before
  `abletonosc.clip` and `abletonosc.song`: both `from`-import its pool
  resolvers, and the failure mode is identical.

- **Anything touching `song.py`'s generic methods list, `properties_rw` or
  `properties_r`.** Three entries *inside* upstream's lists are ours —
  `begin_undo_step`, `end_undo_step` and `swing_amount` — and each is a single
  quoted string inside a list upstream also edits, so a merge that takes
  upstream's version of the list drops them without a conflict. Losing the two
  undo entries doesn't break anything loudly: the sends still go out over UDP
  and nothing answers them either way, and undo quietly reverts whole
  conversations again. Seshat's `vendored_addresses_test` greps for all three
  names for exactly this reason.

  Since C-1 the same lists carry more fork-owned content, deliberately kept
  *outside* upstream's literals so a resolver can see it whole: two appended
  blocks (`properties_rw = properties_rw + [...]` with six members,
  `properties_r = properties_r + [...]` with five) between the list literals
  and the registration loops, and — after those loops — a `properties_r_no_listen`
  get-only loop, the hand-written `scale_intervals` / `visible_tracks` /
  `num_visible_tracks` handlers, a second fork-owned methods loop
  (`play_selection`, `scrub_by`, `sync_parameter_changes`) and the five
  hand-written method queries. A merge that takes upstream's `song.py` around
  the lists wholesale drops **fifty-eight addresses at once**, and — as with
  the three strings above — nothing fails loudly: the addresses simply stop
  existing and queries time out. `tests_unit/test_song_remainder.py` is the
  tripwire; run it on every merge. The addresses are loop-generated, so
  Seshat's literal-address audit cannot see most of them — grep `song.py` for
  the member names instead.

  D-2 adds one more fork-owned block after those: the `groove_pool` getter and
  its listen pair, beside `appointed_device`. It is hand-written for the reason
  FORK_GAPS.md's cautions list already gives — `groove_pool` must never enter
  the generic property loops — so a merge that "tidied" it into one of the
  lists would not drop the address but would change its reply from a flattened
  dump to an encode failure. `tests_unit/test_groove.py` is the tripwire.

- **Anything touching `track.py`'s generic `methods` list.** One entry there is
  ours — `insert_device`, added by A-3 so `Track.insert_device` is reachable on
  regular tracks as well as on returns and the master — and it is the same
  hazard shape as the `song.py` list above: a single quoted string inside a
  list upstream also edits, dropped by a merge without a conflict. Losing it is
  silent in the usual way (the address simply stops existing and queries time
  out), and it is the only fork-owned line in that list, so it is easy to
  overlook while resolving a conflict about `stop_all_clips`.
  `tests_unit/test_return_track.py` dispatches `/live/track/insert_device` and
  is the tripwire.

- **Anything touching `AbletonOSCHandler.__init__`, a subclass's class-level
  `class_identifier`, or `init_state()`.** Upstream's constructor calls
  `init_api()` before the base invariants exist and assigns
  `class_identifier = None` after it; this fork inverts that (see the fixes
  section above). A merge that takes upstream's `__init__` back, or that
  restores a subclass `__init__` that assigns `self.class_identifier`, is
  **invisible**: nothing registered today reads those attributes at
  registration time, so every address still answers and every push still
  carries the right identifier. It stays invisible until the next handler
  that actually relies on the guarantee — which then fails as a bare
  `AttributeError`, or pushes to `/live/None/get/<prop>` and is never noticed
  at all. `tests_unit/test_handler_lifecycle.py` fails on the base-class half
  of this — `test_invariants_are_set_before_init_api` and
  `test_identifier_is_not_clobbered_after_construction` drive the real
  `AbletonOSCHandler.__init__` through a local `Probe` subclass, so a revert
  of the base constructor fails loudly. The subclass half is caught
  statically by `tests_unit/test_handler_subclass_contract.py`: the
  behavioural layer constructs nine of the twelve production handlers today
  (device, scene, clip_slot, track, return_track, clip, song, view,
  application) but not `browser.py`, `midimap.py` or
  `song_structure.py`, which have no conftest loader — so that file parses
  `abletonosc/*.py` with `ast` instead, covering all twelve declarations
  regardless, and fails on a restored subclass
  `__init__`, on a dropped or typo'd class attribute, and on any
  `self.class_identifier` assignment anywhere in a subclass — including one
  pasted into `init_state()`, which shadows identity just as silently.
  Between the two, `python3 -m pytest tests_unit/` on every merge covers both
  halves. The
  `reload_imports` ordering above (osc_server and handler first) is part of
  the same fix and is likewise silent when lost.

- **Anything touching `tests/__init__.py`, or adding module-scope code to
  anything in `tests/`.** Upstream's `tests/__init__.py` constructs an
  `AbletonOSCClient` and sends `/live/api/reload` at import time, so a merge
  that takes upstream's version turns `pytest --collect-only` back into a
  command that binds the reply port and reloads the bridge under a live
  session. This one is **not** silent, by construction:
  `tests_unit/test_live_suite_inert.py` parses every file in `tests/` with
  `ast` and fails if any of them constructs a client or calls
  `send_message` / `send_bundle` / `query` / `await_message` at module scope,
  and also fails if `tests/conftest.py` stops consulting
  `ABLETONOSC_LIVE_TESTS`. It is part of the Live-free gate, so it fires on
  the merge itself — run `python3 -m pytest tests_unit/` on every merge. The
  same merge would also revert the set-discovery and restore-in-`finally`
  rewrites of `tests/test_*.py`, which *are* silent: those tests would simply
  go back to assuming a blank default set and stranding state on failure. See
  the deliberate-changes section above.

- **Anything touching `_stop_listen`, `_start_listen`, `listener_objects` or
  `listener_lom_properties`.** Two fork changes live in these few lines. The
  wrong-object unbind fix above is small and easy to lose in a merge, and its
  symptom is invisible — every address still answers, and the mirror just
  quietly reports one track's name under another's index. The `lom_property`
  alias and its `listener_lom_properties` dict are equally small: a merge that
  takes upstream's `_start_listen` signature breaks
  `/live/view/start_listen/selected_track_identity` loudly (it goes looking for
  `add_selected_track_identity_listener`, which `Song.View` does not have), but
  a merge that keeps the parameter and drops only the *stored* mapping fails
  silently on the reload path instead, leaving identity listeners bound after
  `/live/api/reload`. `tests_unit/test_listener_alias.py` is the tripwire for
  both halves — run `python3 -m pytest tests_unit/` on every merge.

## Contributing back

The base-class listener fix and the mixer-listener bookkeeping are general bugs,
not Seshat-specific, and would be worth filing upstream if it revives. Doing so
is a courtesy, never a dependency.
