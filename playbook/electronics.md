# Electronics (gate G2)

Design the circuit, prove it in simulation, and submit it.

Start from the approved concept: `decision_get_latest` gives the chosen option.

In a full project, the final motor choice comes later, at G3, but the circuit needs a driver and a supply now. Do a rough torque estimate
with `calc_load_torque`, pick a likely motor, and choose a driver and supply that would also suit the alternatives.
Say in the proposal which motors the circuit can drive. That avoids reopening this gate later.

## Order of work

1. **Power budget first.** `calc_power_budget` with every load at its worst case, motors at stall current. This sets
   the supply, the regulator and the wire sizes.
   For a battery, `calc_battery_life` tells how long it lasts. Give it `phases`, such as awake and asleep, and tell the user
   its warnings and assumptions, not only the hours. An Arduino Uno or Nano draws a lot even while its chip sleeps.
2. **Choose parts** with `parts_search`, and read each one's limits with `parts_get`. Don't rely on remembered
   datasheet values. If a part is `unverified`, tell the user.
   Prefer parts that have a simulation model: the search results show which do. Without one, this gate can't be
   proven for that part. Read the part's notes too: some need a value set before they can be simulated.
3. **Build in blocks**: power input, regulation, controller, drivers, motors, sensors. Add parts with
   `circuit_add_component` and connect them with `circuit_connect`, one block at a time, so the user can follow.
   - Give every supply net its `voltage`. Runs check only declared rails against the 5 % limit.
   - Use the net names and refs that the requirements mention.
   - After each block, tidy the drawing with `circuit_arrange`. It doesn't invalidate runs.
   - Change a value with `circuit_update_component`, which keeps the wiring.
4. **Validate** each block with `circuit_validate`, and fix every error before you go on.
5. **Simulate** with `spice_run`:
   - Operating point: do the rails sit where they should?
   - Transient: switching, motor start and the worst load step.
   - Drive the controller's pins with `stimuli`. No firmware runs, so a pin without one does nothing, and a motor that
     never starts passes every current limit.
   - To see power-up, ramp the supplies with `supply_rise_time`. Checks then skip the first half of the run, unless you
     set `settle_time`.
   - Link a requirement to a measurement with `requirement_ids` if its metric isn't a channel.
   - Runs of 1 s or more average the PWM, which only some drivers support. Simulate step pulses in shorter runs,
     and also PWM that drives an LED or a MOSFET gate through a resistor, with `averaged` left unset.
6. **Read the checks** with `spice_get_results`, without `channels`; with `channels` it returns only their statistics
   and traces. Compare them with your hand calculation. If they differ by more than
   the tolerance you'd expect, find the reason before you trust either.
   - A switching regulator is simulated as an average, so its waveforms lack ripple and the catch diode's current. The
     checks estimate those and say how. Use the checks, not the traces.
   - Lines in the run's `assumptions` that start with "Not checked" are open questions. Compare the values with the
     datasheet, and tell the user.

## Easy to forget

- A common ground between the logic supply and the motor supply.
- Decoupling capacitors at every IC, and a bulk capacitor at every motor driver.
- A flyback path for every coil: relay, solenoid or brushed motor.
- The weakness of small batteries. A 9 V block has more than 1 ohm inside and can't start a motor; the library's batteries show that.
- A gate resistor, and a pull-down so that a MOSFET stays off while the controller starts.
- Logic levels: a 3.3 V output may not switch a 5 V part, and 5 V can damage a 3.3 V input.
- Servos and motors powered from the supply, never from a controller pin or its regulator.
- The catch diode of a buck converter. It carries most of the load current when the output voltage is low, so rate it
  for that.
- Stall current. It's often 5 to 10 times the running current, and the driver has to survive it.

## Code

If the circuit has a microcontroller, write its program with `firmware_set` once the pins are settled. `firmware_get` lists the
connected pins, what they lead to and how the code calls them. Read it again before every change, because the user edits the
same code. After you move a wire to another pin, update the code too. Then run `firmware_check`, which compiles it, and
repair what it finds. `firmware_run` runs it together with the circuit (Arduino Uno and Nano): press the buttons with `moments`,
use Serial to see what the code thinks, and look at the recorded signals. `serial_input` sends text to the code, and `before` sets
switches, knobs and sensors for the start. If the project also has moving
parts, `machine_run` lets the code move them; see the page `mechanical`. For other boards, tell the user that the code is untested. A code run is never
evidence for a gate.

The user can run the same code live: **Live with code** in the Circuit tab, with buttons, knobs, displays and Serial while it runs. Tell
them about it when the code works, and what to try. Only the user can put it on a real board, with **Upload** in the Code tab.
If the real thing behaves differently, let the code print what it measures and ask them to press **Show what it prints** there.
Then read it with `firmware_get_serial` and compare it with the text of `firmware_run`. Forge has ready-made circuits for beginners, see `project_list_examples`.

**Parts that the library lacks.** First search with other words. If the part really isn't there, tell the user, and add it with
`parts_save_own`: `like` a library part that works the same way, or as a `module` with its pins. Take every number from its datasheet, name
the page in `sources`, and never guess. A module's other pins aren't simulated, so say what stays untested.

**Displays, sensors and other modules.** The page `modules` has a table of the everyday parts that answer the code: distance sensor,
DHT11 and DHT22, DS18B20, keypad, encoder, remote control, colour LEDs, buzzers, digits, LCD, motion sensor, servo driver,
shift register and memory.
For each one it has tested code that needs no library. Read it before you write code for one of them. These parts also answer, on I2C
or SPI:

| Part | Id | On the bus |
|---|---|---|
| OLED display 128x64, SSD1306 | `oled-ssd1306-128x64-generic` | I2C, 0x3C |
| LED matrix 8x8, MAX7219 | `led-matrix-max7219-8x8-generic` | SPI. For several in a row, connect DOUT to the next DIN |
| Temperature, humidity and air pressure, BME280 | `adafruit-2652` | I2C, 0x77, or 0x76 with SDO on ground |
| Clock with thermometer, DS3231 | `adafruit-3013` | I2C, 0x68. `clock` sets its time |
| Magnetic angle sensor, AS5600 | `as5600` | I2C, 0x36. Needs pull-up resistors |

- On the Uno and Nano, I2C is SDA on A4 and SCL on A5. SPI.h uses D13 as the clock and D11 as data.
- They only answer if the circuit gives them power, ground, the right pins and, on I2C, pull-up resistors. `firmware_get` also lists
  these parts, with the mistakes in their wires. After a run, `parts` says for each one whether it answered, and why not.
- What a sensor measures is a control, such as `U2.temperature`. Set it in `before`, and change it in `moments`.
- You get a picture of each display at the end of the run. `firmware_get_display` shows it at another moment, and with `as_text` it
  also tells letters, colours and the tone of a buzzer. A tone that a pin plays is not in the graphs, except its first pulses.
- **Libraries.** Wire, SPI, EEPROM and SoftwareSerial are always there. Others, such as Adafruit_SSD1306, are only there if the
  user has installed them, and Forge never downloads any. If `firmware_check` says "No such file or directory" for a header, write
  to the chip yourself, as on the page `modules` or by its datasheet, or ask the user to install the library.
- Two mistakes leave a display dark: an SSD1306 needs its charge pump (0x8D, 0x14) and then 0xAF, and a MAX7219 sleeps until
  register 0x0C is 1. A new SSD1306 shows random dots until the code clears its memory.
- The sensors here have no noise, and contacts don't bounce. Parts on a serial line, I2C on other pins, and the alarm pin of the clock aren't imitated.
  The graphs don't show the pulses of the buses. Say so if the user relies on them.

## Breadboard

Beginners usually build a circuit on a breadboard first. `breadboard_make` plans it hole by hole, at any stage, for the circuit that
the user sees. It changes nothing in the circuit and is never evidence for a gate.

1. Call it when the circuit works. It takes the smallest breadboard that is enough; set `size` only if the user has a certain one.
2. Read `warnings` to the user, all of them: too much current or voltage for a breadboard, chips that need an adapter, thick legs.
   What stays beside the breadboard is in `beside`, with the reason.
   Sensors such as the HC-SR04 and the DHT22 stand on their own pins and look away from the breadboard. If a step says that the order
   of the pins differs between makers, let the user read the names on their module to you before they connect the power.
3. Send the user to the **Breadboard** view of the **Circuit** tab. It shows the drawing and one step at a time. If they ask you
   instead, go through `steps` in their order, a few at a time, with the hole names as they are. Never invent a hole or change one.
4. `breadboard_print` writes the plan as a page. The build guide shows it too, as long as the circuit hasn't changed since.

Forge refuses to show a plan that doesn't match the circuit. It can't see what the user builds. If their circuit doesn't work, let them
compare each wire with the plan, then the direction of LEDs and capacitors, then press loose wires in. After a change of the circuit the
plan is `stale`: call `breadboard_make` again. Parts may then move, so tell the user before they have built half of it.

## Circuit board

If the user wants a real board instead of a breadboard, make one when the circuit works. It is possible at any stage, changes
nothing in the circuit, and is never evidence for a gate. The user can do all of it in the **Board** view of the **Circuit** tab.

1. `board_make` gives every part a footprint and a place. Without a size, the board gets as large as it needs. Ask first whether they
   will order the board or etch it at home (`rules`), and what size or case it has to fit. Motors, supplies and switches outside the
   board get a terminal or header for their wires.
2. Read the result. It names every part that Forge knows no footprint for: with `board_edit`, put it on with a place for its wires, or
   leave it out with a reason. Never guess a footprint. Pass on the `notes` of the parts, because sizes of
   generic parts are only typical ones. In `nets`, look at the currents: they are worst-case estimates, and set the width of the
   tracks. Correct one with the operation `current` if you know better.
3. Move parts with `board_edit` if the user needs a connector on a certain side. What was moved by hand stays there. `board_arrange`
   places the others again.
4. `board_route` draws the tracks. If `missing` isn't empty, make the board larger or move parts apart, and route again. Never call a
   board finished while something is missing.
5. `board_check` compares the copper with the circuit and runs KiCad's design rules check, if KiCad is installed. What
   says "not checked" hasn't passed. Repair every problem and check again.
6. `board_export` makes a ZIP for a board maker, or drawings to print. It orders nothing. Don't upload a design anywhere yourself.

After a change of the circuit, the board is `stale`. Call `board_make` again: parts and tracks that still fit are kept. Then route with
`only_missing` and check.

Say what isn't checked: noise, heat, impedance, high voltage and radio interference. A person who knows circuit boards should look at
it before it's ordered. Forge refuses boards for more than 60 V. For mains voltage, use a finished, certified supply outside the board.

## Choosing values

Don't guess a value and hope. `bench_try_values` simulates the draft with a range of values for one part and says which break no
limit. `bench_try_spread` then tries real parts, which are a bit off, in their worst combination. A design that only works with
exact values isn't finished: move the value away from the limit. Both work on the draft, so they are no evidence for the gate.

## Gate G2

Every requirement tagged `electrical` needs a check in a passing SPICE run made with the current circuit. Changing the
circuit or a requirement makes older runs invalid, so simulate again after the last change. An engineering calculation
doesn't count as a SPICE run.

A failed `should` or `could` blocks the gate too. Change the design, or say openly that the requirement should change.
Requirements are locked at this stage, so the user has to reopen G1 for that: explain why, and let them decide.

In the proposal, state what was simulated and for how long, the worst margin, and what the simulation doesn't cover,
such as heat, electrical noise, the real firmware, and everything the run lists as "Not checked". Export the schematic
with `kicad_export` if the user wants it. It also runs KiCad's own rules check, which the gate doesn't look at, so
report any errors yourself.
