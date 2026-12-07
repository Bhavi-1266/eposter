# ePoster feature TODOs

Status: Part 1 implemented; validation not run on this device at the user's
request (low memory). Part 2 is pending.

## 1. Match the screensaver layout to normal video playback

- [x] Use the normal Time-mode video layout for the screensaver's address,
  screen number, Paper ID, and time display.
- [x] Match each field's position, alignment, font, size, color, spacing, and
  footer styling. Keep the layout consistent when switching between the
  screensaver and a video.
- [x] Keep the address in the upper-right corner, Paper ID on the left of the
  footer, time in the center, and screen number on the right.
- [x] Reserve the same footer area and support the existing display resolutions
  and rotations without clipping or overlapping the screensaver content.
- [x] Reuse shared layout logic so future styling changes apply to both views.

Terminology: "API" in the request is interpreted as the existing on-screen
IP/local portal address (`access_url`). The normal playback layout is the
visual reference.

Values while the screensaver is visible:

- Always show the configured screen number and current address.
- If an active scheduled slot is waiting for media, show that slot's Paper ID
  and remaining scheduled time, using the normal countdown formatting and colors.
- If no slot is active, keep the Paper ID and time positions visible with `--`
  placeholders; do not retain the previous paper's details or countdown.

Acceptance checks:

- [ ] Compare screenshots of normal video playback and the screensaver at the
  same resolution and rotation; all four fields use the same layout.
- [ ] Check both an idle gap between slots and an active slot waiting for media.
- [ ] Check transitions in both directions and rotations of 0, 90, 180, and
  270 degrees.

## 2. Add remote video seeking by 5 seconds with loop wraparound

- [ ] Add remote actions to seek the currently visible video forward or backward
  by exactly 5 seconds per accepted button press.
- [ ] Proposed mapping: Right = forward 5 seconds; Left = backward 5 seconds.
  Preserve the existing OK pause/resume, Mode mute, AIM, and Back/Home actions.
- [ ] Wrap within the same video when seeking across its start or end. Do not
  change to a different paper or playlist item.
- [ ] Calculate the target from the current playback position and video duration:
  `target = ((position + offset) % duration + duration) % duration`, where
  `offset` is `+5` or `-5` seconds and `duration > 0`.
- [ ] Preserve playing/paused state and mute state after seeking. A paused video
  should show the frame at the new position and remain paused.
- [ ] Keep the scheduled countdown and slot end time independent of video
  seeking. The next scheduled item must still start on time.
- [ ] Ignore seeking when no playable video is visible, including screensaver,
  still-image, directory, and menu-list views. Safely ignore requests while
  duration is unavailable or zero, or while media is changing.
- [ ] Ensure repeated valid presses each apply one step, while duplicate remote
  event deliveries do not apply the same step twice.

Wraparound examples for a 60-second video:

| Current position | Remote action | Target position |
| --- | --- | --- |
| 20 seconds | Forward 5 seconds | 25 seconds |
| 20 seconds | Backward 5 seconds | 15 seconds |
| 58 seconds | Forward 5 seconds | 3 seconds |
| 2 seconds | Backward 5 seconds | 57 seconds |
| 55 seconds | Forward 5 seconds | 0 seconds |

Acceptance checks:

- [ ] Verify ordinary forward/backward seeks and wraparound at both boundaries.
- [ ] Verify clips shorter than 5 seconds wrap correctly.
- [ ] Verify seeking while playing and paused, with audio muted and unmuted.
- [ ] Verify repeated presses, duplicate events, and presses during transitions.
- [ ] Verify the countdown continues and the scheduled slot ends on time after
  seeking or pausing.
- [ ] Validate with the physical presenter remote and mpv playback on the target
  Radxa device.
