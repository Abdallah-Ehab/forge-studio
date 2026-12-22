# Electronics (gate G2)

Design the circuit, prove it in simulation, and submit it.

Start from the approved concept: `decision_get_latest` gives the chosen option.

The final motor choice comes later, at G3, but the circuit needs a driver and a supply now. Do a rough torque estimate
with `calc_load_torque`, pick a likely motor, and choose a driver and supply that would also suit the alternatives.
Say in the proposal which motors the circuit can drive. That avoids reopening this gate later.

## Order of work

1. **Power budget first.** `calc_power_budget` with every load at its worst case, motors at stall current. This sets
   the supply, the regulator and the wire sizes.
2. **Choose parts** with `parts_search`, and read each one's limits with `parts_get`. Don't rely on remembered
   datasheet values. If a part is `unverified`, tell the user.
   Prefer parts that have a simulation model: the search results show which do. Without one, this gate can't be
   proven for that part.
3. **Build in blocks**: power input, regulation, controller, drivers, motors, sensors. Add parts with
   `circuit_add_component` and connect them with `circuit_connect`, one block at a time, so the user can follow.
4. **Validate** each block with `circuit_validate`, and fix every error before you go on.
5. **Simulate** with `spice_run`:
   - Operating point: do the rails sit where they should?
   - Transient: switching, motor start and the worst load step.
6. **Read the checks** with `spice_get_results`. Compare them with your hand calculation. If they differ by more than
   the tolerance you'd expect, find the reason before you trust either.

## Easy to forget

- A common ground between the logic supply and the motor supply.
- Decoupling capacitors at every IC, and a bulk capacitor at every motor driver.
- A flyback path for every coil: relay, solenoid or brushed motor.
- A gate resistor, and a pull-down so that a MOSFET stays off while the controller starts.
- Logic levels: a 3.3 V output may not switch a 5 V part, and 5 V can damage a 3.3 V input.
- Servos and motors powered from the supply, never from a controller pin or its regulator.
- Stall current. It's often 5 to 10 times the running current, and the driver has to survive it.

## Gate G2

Every requirement tagged `electrical` needs a check in a passing SPICE run made with the current circuit. Changing the
circuit makes older runs invalid, so simulate again after the last change. An engineering calculation doesn't
count as a SPICE run.

In the proposal, state what was simulated and for how long, the worst margin, and what the simulation doesn't cover,
such as heat, electrical noise, or the real firmware. Export the schematic with `kicad_export` if the user wants it.
