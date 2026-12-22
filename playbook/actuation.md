# Actuation and mechanism (gate G3)

Choose how each axis moves: the motor, and what sits between the motor and the load.

## Calculate for each axis

Give every calculation a `title` that names the joint and the calculation, such as "Pan load torque" or "Tilt motor
sizing". The user sees it in the evidence list, where the runs for two axes otherwise look the same.

1. **Required torque or force** with `calc_load_torque`: gravity at the worst angle, friction, and acceleration. For
   small loads, acceleration is often the largest part, so don't leave it out.
2. **Required speed** at the joint, and then at the motor after gearing.
3. **Compare options** with `mechanism_list_options` and `actuator_list_options`.
4. **Gearing** with `calc_drivetrain`. A reduction of N gives N times the torque (less the losses) at 1/N of the speed.
   Reflected inertia drops by N².
5. **Torque at speed** with `calc_motor_curve`. Holding or stall torque on the box says little about a motor that is
   turning. For a stepper, pass the driver's `supply_voltage` and the `current_limit` set on it in the approved circuit,
   not the motor's rated current. G4 refuses a curve that promises more torque than the motor gives at that limit.
6. **Margin** with `calc_motor_sizing`. Give it the motor's `component_id`, with the same supply voltage and current
   limit for a stepper, and it uses that curve. Aim for a safety factor of at least 2 *at the working speed*.
   It also returns the range of gear ratios that would work with this motor.
7. **Travel.** Many hobby servos turn 180 degrees or less in total. Compare that with the range the joint needs, after
   gearing.

## Present the trade-off

Give 2-3 options that would all meet the requirements. Leave out any that can't, and mention why in one line. For
each option show:

- Required and available torque at speed, and the margin, both with units.
- Speed, precision and backlash, noise, cost, complexity.
- What happens when power is lost. A worm gear or lead screw may hold the load; a belt or a direct drive lets it drop.
- Whether the approved circuit already supports it. If an option needs a different motor, driver or supply, say so
  clearly: that means reopening G2, and only the user can do that.

Recommend one. Name the deciding factor in one sentence.

## Gate G3

Needs at least 2 options and a recommended one. Put the calculation run ids in the proposal as evidence, and list
the assumptions, especially friction coefficients and efficiency.
