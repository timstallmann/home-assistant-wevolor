# Home Assistant integration for Wevolor
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)

[Levolor](https://levolor.com) is an American manufacturer of window shades and coverings. Motorized Levolor blinds can be controlled via the [Levolor Premium 6-Channel Remote](https://www.levolor.com/premium-6-channel-remote.html), which syncs via Bluetooth with a smartphone app but does not offer any remote control over Wi-Fi.

[Wevolor](https://wevolor.com) is a Wi-Fi-enabled IoT device, built by Roger Hoggarth, which syncs with the Levolor 6-channel remote to allow linking Levolor blinds to a home automation system. The Wevolor firmware can be downloaded for free and installed on a compatible Arduino device, or Wevolor devices can be purchased from the Wevolor website.

This integration supports Wevolor [version 5.4](https://wevolor.com/instructions/wevolor_instructions_5_4.html) and greater, using the locally available API. Your Wevolor device will need to have a static IP address on the local network since Wevolor does not support any sort of auto-discovery.

## Configuration

```
  host:
    description: The IP address of the Wevolor device on the local network.
  name:
    description: Name for this channel grouping.
  channel_1 ... channel_6:
    description:  Whether or not channel 1 - 6 should be included in commands sent to this group.
  support_tilt:
    description: Set true if any of the Levolor blinds you are controlling support tilt, false otherwise.
```

## Cover

After setup, a new cover entity will appear in Home Assistant, controlling the various channels you specified.

For more information on working with shades in Home Assistant, see the [Covers component](/integrations/cover/).

Available services: `cover.open_cover`, `cover.close_cover`, `cover.stop_cover`. When tilt is enabled, `cover.open_cover_tilt`, `cover.close_cover_tilt` and `cover.stop_cover_tilt` are also available.

### Errors and timeouts

If the Wevolor hub rejects a command, doesn't respond within 10 seconds, or can't be reached, the action fails with an error. You'll see it in the UI, and an automation or script stops at that step unless the step has `continue_on_error: true`. A failed stop is retried once before the error is raised.

All groups that use the same Wevolor hub share one queue: commands to a hub are sent one at a time, so a scene that moves several groups sends them one after another. If the hub is offline, each command takes up to 10 seconds to fail, and queued commands wait for those ahead of them: the third command in the queue can take about 30 seconds to fail.

## Button

Favorite position for shades is exposed via a button, e.g. `button.wevolor_living_room_to_favorite_position` for a group named "Living Room". The button is removed while "Treat favorite position as closed" is on (see below).

## Device

Each group (config entry) appears as a device named "Wevolor <group name>", holding the group's cover, button and, when enabled, calibration entities.

## Options

Open *Settings → Devices & services → Wevolor*, then **Configure** on a group. All options are off by default; with everything off, the integration behaves as it did in 1.1.x, apart from the error reporting, command queuing and Stop retry described above.

```
  experimental_positioning:
    description: Enable experimental timed positioning (see below).
  full_travel_time_secs:
    description: Time in seconds for the blind to travel between its end points.
      Shown once experimental positioning is enabled, and required then.
      Turning experimental positioning off keeps the stored value.
  treat_favorite_as_closed:
    description: Close sends the Favorite command instead of Close, and the
      favorite position is reported as closed (0 %).
```

Changing only the travel time takes effect immediately. Changing any other option reloads the group (see the limitations below if a blind is moving at that moment).

### Experimental timed positioning

The Wevolor hub can't report where a blind is, so this mode estimates the position from time. When enabled, the cover entity also supports `cover.set_cover_position` and reports a position from 0 (closed) to 100 (open):

- To move to a position, the integration sends Open or Close, then sends Stop after the matching fraction of the full travel time (for example, from 100 to 25 takes 75 % of the travel time).
- Setting the position to 0 or 100 sends a plain Close or Open, with no timed Stop; the motor stops at its end point by itself.
- While the blind moves, the reported position is updated about every 15 seconds, and again when the move ends (or is stopped). The `target_position` and `movement_direction` attributes show a move in progress.
- The estimated position is restored after a Home Assistant restart. If a blind was moving at that moment, it is assumed to have reached the end of its travel (see the limitations below).

To get a first travel time, fully close the blind, time a complete open with a stopwatch, enable the option and enter that time. Guided calibration (below) can then refine it.

#### Skipping repeated positions

Some automations (for example Adaptive Cover) send the same `cover.set_cover_position` over and over. Each command sent costs the remote some battery, so the integration skips a set-position command when:

- the cover isn't moving, the requested position equals the estimated position, and that position was reached by a command this integration sent successfully less than 12 hours ago: a full open or close (once its travel time has passed), or a partial move whose timed Stop was sent; or
- the cover isn't moving and the requested position is between 1 and 99 and equals the estimated position. Such a command could only produce a zero-length move.

Anything that makes the estimate less certain clears the 12-hour "anchor", so the next set-position to 0 or 100 is sent again: a Stop, a press of the Favorite button, any other move, a failed command, and a Home Assistant restart or reload of the integration.

`cover.open_cover` and `cover.close_cover` are never skipped. While the cover is moving, a set-position between 1 and 99 that equals the current estimated position stops it there.

#### Guided calibration

When experimental positioning is on and a travel time is set, three entities appear on the group's device:

- **Start calibration** (button): starts a calibration run. Unavailable while one is running.
- **Observed percent open** (number, 0–100 %): where you enter how open the blind actually is. Only available when calibration is waiting for it.
- **Calibration status** (sensor): the current step. Its attributes include the trial count, the configured travel time and the travel time being tried.

Steps:

1. Press **Start calibration**. The blind fully opens; the integration waits the travel time plus one second.
2. It then moves the blind to 50 % using the current travel time, and waits again, until the hub has accepted the Stop at 50 % (up to 30 more seconds if other commands are queued on the hub).
3. The status changes to *Awaiting observation*. Look at the blind and enter in **Observed percent open** how open it is (0 = closed, 100 = fully open; with "Treat favorite position as closed", 0 = the favorite position).
4. If you entered 45 to 55, the status becomes *Complete* and the refined travel time is saved to the options. Otherwise the status is *Adjusting*: the travel time is corrected (travel time × 50 / (100 − observed)) and a new run starts automatically from step 1.

Statuses: *Idle*, *Starting*, *Opening to anchor*, *Moving to target*, *Awaiting observation*, *Adjusting*, *Complete*, *Invalid observation* (you entered 100; enter a lower value), *Interrupted* (the cover was stopped or moved by another command during a run, so it isn't where calibration expects, or the Stop at 50 % failed or wasn't accepted within 30 seconds), *Missing cover* and *Error* (the hub didn't accept a command).

There is no cancel button. To abandon a calibration, reload the integration entry (or restart Home Assistant): the status returns to *Idle* and the configured travel time is unchanged. A move already in progress is not stopped.

Calibration only sees commands sent through Home Assistant; it can't tell if someone uses the remote or app during a run.

### Treat favorite position as closed

Useful if your "closed" is really the favorite position (for example, blinds that shouldn't go all the way down). With this option on:

- Close (and set-position to 0) sends the Favorite command instead of Close.
- With experimental positioning, 0 % means the favorite position and 100 % fully open. Positions in between are reached with the normal Close/Open commands plus a timed Stop, so the travel time must be the time from the favorite position to fully open, not from fully closed.
- The Favorite button entity is removed, since Close does the same. It comes back with the same entity ID when the option is turned off, but changes you made to it in the entity settings (name, icon, area) are lost.

### Known limitations

These apply to experimental timed positioning:

- **Remote and app use isn't seen.** Moving a blind with the Levolor remote or app, or with the Favorite button, makes the estimate wrong until the next full open or close sent from Home Assistant.
- **Speed isn't constant.** Roller blinds often move faster or slower as the fabric rolls up, so a timed position near the middle can be off even with a good travel time.
- **One travel time per group.** A group with blinds of different sizes uses one travel time for all of them, so partial positions differ between blinds.
- **Starting position.** When you first enable the option, the blind is assumed to be fully open. Fully open or close it once from Home Assistant to start from a known position.
- **Restart or reload during a move.** If Home Assistant restarts, or the integration reloads (e.g. after changing options), while a blind is moving, no Stop is sent: the blind runs to the end of its travel. The estimate is restored as fully open or fully closed (in the direction it was moving), but not anchored, so the next set-position to 0 or 100 is sent.
- **Failed Stop.** If a Stop fails (also after its retry), whether you pressed Stop or it ended a partial move, the blind most likely keeps going, so the estimate jumps to the end point in the direction it was moving.
- **Delayed timed stops.** The Stop that ends a partial move waits its turn in the hub's queue. If commands to other groups on the same hub are ahead of it (for example one waiting out the 10 second timeout of an unresponsive hub), the Stop is sent late and the blind overshoots the requested position.
- **Skipped set-position after remote/app use.** The 12-hour skip only knows about commands sent from Home Assistant. If someone moved the blind with the remote or app since, a set-position to the position Home Assistant last sent is still skipped. Press Open or Close in Home Assistant to resync.
- **Set-position while moving.** Setting the position (1 to 99) to where the blind is currently estimated to be, while it's moving, stops it there rather than being ignored.
- Tilt isn't tracked.

# Local development

Run `pip install -r requirements.test.txt` to install requirements. Run `pre-commit install` to setup pre commit.
Run `pytest` to run the test suite. To test against the oldest supported Home Assistant (2024.12, Python 3.12), install `requirements.test-min.txt` in a separate environment instead.
