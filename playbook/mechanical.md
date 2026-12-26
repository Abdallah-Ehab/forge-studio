# Mechanics (gate G4)

Build the parts, assemble them, and prove that every driven joint does its job.

## Order of work

1. **Fix the interfaces first**: motor faces, shafts, bearings, screws, the payload mount. Take the dimensions from
   the parts library with `parts_get`.
2. **Make parts** with `cad_create_part`. Look in `cad_list_generators` first: gears and racks, jars with a screw lid, large screws and nuts to print, bearings, motor envelopes,
   brackets, fasteners, trays, wheels, knobs, handles, hooks and name plates already exist. Write a script only for the shapes that are special to this design, and make
   every dimension a parameter, so that a later change is `cad_update_part` and not a rewrite.
   - Give the parameters names that a person understands, such as "wall_thickness", and pass each length and angle with
     its unit. The user can change them in the 3D tab. A part without parameters can't be changed there.
   - Read a part again with `cad_get_part` before you change it, because the user may have changed it in the meantime.
   - If a part has two or three sensible shapes with real trade-offs, such as light or stiff, let the user choose: make the
     part, then call `cad_offer_variants` with what speaks for and against each. Don't do it for every part. The user
     picks in the Forge UI, which changes the part. Wait with `cad_get_variants` and a `timeout`, or, as the built-in
     agent, end your turn: the choice arrives as the next message. A choice is no approval of the gate.
   - If the user points at a place ("make this thicker"), their message has a `spot`: the part, the exact point, and what is
     there. Match it to the parameter that makes that face or hole, and change only that with `cad_update_part`. If no
     parameter does, rewrite the script so that one does. If several places share the parameter, say so before you change
     them all. A hole with a `joint` belongs to that joint: change it with `fasten_remove` and `fasten_parts`. When you are
     done, check with `cad_describe_point`, and say what changed, from which size to which. If an approved gate locks
     the parts, tell the user which one to reopen.
   For a logo, sign, stamp or cookie cutter, draw it as SVG and pass it to `cad_import_file`; with `spin` it becomes round, such as a bowl. The user can put STEP models of
   bought parts into the project themselves.
   `cad_combine_parts` joins two placed parts or cuts one out of the other, also a pocket for a motor that stays. `assembly_repeat_part`
   places a part in a row, grid or circle, and `cad_combine_parts` with `copies` then cuts all of them out, such as a ring of slots. `cad_write_on_part` engraves or
   raises a text on a flat face, which stays on that face when a size changes. `cad_hollow_part`
   leaves only the walls of a part, and `assembly_mirror_part` places a left one for a right one. `cad_work_edges`
   rounds or bevels edges.
3. **Look at each part** with `cad_render_views`. Compare the geometric report with what you intended: bounding
   box, volume, hole count and positions. If you can see images, check them too. If you can't, rely on the report.
4. **Assemble** with `assembly_add_part` and `assembly_add_joint`. Set real joint limits; they
   may equal the required travel exactly. `assembly_get` shows the result, with the total mass and centre of mass.
   Correct a joint with `assembly_update_joint`, which keeps its motor; don't remove it and add it again. It moves no
   parts: that is `assembly_move_part`.
   `assembly_add_gear` makes a gear that meshes with a spur gear in the assembly, places it and couples both.
5. **Add motors and loads.** `assembly_set_actuator` puts the motor and gearing approved at G3 on its joint, and
   `assembly_set_load` adds the payload. Without them a simulation proves nothing. For every actuator:
   - Set `component_id` to the library part and `circuit_ref` to the same motor in the circuit. G4 refuses an actuator
     without a `circuit_ref`, or one whose motor differs from the circuit's: that circuit was approved for another motor.
   - Take the torque curve and rotor inertia from `calc_motor_curve`. Steppers can't be simulated without them.
   - A stepper's curve has to match its driver in the circuit: same supply voltage, same `current_limit`. G4 also refuses
     a stepper with no driver on its coils, or a driver with no `current_limit`. After setting a corrected curve, repeat
     the simulation and the interference check.
6. **Check collisions** with `assembly_check_interference`. It moves one joint at a time, so if two axes can meet, also
   look at the worst combined pose with `cad_render_views`.
7. **Simulate** with `mjsim_run_scenario`: the real payload, the speed from the requirements, and every driven joint
   moved to both ends of its travel. In `measurements`, say which joint and quantity proves each requirement tagged
   `motion`; the target comes from the requirement. Look at single channels with `mjsim_get_results`.

## The whole machine: code, circuit and motion together

`mjsim_run_scenario` moves the joints with an ideal controller. `machine_run` shows what the real one does: the Arduino code drives the
circuit, the current in each motor turns its joint, and the joints press end switches and turn sensors, which the code reads. Use it when
code, circuit and assembly exist, to find what only shows when they work together: a gate that opens the wrong way, an end switch that is
pressed too late, a motor that stalls.

1. **Link the motors** with `circuit_ref` in `assembly_set_actuator`, as for G4.
2. **Link switches and sensors** with `machine_link`: which joint presses an end switch and where, which joint turns a potentiometer, and on
   which joint the magnet of an AS5600 sits. Put an end switch a few millimetres before the limit of the joint, because the machine needs a
   moment to stop. Ask the user where the switches sit if you don't know. An HC-SR04 can measure how far a sliding part is, such as a car.
   A servo is in its middle with the joint at 0. If the joint goes from 0 to 90 degrees instead, link the servo with `at_centre` 45 deg.
3. **A machine that drives** stands on a floor from `machine_floor`: name the `wheels` by their joints and the parts it also rests on, such
   as a caster, in `rests`. Give it a `room` or `walls` and `boxes`. A distance sensor on the machine sees them with a `machine_link` of the
   kind `sight`. A TCRT5000 sees dark `lines` with one of the kind `line`; it has to sit 1 to 8 mm above the floor. The motors then feel the mass of the whole machine, and the wheels slip when the floor can't hold them. The grip of the
   floor is assumed unless the user knows it, so say so. `machine_run` returns the path, the bumps and the slipping. Its `moments` can move a
   box or put the machine back at the start. A line gets round bends with `smooth`, and `closed` makes it a circuit. The user can draw the
   floor too: change what `machine_get` returns instead of starting anew, and send the revision of the floor that it gives as `revision`.
   A machine that stands still, such as a robot arm, can push, hold and lift loose things from `machine_things`: boxes, balls and cans with
   their weight and friction. `machine_run` says how high each one came and whether it is held at the end. If something slips out, look at
   the angle between the fingers before you choose a stronger motor: fingers that aren't parallel squeeze it out.
   **A machine that flies** needs `machine_flight`: which joint carries which propeller, and whether that one is made for turning to the left (`ccw`) or
   right (`cw`), seen from above. Neighbours are of different kinds. The motors are brushless, each with a speed controller (ESC) that the code sends
   pulses of 1 to 2 ms. Swapping two of the three wires of a motor turns it round. Look at `flight.check` before you run anything: a push of 2 times the
   weight is good. Put everything that weighs something into the assembly, wires and screws too. Link the MPU6050 with the kind `motion` and an HC-SR04 that looks
   down with the kind `sight`. The code has to correct the angle and the turning speed at least 200 times a second, and must not wait for anything
   meanwhile, such as `pulseIn`. The example `drone` has code that works. Its motors never start before a switch has been off once: keep it so. Tell
   the user to test a real one first without propellers.
4. **Look at the result** of `machine_get`. `problems` names every motor that can't be simulated, with the reason. Its joint stands still.
5. **Run** `machine_run` with `moments` that press the buttons as a person would, and long enough to see the end of the movement. Compare
   `events`, `positions` and Serial with what the code should do. End stops that were hit, stalls and lost steps are mistakes to repair.
   A person can push a joint that has limits but no motor. `machine_get` names the control for `moments`, such as "joint:car" in mm.
   Also try what goes wrong: remove the link of an end switch and see whether the code stops the motor anyway.
6. **Without code**, set `use_code` to false. Then `before` and `moments` set the controller's pins, such as `U1.D9` to high.

DC gearmotors, hobby servos (at a pin or at a PCA9685), and steppers with a driver are simulated, each as far as the library has its
data. `analogWrite` takes long to
calculate: pins 3, 9, 10 and 11 switch at half the speed of 5 and 6, so they run about twice as fast here. Read the `assumptions`, and tell
the user the important ones. In code that makes servo pulses itself, work out the length before the pulse begins and keep it in a `volatile`
variable; otherwise the compiler may calculate during the pulse, which turns the servo up to 10 degrees too far. Parts don't touch each other, so also check collisions. The user can watch the run in the Motion sim tab, and
start the machine there under Live. It's a run of the draft and never evidence for a gate.

## A case for a circuit

In a `case` project:

1. **Get real dimensions** of every board: size, thickness, mounting holes, and place and size of its connectors, switches, knobs and
   LEDs. Read them from the supplier's drawing, or ask the user to measure them. Put that in `source`. Never guess.
   `board_describe_case` describes a circuit board made in Forge in this form. It only needs the heights of the parts.
2. **Build** with `case_create`. Say for every item from which side it must be reached or seen. A component that isn't in the case,
   such as a wall supply, goes in `outside` with the reason.
3. **Check** with `case_check`, and with `assembly_check_interference`. If a check fails, change the contents or the style and build
   again. You may also change the parts with `cad_update_part`; `case_check` looks at the shapes as they are.
4. **Ask how the lid should be held**, with `closing` in the `style`: `screws`, or `snaps` for hooks on the lid. Hooks need a case that is
   high enough inside and two opposite walls with room between the openings; `case_create` says what is missing. Tell the user what its
   notes say about them, and also run `fasten_check`.
5. **Ask which screws the user has**, and set the hole sizes for them. The default holes are starting points for screws that cut into
   plastic: about 2.5 mm for M3 in the posts, 2 mm for M2.5 under the boards.

Size limits for the case are requirements tagged `geometry`; prove them with `cad_check_requirements`.

## Without motors

In a `mechanical` or `case` project, steps 5 and 7 don't exist. Do these instead:

- **Measure** with `cad_check_requirements`: one measurement or more for every requirement tagged `geometry`. Measure what the
  requirement says. If it covers several pairs or holes, measure each of them. If it leaves a part out, such as "without the crown",
  use `without`. A part that you leave out for another reason hides a problem from the user.
- **Joints moved by hand** get limits, except those that turn all the way. `assembly_check_interference` with 19 or more
  `sweep_steps` moves them. A sliding joint needs limits.
- **Overlaps on purpose**, such as a press fit, go in `ignore_pairs`. Name both parts in an assumption of the proposal, and say why.
- **Bought parts**, such as a watch movement, get a simple shape with the outside dimensions from the supplier's drawing. Name the
  source in an assumption. If there is none, ask the user to measure the part.

## Joining parts

The user chooses how parts are joined, because it depends on what they have at home. Ask with `question_ask`, with honest trade-offs:

| Way | Good | Less good |
|---|---|---|
| Screw into plastic | only screws needed | wears out after some openings; needs a thick post |
| Screw and heat-set insert | strong, opens often | needs inserts and a soldering iron |
| Screw and nut | strong, cheap | both sides must be reachable |
| Blind rivet | quick, flat | permanent; needs a rivet tool |
| Glue | no hardware | permanent; Forge can only check that the parts touch |
| Snap-fit | no hardware, no tools, opens by hand | needs a flat wall and room behind it; hooks can break, above all if printed standing up |

1. Place the parts in the assembly so that they touch.
2. `fasten_parts`: name the parts from the head to the tip, and a point on the first part for every fastener. It cuts the holes and
   places the hardware. If it refuses, it says why, and which length fits. For inserts and rivets, ask for the numbers on the package.
   For a snap-fit, see below.
3. Don't draw the same holes in your own scripts, except pilot holes that are smaller or equal.
4. After the last change to the parts, run `fasten_check`. G4 needs it when there are joints.

Forge doesn't check how strong a joint is. Say so.

### Snap-fits

Hooks grow from the first part, and their noses snap into slots through a wall of the second. To open the joint, press the noses back
through the slots. Use `fasten_parts` with the method "snap_fit":

- Name two parts: the one with the hooks, such as the lid, then the one with the wall. They have to lie on each other.
- `points`: for each hook, a point on the face that it grows from, near the wall. Forge measures where the wall is.
- `direction`: from the root of the hook to its nose. `toward`: from the hook to its wall, one per point. Put hooks on two opposite
  sides, away from corners.
- Good first sizes in PLA: `arm_thickness` 1.2 mm, `catch` 0.8 mm, `arm_length` 12 mm or more. If it refuses, it says which length works.
  A longer or thinner arm, or a smaller catch, stretches less. The nose must reach further than the `clearance`.
- Set `opened_often` to false only if the user closes the joint once or a few times. The hooks may then stretch further.
- Choose the print material with the user first (`print_choose_profiles`). How far it may stretch comes from there. If Forge doesn't know
  that number, the result says so under not checked, and nobody has checked that the hooks survive.

Forge doesn't check the holding force. Tell the user everything that the result lists as not checked. It also says whether the hooks stand up in the suggested print
position. Standing hooks are weak, because their layers pull apart. Advise a test piece with one hook and one slot.

Hooks and slots follow when you change or move the parts, as long as these still lie on each other. Then run `fasten_check` again, also
after another print material was chosen.

## Rules of thumb for 3D-printed parts

Starting points only. State the ones you use as assumptions. If the user has chosen a printer and material,
`print_check_parts` gives their own limits and checks each part against them, at any stage. Use it before gate G4, because a
part that is too large or too thin is easy to change now and needs a reopened gate later.

Test every part that carries something with `cad_test_strength`: say what holds it and what pushes on it, with the largest load that is
likely. Printed parts are two to four times weaker between their layers, so also read the advice about how to lay the part. Tell the user
that it's an estimate. It is no evidence for a gate, and it says nothing about safety for people, impacts, or loads that last for months.

A part that is too large can be split into glued pieces with `print_split_part`, if the user agrees. See the page `outputs`. Split
before you join the part to others with `fasten_parts`. A split part keeps its script and dimensions: change the whole with
`cad_update_part`, and its pieces follow. In `fasten_parts`, name the piece that lies there.

- Walls of at least 2 mm, and 3-4 mm where a screw pulls on them.
- About 0.2 mm clearance per side for a sliding fit. Printed holes come out small.
- Support a loaded shaft with bearings at two points. Don't let the motor's own bearing carry the load.
- Put the centre of mass close to the axis. It costs nothing and can halve the motor torque.
- Leave room for the cable through the whole range of motion, and for a screwdriver.

## Gate G4

Without motors, G4 needs a passing `cad_check_requirements` for every requirement tagged `geometry`, and a passing
`assembly_check_interference`, both of the current design. A `case` project also needs a passing `case_check`. In the proposal, list what Forge didn't check. With motors:

All of this has to be made with the current design, because any later change makes it invalid:

- Passing `mjsim_run_scenario` runs that together move every actuated joint through its whole range.
- In those runs, a passing measurement of every requirement tagged `motion`, as the requirement stands now.
- A passing `assembly_check_interference`.
- A passing `fasten_check`, if parts are joined with `fasten_parts`.
- A passing `cad_check_requirements` for every requirement tagged `geometry`, if there are any.

Cite only current runs: one outdated motion run in the proposal is enough for a refusal. A `warn` verdict doesn't count
as passing. It usually means too little torque margin, and the fix is a stronger motor or more gearing, never a lower
`safety_factor`.

In the proposal, give for each joint the peak torque needed, the torque available and the margin, and the largest
tracking error. Say that it's a rigid-body simulation: it doesn't show bending, breaking or wear. List the assumed
friction and efficiency.
