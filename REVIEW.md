# Code Review: deckview

Senior-engineer review of the full repository (`app/`, `tools/`, `tests/`, vendored
`PyStageLinQ/` fork). Organized by category with file:line references.

**Verification pass (2025):** every claim below was checked against the code
(grep + direct reads). Items are marked **[verified]** where the claim was
confirmed as written, **[verified, see note]** where confirmed with a nuance,
and **[disputed]** where the assessment below disagrees. Line numbers refer to
the state at review time.

---

## 1. Code Smells

### 1.1 Hardcoded magic values and fragile string matching — [verified]
- `app/client.py:246` — `name.endswith("/CurrentBPM") and not name.endswith("/Track/CurrentBPM")` is fragile path matching that breaks silently if Denon adds another `*/CurrentBPM` path.
- `app/client.py:17-30` — `STATEMAP_PATHS` mixes deck-level and track-level paths; the `endswith()` dispatch chain in `_statemap_data` (`app/client.py:196-260`) is 15 levels deep. A dict-based dispatch on the path suffix would be cleaner.

### 1.2 Massive duplicated dictionaries in the vendored library — [verified]
- `PyStageLinQ/PyStageLinQ/EngineServices.py:17-165` — `prime_go` and `common_functions` are near-identical ~100-entry dicts. `common_functions` is a superset of `prime_go` plus Deck3/Deck4. Huge maintenance burden.
- **Bug:** `PyStageLinQ/PyStageLinQ/EngineServices.py:124` — `"EngineDeck3CurrentBPM" "EngineDeckCount": "/Engine/DeckCount"` is missing a comma; Python implicitly concatenates the two strings into one key `"EngineDeck3CurrentBPMEngineDeckCount"`.
  - **Note:** the buggy line is the last entry of `prime_go` (dict spans lines 19–131), which the app never uses (see 6.6). Real but latent — see Priority Summary.

### 1.3 God object in the simulator — [verified]
- `tools/stagelinq_sim.py:100-580` — `SimDevice` (class at line 116 in a 724-line file) handles discovery, main service, StateMap, BeatInfo, FileTransfer, scenario engine, and playback in one large class.

### 1.4 HTTP handler defined inline inside `start()` — [verified]
- `app/server.py:96-220` — the entire `Handler(BaseHTTPRequestHandler)` class is defined inside `DashboardServer.start()`, making it impossible to unit-test in isolation and bloating the method to ~130 lines.

### 1.5 Hardcoded timing hack — [verified]
- `app/client.py:157` — `await asyncio.sleep(1.0)` with comment "let the FileTransfer subscribe connect". A proper event/future synchronization would be more robust.

---

## 2. Missing Tests

### 2.1 No unit tests for `server.py` — [verified]
- `tests/test_api.py` and `tests/test_timer.py` test via subprocess only. `DashboardServer.broadcast()`, `_with_timer()`, and the request handler have no direct unit tests — impossible while `Handler` is nested inside `start()`.

### 2.2 No direct unit tests for `CountdownTimer` — [verified, see note]
- `tests/test_timer.py` tests only via HTTP (module-scoped fixture spawns `python -m app`). Edge cases not covered: `start()` with `set_s=0`, `pause()` when not running, float input to `set()` (truncated by `int()`), concurrent `to_dict()` during `start()`.
- **Note:** partly by design — AGENTS.md mandates "tests assert external behavior only … never implementation details". `test_client.py` already unit-tests internals, so the standard is applied loosely; treat this item as optional.

### 2.3 No tests for `_device_found` / `_device_lost` — [verified]
- `tests/test_client.py` tests `_statemap_data` but never the device online/offline callbacks (grep confirms no test references them). The condition `if self.device.get("ip") == ip or self.device.get("online")` in `_device_lost` (`app/client.py:184`) is untested.

### 2.4 No tests for `_beatinfo_data` — [verified]
- The `if deck_beat is None: continue` path and `deck.loaded = deck.loaded or deck.beat is not None` logic (`app/client.py:270-278`) are untested.

### 2.5 No tests for `WaveformLibrary.load()` — [verified]
- `tests/test_waveform.py` covers `_index()`, `lookup()`, decode, downsample, and path matching — but not the async `load()` method that does FileTransfer network I/O.

### 2.6 No tests for `main.py` entrypoint — [verified]
- Argparse and the `_run_forever` loop have zero coverage.

### 2.7 Rating boundary values untested — [verified, good catch]
- `test_statemap_rating` tests 100→5, 60→3, 0→0 but not 1, 19, 20, 21, 99, or negatives. The rating logic (`app/client.py:240-249`) has a `raw <= 5` passthrough branch plus `min(5, raw // 20)`, so boundaries 19→0, 20→1, 99→4 and negative pass-through are all unpinned.

---

## 3. Bad Assumptions

### 3.1 BPM path assumption — [verified]
- `app/client.py:246` — assumes only two `CurrentBPM` paths exist (deck-level and track-level). Breaks silently if new paths appear.

### 3.2 Fire-and-forget task — [verified]
- `app/client.py:107` — `asyncio.create_task(self._load_waveforms(ft))` is not tracked. If the client stops before it completes, the task may leak or raise an unhandled exception.

### 3.3 SSE race on shutdown — [disputed severity]
- `app/server.py:195` — the SSE loop checks `while server._running`, and `stop()` sets `_running = False` then calls `_httpd.shutdown()`.
- **Assessment:** lower severity than implied. The handler's `finally` discards its queue, the loop exits within one heartbeat interval (1 s), `ThreadingHTTPServer` uses daemon threads, and dead clients surface as `BrokenPipeError` on the next write. Hardening is reasonable, but this is not a real leak/race risk on a show LAN.

### 3.4 `LOCAL_BUILD_DATE` at import time — [verified, trivial]
- `app/model.py:25` — computed when the module is first imported, not at build time. It is only the dev fallback when `DECKVIEW_BUILD_DATE` is absent (comment says so); cosmetic.

### 3.5 Waveform blob format assumption — [verified]
- `app/waveform.py:47` — `zlib.decompress(blob[4:])` assumes qCompress format is always `uint32be + zlib`. Only `None` and short blobs are guarded; a corrupted blob raises an unhandled exception that propagates out of `lookup()` into the StateMap callback.

### 3.6 No request body size limit — [verified]
- `app/server.py:161` — `self.rfile.read(length)` reads `Content-Length` bytes with no upper bound. A malicious client could exhaust memory. Low risk on the show LAN, still worth a cap.

### 3.7 No SSE connection timeout — [disputed severity]
- `app/server.py:186-210` — SSE connections run indefinitely. Mitigated in practice: the 1 Hz heartbeat write detects dead peers via `BrokenPipeError`, so stale handler threads do get cleaned up. A hard timeout is still nice-to-have.

---

## 4. Code Duplication

### 4.1 `index.html` and `dj.html` share ~200 lines of identical code — [verified]
- `app/static/index.html` (737 lines) and `app/static/dj.html` (506 lines) duplicate verbatim: all `:root` CSS variables, header/pill/banner/footer styles, `render()` chrome (device status, version footer, stream status), `connect()` SSE logic, and `fmtTimer()` (diff between the two files is ~800 lines, i.e. most of the shared chrome). Any change must be made in both files.

### 4.2 Three near-identical test fixtures — [verified]
- `tests/test_api.py:42-300` — `sim_and_server`, `muted_sim_and_server`, and `mute_cycle_sim_and_server` follow the same start-sim → start-server → wait-online → yield → cleanup pattern. Could be a parameterized fixture factory.

### 4.3 Duplicated rig setup in tools — [verified]
- `tools/harness.py` (250 lines) and `tools/capture_screenshots.py` (123 lines) both start the simulator + dashboard with similar subprocess management, port allocation, and wait-for-online loops. A shared `tools/rig.py` would eliminate ~60 lines.

### 4.4 Simulator builds full state list every call — [verified]
- `tools/stagelinq_sim.py:265-296` — `current_states()` constructs ~46 tuples per call but only subscribed paths are actually sent (filtered later in the send path).

---

## 5. Optimization Opportunities

### 5.1 60fps animation loop redraws static waveforms — [verified]
- `app/static/index.html` `tick()` — `requestAnimationFrame(tick)` runs unconditionally (lines 613, 733) and redraws waveforms for all decks at 60fps even when paused/empty. Could skip redraw when nothing is playing and no timer is running.

### 5.2 Full waveform sent in every SSE frame — [verified]
- `app/server.py:73` / `app/model.py:110` — every beat-driven frame includes the full 1025×3 waveform (~12KB per deck per frame at ~2Hz) even though it never changes between track loads. Should only be sent when the waveform changes. Worth doing, not urgent.

### 5.3 Simulator busy-waits at 200Hz — [verified]
- `tools/stagelinq_sim.py:400` — `await asyncio.sleep(0.005)` in the beatinfo stream wakes 200×/s just to check timing. Event-driven timing would be more efficient.

### 5.4 Discovery loop polls at 10Hz — [verified]
- `PyStageLinQ/PyStageLinQ/PyStageLinQ.py:349` — `select.select([sock], [], [], 0)` + `await asyncio.sleep(0.1)` polls at 10Hz. `loop.add_reader()` would be more responsive and efficient.

### 5.5 `downsample()` never called in production — [verified]
- `app/waveform.py:52` — `downsample()` and `UI_COLUMNS` are only used in `test_waveform.py` (grep confirms). The client sends full-resolution data and the JS renders a sliding window. Either use it server-side or remove it. (Side note: the `DeckState.waveform` comment in `model.py:48` says "downsampled", which is no longer accurate.)

---

## 6. Unused Code / Dead Code / Leftovers

### 6.1 Unused imports — [verified by grep]
| File | Import | Status |
|---|---|---|
| `app/client.py:17` | `from PyStageLinQ import EngineServices` | Never referenced in `app/` |
| `app/model.py:12` | `from dataclasses import dataclass, field` | `field` never used |
| `app/waveform.py:24` | `import struct` | No `struct.` call in the file |

### 6.2 Dead constants and variables — [verified by grep]
| Location | Item | Notes |
|---|---|---|
| `app/model.py:26` | `BEAT_STALE_AFTER = 3.0` | Never referenced anywhere in the repo — **removed** |
| `PyStageLinQ/PyStageLinQ/Network.py:73` | `self.debug = []` | Never read or appended to after init — **removed** |
| `PyStageLinQ/PyStageLinQ/Network.py:243` | `self.last_frame = response` | Correction: it IS read — by `PyStageLinQ/tests/unit/test_unit_Network.py:320,346`. **Kept** |

### 6.3 Unused functions / methods — [verified by grep]
| Location | Item | Notes |
|---|---|---|
| `tools/stagelinq_sim.py:50` | `def net_string()` | Never called; sim uses `StageLinQMessage().write_network_string()` instead |
| `PyStageLinQ/PyStageLinQ/PyStageLinQ.py:105` | `determine_interface_of_remote_ip()` | Only in library unit tests, not used by app |
| `PyStageLinQ/PyStageLinQ/PyStageLinQ.py:196` | `start_standalone()` | Only in library tests and `tests/Main.py` |
| `app/waveform.py:52` | `downsample()` + `UI_COLUMNS` | Only used in `test_waveform.py`, never in production |

### 6.4 Simulator emits StateMap paths the client never subscribes to — [disputed framing]
`tools/stagelinq_sim.py:265-296` sends these but `app/client.py:17-30` doesn't subscribe:
- `/Engine/Deck{n}/PlayState` (duplicate of `/Play`)
- `/Engine/Deck{n}/Speed` (client only uses `SpeedState`)
- `/Engine/Deck{n}/Track/CurrentKeyIndex`, `KeyLock`, `CuePosition`, `SampleRate`
- `/Engine/Deck{n}/Track/LoopEnableState`, `CurrentLoopSizeInBeats`, `CurrentLoopInPosition`, `CurrentLoopOutPosition`
- `/Engine/Deck{n}/Track/CurrentBPM` (explicitly ignored by client)
- `/Engine/DeckCount`
- **Assessment:** not dead code worth removing. The simulator's job is to mirror the real PRIME 2's StateMap surface — that fidelity is what makes `just harness` a meaningful regression gate (AGENTS.md names the harness the primary contract). Keep.

### 6.5 Unused simulator state — [disputed framing, same reason as 6.4]
- `tools/stagelinq_sim.py:101-105` — `loop_enabled`, `loop_size`, `loop_in`, `loop_out`, `cue`, `key` are tracked and sent but never consumed by the dashboard. Simulator fidelity, not a defect.

### 6.6 `prime_go` dictionary unused by the app — [verified]
- `PyStageLinQ/PyStageLinQ/EngineServices.py:19-131` — only referenced in `PyStageLinQ/tests/Main.py` (manual test script). The app uses `common_functions`. This is what makes the §1.2 comma bug latent rather than live.

---

## 7. Other Remarks

- **`app/main.py:38`** — `--bind-interface` passed to `SO_BINDTODEVICE` without validation (low risk, CLI-only). [verified]
- **`PyStageLinQ/PyStageLinQ/PyStageLinQ.py:601-603`** — `__del__` calls `_stop()` which sends a network frame during GC; fragile at interpreter shutdown. [verified]
- **`dhcp-enx.sh:6`** — hardcoded `IFACE="enxc84d4421a12e"`; won't work on other machines. Should be parameterized. [verified]
- **`justfile:12-14`** — `VERSION` hash pipeline (find + sha256sum chain) is fragile; hard to debug if a tool is missing. [verified]
- **`app/static/index.html`** — `void led.offsetWidth` reflow hack to restart CSS transitions; works but is browser-specific. [verified]
- **`tests/test_api.py`** — module-scoped fixtures with subprocess cleanup can leak orphan processes if a test is killed mid-fixture. [verified]

---

## Priority Summary (revised after verification)

| Priority | Item | Change vs original |
|---|---|---|
| **P1** | Extract `Handler` from `server.py:start()` to module level for testability | kept |
| **P1** | Deduplicate shared CSS/JS between `index.html` and `dj.html` | kept |
| **P2** | Fix the `EngineServices.py:124` missing-comma bug (silently wrong dict key in `prime_go`) — real but latent: app uses `common_functions`, so nothing live breaks. Fix in the vendored lib with a unit test via `just test-lib` per `PyStageLinQ/AGENTS.md` | **downgraded from P0** |
| **P2** | Don't send full waveform in every SSE frame — only on change | kept |
| **P2** | Add rating-boundary tests (1, 19, 20, 21, 99, negatives) | promoted from "P2 generic unit tests" — cheapest real gap |
| **P2** | Remove dead code: `BEAT_STALE_AFTER`, unused imports, `net_string()`, `self.debug`, `self.last_frame` | kept |
| **P3** | Optional: direct unit tests for `CountdownTimer`, `_device_found`/`_device_lost`, `_beatinfo_data` — note tension with the repo's external-behavior-only test standard | softened |
| **P3** | Cap POST body size in `server.py`; SSE hard timeout — low risk on the show LAN, heartbeat already reaps dead connections | softened |
| **P3** | Consolidate `prime_go`/`common_functions` dicts; parameterize `dhcp-enx.sh` interface name | kept |
| — | Simulator's extra StateMap paths/state (6.4/6.5): keep as harness fidelity, do not remove | **explicitly not actioned** |
| — | Optional direct unit tests for `CountdownTimer`/device callbacks/`_beatinfo_data` (2.2–2.4) | **skipped** — conflicts with the repo's external-behavior-only test standard (AGENTS.md) |

---

## Implementation Status

All actionable items from the revised Priority Summary are implemented, one
commit each (all with `just test` + `just harness` green):

| Commit | Item |
|---|---|
| `a206e53` | Rating boundary tests (2.7) |
| `46b2069` | Dead code removal (6.1/6.2/6.3 partial; `last_frame` kept per correction above) |
| `2b6dc28` | Comma bug in `prime_go` + lib regression test (§1.2) |
| `c380431` | `common_functions` derived from `prime_go` (§1.2/§6.6) |
| `93c9c02` | `Handler` extracted to module level (§1.4) |
| `c737370` | POST body cap 64 KiB → 413 (§3.6) |
| `65f95e9` | SSE connections recycled after 1 h (§3.7) |
| `b6fefd8` | Waveform omitted from unchanged SSE frames; SPEC D3 amended (§5.2) |
| `66cc3dd` | Shared CSS/JS extracted to `common.css`/`common.js` (§4.1) |
| `8290b9d` | `dhcp-enx.sh` interface via `DECKVIEW_IFACE` (§7) |

Second round (remaining sensible items), one commit each:

| Commit | Item |
|---|---|
| — | 3.5 corrupt waveform blob now decodes to empty with a warning + test |
| — | 3.2 waveform-load task is tracked and cancelled on `stop()` |
| — | §7 `--bind-interface` validated against `socket.if_nameindex()` + `tests/test_main.py` |
| — | 1.1/3.1 `_statemap_data` uses a dict dispatch keyed on the path after `/Engine/Deck{n}/` |
| — | 4.3 shared `tools/rig.py` used by `harness.py` and `capture_screenshots.py` |
| — | 4.2 `_sim_and_server(sim_args)` fixture factory in `test_api.py` |
| — | 5.5 test-only `downsample()`/`UI_COLUMNS` removed (with their tests) |
| — | 1.5 fixed `sleep(1.0)` replaced by a `ready` event on `FileTransferSubscription` (lib + lib test + 10 s timeout) |

Not actioned (by design): 6.4/6.5 simulator fidelity; the optional internal
unit tests (2.2–2.4, 2.5, 2.6) that conflict with the repo's
external-behavior-only test standard; 3.3 SSE shutdown race (self-cleaning
daemon handlers); 3.4 `LOCAL_BUILD_DATE` (cosmetic dev fallback); and the
bigger swings 1.3 `SimDevice` god object, 5.1 idle-redraw skip, 5.3/5.4
sim/lib polling loops, 4.4 sim state-list rebuild.
