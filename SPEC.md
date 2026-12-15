# Spec: PRIME 2 Live Deck Overview (production implementation)

Status: ready for implementation. The existing web dashboard in this project is a
**prototype** — it validated the approach but carries runtime workarounds and
inherits from the early CLI investigation code. This spec describes the correct
production implementation.

## Problem Statement

Show technicians (audio/lighting) need a live, at-a-glance overview of what is
loaded on the two decks of a Denon DJ PRIME 2, what is playing, at what tempo,
and how much of the track is left — viewable from a browser on the show LAN
(laptop or iPad). They also need to see immediately when the link to the player
is lost. Today this requires watching the DJ's screen or the hardware itself.

## Solution

A small web application that discovers the PRIME 2 via StagelinQ (UDP broadcast
51337, no configured IP — autodetect), subscribes to its StateMap and BeatInfo
services, and serves a responsive dashboard over HTTP to any browser on the
LAN. Updates are pushed beat-driven via Server-Sent Events. The data path runs
on a **properly fixed PyStageLinQ library** (fixes implemented and tested in the
library itself), not on runtime monkeypatches.

## User Stories

1. As a lighting technician, I want to see the current BPM of each deck at all times, so that I can sync light effects to the actual (pitch-adjusted) tempo.
2. As a show technician, I want to see the title and artist of the track loaded on each deck, so that I know what is on air and what is coming up.
3. As a show technician, I want to see elapsed, remaining, and total time per deck with a progress bar, so that I can time cues and know when a track will end.
4. As a show technician, I want a clear PLAYING / PAUSED / EMPTY indication per deck (color + icon, no flashing), so that I know the playback state from across the room.
5. As a show technician, I want a prominent connection indicator showing the device is online (name + IP), so that I know the data is live.
6. As a show technician, I want a clear offline banner when the PRIME 2 disappears, and automatic recovery when it returns, so that I know the dashboard went stale vs. the player being gone.
7. As a show technician, I want to open the dashboard from a laptop or iPad browser on the show LAN without installing anything, so that I can pull it up at the FOH position.
8. As a show technician, I want the layout to fill the screen and remain readable on both large monitors and tablets, so that the dashboard is usable on whatever device is at hand.
9. As a show technician, I want a small per-deck LED-style indicator that pulses on each beat, so that I can see the stream is alive without distracting animation.
10. As a show technician, I want the effective BPM (tempo after pitch fader) rather than the raw track BPM, so that tempo-synced effects follow what is actually playing.
11. As a show technician, I want to see a SYNC indication when a deck is synced, so that I can explain sudden tempo changes.
12. As an operator, I want the dashboard to survive the player rebooting or the network hiccuping (disconnect + rediscovery), so that the show view does not require manual restart.
13. As an operator, I want deck cards to handle very long track titles gracefully (wrap + clamp), so that the layout never breaks.
14. As a developer, I want the simulator to emit realistic scenarios (rotating playlists, pause-on-track-switch, sync/pitch events, disappear/reappear), so that the dashboard can be validated without hardware.
15. As a developer, I want an automated harness that sends known data through the simulator and asserts the server's JSON output, so that regressions are caught without manual inspection.
16. As a show technician, I want to see the channel fader position of each deck (CH1 on deck 1, CH2 on deck 2) from the PRIME 2, so that I can verify the mix state without looking at the hardware; the faders are subscribed from the `/Mixer/CH{1,2}faderPosition` StateMap paths and exposed as a `mixer` block (`ch1`, `ch2`, `crossfader`, each 0.0–1.0 or null) in `/api/state` and `/events`. The UI renders each channel fader as a slim vertical rail beside the waveform on its deck card (same height as the waveform, title and progress bar span the full card width) — a dark groove with a hardware-style fader cap (accent indicator line) showing the position, hidden until reported, no numeric readout; the crossfader is carried in the JSON but not rendered (not used in the current setup).

## Implementation Decisions

- **D1 (amended): fix PyStageLinQ for real.** The production implementation must not inherit from the prototype's CLI monitor code, and must not rely on runtime monkeypatches. Instead, the following library defects are fixed in PyStageLinQ itself, each with real tests in the library's own unit-test suite:
  1. `StageLinQService._set_device_token` raises `TypeError` on `StageLinQToken` objects during service announcements, silently killing the receive task (accept token objects, bytes, and ints).
  2. `PyStageLinQ.start()` never schedules `_start_stagelinq()` in asyncio mode (coroutine never awaited).
  3. No disconnect/reconnect handling: vanished devices stay registered and are never re-discovered.
  4. Task/socket leaks on stop: per-interface discovery tasks are never cancelled and the `0.0.0.0:51337` bind survives, blocking restarted instances.
  5. Reference-frame echo amplification between peers (rate-limit or dedupe reference replies).
  6. `beatinfoSubscription.start()` does not `await writer.drain()` (RuntimeWarning).
  7. BeatInfo exists only on an unmerged branch pinned to an old psutil — decide and implement the merge/vendor strategy so the dashboard does not depend on an unmerged branch.
- **D2.** Transport: Python stdlib HTTP server + Server-Sent Events. No new runtime dependencies.
- **D3.** Push model: broadcast a deck snapshot on every BeatInfo frame and every StateMap change, plus a 1 Hz heartbeat (so pauses and disconnects are visible even when no beats arrive). Slow clients drop frames; the next beat follows within ~0.5 s. The waveform (1024×3 values per deck) is large and only changes on track load/unload/reload, so `/events` frames omit a deck's `waveform` key while it is unchanged and clients retain the last received waveform; `/api/state` and the initial `/events` frame always include it in full.
- **D4.** Card content is technician-facing only: title, artist, effective BPM, play state, elapsed / remaining / total, progress bar, beat LED, device status. DJ-facing data (Camelot key, loop region, raw pitch %) is not rendered.
- **D5.** Layout: full-viewport responsive grid (`100dvh` with `100vh` fallback, `overflow: hidden`, per-card clipping, compact media query for short screens); state-colored card accent (green playing / amber paused); title as the card headline; BPM in accent color.
- **D6.** The dashboard app is standalone and shares no code with the prototype CLI monitor; it consumes the fixed library only.
- **D7.** The StagelinQ simulator remains the validation rig and is extended by the test harness (known-data scenarios). A simulator bug is fixed along the way: the StateMap subscription handshake must end on a read timeout, not only on disconnect, so initial values are sent to live clients.
- Discovery is broadcast autodetect (UDP 51337); the only IP option is the local bind interface. Known limitation to document: one listener per host on port 51337 on Linux.

## UI Design Guidelines

Ratified design rules for the dashboard (audience: show technicians, audio/lighting; viewed in a dark venue on a LAN browser — laptop or iPad):

1. **Theme**: dark theme, near-black background, high-contrast light text. No glare in dark FOH environments.
2. **Hierarchy per deck card**: title/artist as the headline (largest text), BPM second (tempo is the lights input), badges + time row + progress bar anchored at the card bottom.
3. **State signaling**: color AND icon AND text, never color alone — green ▶ PLAYING, amber ❚❚ PAUSED, gray EMPTY, red = device offline. Colorblind-safe and readable at a glance.
4. **Motion**: calm UI. No flashing or pulsing card backgrounds; the only beat liveness cue is a small LED dot that pulses on each beat; all transitions ≤ 300 ms.
5. **Typography**: system font stack only (no webfonts — the show LAN may be offline); fluid `clamp()`/`vh`-scaled sizes with readable minimums; tabular numerals for BPM and all times.
6. **Layout**: responsive grid — two deck cards side-by-side on wide screens, stacked full-width on narrow; cards fill the viewport height (`100dvh` with `100vh` fallback, compact mode under 620 px height); content clips inside the card, never overflows the page. Long titles wrap and clamp (max ~3 lines, ellipsis).
7. **Connection UI**: header always shows device name + IP + CONNECTED/OFFLINE (prominent, glowing when online); red banner across the top when the device is offline; small footer with last-update time (24-hour clock) and live/reconnecting stream status.
8. **Time row**: `elapsed − remaining left / total` in `m:ss` — remaining time is the cue-planning number.

## Testing Decisions

- **Seam 1 — protocol/JSON harness (primary):** a test harness that extends the simulator: it drives known data through the fake device (known titles, BPMs, play states, track switches, disappear/reappear) and asserts that the server's externally visible output is correct — the `/api/state` JSON snapshot (field values, elapsed/remaining/total math, effective BPM, play state, device online flag) and the `/events` SSE stream (beat-driven frames arrive, heartbeat cadence, offline transitions). Tests assert external behavior only, never implementation details.
- **Seam 2 — UI screenshots:** for visual/UI features (layout, full-viewport behavior on laptop + iPad sizes, card states, badges, LED), screenshot-based verification is acceptable for now.
- **Library fixes:** each PyStageLinQ fix gets a real unit test in the library's existing unit-test suite (prior art: the repo's `tests/unit` tests), covering the deterministic repro of each bug.
- Prior art in this repo: the simulator-driven soak approach and the CSV event log from the prototype evaluation.

## Out of Scope

- MIDI Timecode / MTC bridge (explicitly removed from scope earlier).
- Live-hardware validation against a physical PRIME 2 (the `[live]` data-quality items remain open and are listed under Further Notes).
- Authentication/authorization on the HTTP port (show-LAN trust model only; must not be exposed beyond it).
- Historical data, BPM-over-time graphs, persistence.
- Support for Prime 4-class 4-deck units (BeatInfo decode covers decks 1–2).

## Further Notes

- Library fork arrangement: the PyStageLinQ fixes (D1, tickets 01–03) are developed in a **local fork kept as a sibling of the prototype** (top-level `PyStageLinQ/` directory, cloned from upstream with the `BeatInfo_implementation_pr` branch fetched). Nothing is upstreamed for now; `prototype/PyStageLinQ/` remains the untouched reference clone.
- Open `[live]` questions to resolve during the on-site test: BeatInfo frame cadence on real hardware, whether BeatInfo streams while paused, BPM quantization (live float vs rounded), and the unit/rate of the `timeline` field.
- The prototype's known workarounds and the simulator handshake fix are documented in the prototype directory's evaluation notes and should be treated as the bug list for D1, not as code to carry over.
