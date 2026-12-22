# When a simulation fails

A failed simulation is useful. Work out the cause, then make one change.

1. **Read the failing check**: what was expected, what happened, and by how much. Look at when it happened too:
   motion runs mark every stall and collision with its time.
2. **Decide what kind of failure it is.** Is the design wrong, the model wrong, or did the simulator not finish? A run
   that didn't finish says nothing about the design.
3. **Explain it with a calculation.** If your explanation is right, it predicts the number you saw.
4. **Change one thing**, predict the new result, and run the same scenario again.
5. **Tell the user** what failed, why, what you changed, and the numbers before and after.

Never make a check pass by loosening the requirement, reducing the load, shortening the run or removing the check. If
the requirement itself is the problem, say so and let the user decide.

After three failed attempts at the same problem, stop. Tell the user what you tried and offer the choices you see.

## Circuit

| Symptom | Likely causes |
|---|---|
| Simulation doesn't converge | No path to ground, a floating node, an ideal switch across an ideal source |
| Rail too low | Supply or wire resistance too high, regulator near dropout, load larger than budgeted |
| Rail dips when a motor starts | Too little bulk capacitance, a shared supply path, supply current limit |
| Large spike at switch-off | No flyback path |
| Part over its power rating | Linear regulator with a large voltage drop, MOSFET not fully on |
| Motor draws no current | No stimulus on the controller pin, or the driver isn't enabled |
| Peak or RMS measurement refused | The run simulates only an average there: measure the mean, or use the run's own checks |
| Motor current over the driver limit | Stall current not considered, current limit not set |

## Mechanics

| Symptom | Likely causes and fixes |
|---|---|
| Motor stalls | Torque at that speed is too low: add a reduction if there's speed to spare, otherwise a stronger motor |
| Reaches the target late | Speed limit reached: less reduction, a faster motor or a higher voltage |
| Stalls only at one angle | Gravity peaks there: balance the load or move its centre of mass |
| Overshoots or oscillates | Large inertia for the motor: slower acceleration, more reduction, softer control gains |
| Collision | Joint limit too wide, or parts too close at the end of travel |
| Assembly jumps apart at the start | Parts overlap in the starting position |

A gearbox fixes torque and costs speed, so check both again after adding one. `calc_motor_sizing` gives the range of
ratios that satisfies both.
