# Mechanics (gate G4)

Build the parts, assemble them, and prove that every driven joint does its job.

## Order of work

1. **Fix the interfaces first**: motor faces, shafts, bearings, screws, the payload mount. Take the dimensions from
   the parts library with `parts_get`.
2. **Make parts** with `cad_create_part`, using a standard template where one exists. Name every dimension as a
   parameter, so that a later change is `cad_update_part` and not a rewrite.
3. **Look at each part** with `cad_render_views`. Compare the geometric report with what you intended: bounding
   box, volume, hole count and positions. If you can see images, check them too. If you can't, rely on the report.
4. **Assemble** with `assembly_add_part` and `assembly_add_joint`. Set real joint limits.
5. **Check collisions** with `assembly_check_interference`, at the ends of travel as well as in the middle.
6. **Simulate**: `mjsim_build_model`, then `mjsim_run_scenario` with the real payload and the speed from the
   requirements. Read the outcome with `mjsim_get_results`.

## Rules of thumb for 3D-printed parts

Starting points only. State the ones you use as assumptions.

- Walls of at least 2 mm, and 3-4 mm where a screw pulls on them.
- About 0.2 mm clearance per side for a sliding fit. Printed holes come out small.
- Support a loaded shaft with bearings at two points. Don't let the motor's own bearing carry the load.
- Put the centre of mass close to the axis. It costs nothing and can halve the motor torque.
- Leave room for the cable through the whole range of motion, and for a screwdriver.

## Gate G4

Every actuated joint needs a passing mechanical simulation made with the current assembly. Changing a part, joint or
actuator makes older runs invalid.

In the proposal, give for each joint the peak torque needed, the torque available and the margin, and the largest
tracking error. Say that it's a rigid-body simulation: it doesn't show bending, breaking or wear. List the assumed
friction and efficiency.
