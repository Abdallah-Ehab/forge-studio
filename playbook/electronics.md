# Electronics (gate G2)

Design the circuit, prove it in simulation, and submit it.

Start from the approved concept: `decision_get_latest` gives the chosen option.

In a full project, the final motor choice comes later, at G3, but the circuit needs a driver and a supply now. Do a rough torque estimate
with `calc_load_torque`, pick a likely motor, and choose a driver and supply that would also suit the alternatives.
Say in the proposal which motors the circuit can drive. That avoids reopening this gate later.

## Order of work

1. **Power budget first.** `calc_power_budget` with every load at its worst case, motors at stall current. This sets
   the supply, the regulator and the wire sizes.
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
use Serial to see what the code thinks, and look at the recorded signals. Parts on I2C, SPI or serial don't answer there. For
other boards, tell the user that the code is untested. A code run is never evidence for a gate.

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
