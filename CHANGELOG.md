# Changelog

All notable changes to this integration are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] - Unreleased

### Highlights

- Each Wevolor group (config entry) now shows up as its own device.
- Failed or timed-out commands are now reported as errors instead of being
  silently ignored, and commands to the same Wevolor hub are sent one at a
  time with a 10 second timeout.
- New opt-in options: experimental timed positioning (`cover.set_cover_position`
  with an estimated position), guided calibration of the travel time, and
  "Treat favorite position as closed". All are off by default; with default
  options the cover and Favorite button behave as in 1.1.x.

### Added

- A device per config entry, named `Wevolor <group name>` (model "Levolor
  Blind Group", with a link to the hub's web page). The existing cover and
  Favorite button are attached to it.
- An options flow (**Configure** on the integration entry) with:
  - **Enable experimental timed positioning**: the cover gains
    `cover.set_cover_position` and reports an estimated position, an
    opening/closing state and the `target_position` and `movement_direction`
    attributes while moving. Partial moves send Open or Close and then a timed
    Stop. The estimated position is restored after a Home Assistant restart;
    a blind that was moving at that moment (no Stop could be sent) is assumed
    to have reached the end point in its direction of travel.
  - **Full travel time in seconds**: required once experimental positioning is
    on. Turning experimental positioning off keeps the stored value.
  - **Treat favorite position as closed**: closing sends the Favorite command
    instead of Close, and the favorite position is reported as 0 % (closed).
- Guided calibration of the travel time, with three entities that exist only
  while experimental positioning is on: **Start calibration** (button),
  **Observed percent open** (number) and **Calibration status** (sensor).
- While experimental positioning is on, a `cover.set_cover_position` to the
  position the cover is already at is skipped (no command sent) when a
  command from this integration put it there in the last 12 hours. This
  spares the remote when automations (e.g. Adaptive Cover) repeat the same
  position. `cover.open_cover` and `cover.close_cover` are never skipped.
- Translated error messages for failed and timed-out hub commands.
- Automated tests, run in CI against Home Assistant 2026.2 and 2024.12.

### Changed

- **Errors are raised.** A command the hub rejects (non-200 response),
  doesn't answer within 10 seconds, or that fails with a network error now
  raises an error. It shows up in the UI, and an automation or script stops
  at that step unless the step uses `continue_on_error: true`. In 1.1.x such
  failures were ignored.
- **Commands to the same hub are serialized.** All groups (config entries) on
  one Wevolor hub share a queue, so commands to that hub are sent one after
  another. Each command times out after 10 seconds, so an unresponsive hub
  delays the queue by at most 10 seconds per command (previously a single
  call could hang for minutes).
- **Stop is retried once.** If a Stop command fails, it is sent once more
  after 0.25 seconds before an error is raised. With experimental positioning,
  if both attempts fail during a move, the estimated position jumps to the end
  point in the direction of travel (the blind most likely kept going).
- With "Treat favorite position as closed" on, the Favorite button entity is
  removed (Close does the same thing). It returns, with the same entity ID,
  when the option is turned off, but customizations made to it in the entity
  registry (name, icon, area) are lost.
- Changing only the travel time in the options is applied without reloading
  the integration. Any other option change reloads the entry.
- Minimum Home Assistant version is now 2024.12.0.

### Fixed

- Hub failures were silently ignored, so automations "succeeded" while the
  blinds didn't move.
- An unresponsive hub could leave a service call hanging for minutes.
- Adding a group no longer waits up to 5 minutes for an unresponsive hub: the
  connection check uses the same 10 second timeout (and hub queue) as
  commands, and an unexpected status reply is reported as "cannot connect".
- Removed stray compiled Python files (`__pycache__`) from the package.

### Upgrade notes

- **Requires Home Assistant 2024.12.0 or newer.**
- No configuration migration: existing entries keep working unchanged, and
  all new options default to off.
- Entity IDs and unique IDs of the existing cover and Favorite button are
  unchanged, so history, dashboards and automations keep working.
- A new device appears for each config entry, holding that entry's entities.
- Errors now raise. Automations that call these blinds while the hub may be
  offline will stop at the failing step; add `continue_on_error: true` to the
  step if that is not wanted.
- Commands to the same hub are serialized with a 10 second timeout per
  command. A scene that moves several groups on one hub sends them one after
  another. If the hub is offline, each command takes up to 10 seconds (Stop up
  to about 20 seconds, because of the retry) to fail, and queued commands wait
  for those ahead of them, so the Nth command in the queue may take about
  N × 10 seconds to fail.

## [1.1.2] and earlier

See the [GitHub releases](https://github.com/timstallmann/home-assistant-wevolor/releases).

[1.2.0]: https://github.com/timstallmann/home-assistant-wevolor/releases/tag/v1.2.0
[1.1.2]: https://github.com/timstallmann/home-assistant-wevolor/releases
