# Requirements and concept (gate G1)

Turn the user's idea into measurable requirements, then offer 2-3 concepts to choose from.

## Ask

Ask only what changes the design, all in one message, with a suggested default for each question so the user can
just agree. Usually that means:

- What moves, how far, how fast, and how precisely?
- How heavy is the load, and how big? Which way does gravity act on it?
- What power is available: USB, a battery, a mains adapter? What voltage?
- What controls it: buttons, Wi-Fi, a computer?
- Limits on size, noise, cost, tools and printer size?
- Where is it used: indoors, outdoors, near people?

If the user has already said something, don't ask again. If they don't know, choose a value and record it as an
assumption.

## Requirements

Save them with `requirements_set`, which replaces the whole list, so send every requirement each time.

- One measurable thing per requirement: a metric, a target with a unit, and a comparator (`ge`, `le`, `eq`).
  "Fast" isn't a requirement. "Pan speed ≥ 60 deg/s" is.
- `source` is `user` for what the user said and `ai` for what you added.
- Tag every requirement `electrical` that a circuit simulation has to prove, such as a supply voltage or a motor
  current. G2 checks only the tagged ones, so a missing tag silently skips the check. Every tagged one needs a passing
  check, `should` and `could` included, so don't tag things a simulation can't show.
- In the same way, tag every requirement `motion` that a mechanical simulation has to prove: speed, range of travel,
  position, settling time, torque margin or payload. G4 checks only the tagged ones. Size and cost can't be simulated,
  so leave them untagged.
- Write a range in a form that can be measured. For ±45 deg, use either a travel of at least 90 deg, or two
  requirements: highest position `ge` 45 deg and lowest position `le` -45 deg.
- For `electrical` requirements, write the metric as a simulation channel if you can: `min V(5V)` is the lowest voltage on net 5V, and
  `peak I(PS1)` the largest current of supply PS1. Runs then measure it without being told, as long as the circuit uses
  the same names. A supply's current reads negative, so use `peak`, not `max`.
- Requirements lock when G1 is approved. Settle metrics, targets and tags before that.
- Mark real safety limits as `must`.

## Concepts

Offer 2-3 concepts that differ in a way the user cares about, such as direct drive or belt, or servo or stepper.
Versions of one idea with different sizes aren't separate concepts.

- Do rough calculations first with `calc_load_torque` and `calc_power_budget`. They show whether a concept can work.
- For each option give the main dimensions, a rough cost and an honest list of cons.
- Score the options on the same axes, so they can be compared.
- Recommend one and say why, in terms of this user's requirements.

## Kind of project

Set `kind` in the G1 proposal, and say in the summary what the project will and won't include:

- `circuit`: only electronics, such as a sensor board, a lamp or a power supply. No mechanism, 3D parts or motion simulation. Choose
  it when the user asks for a circuit, and don't add a case or a mechanism that they didn't ask for. It can't have requirements
  tagged `motion`.
- `case`: a circuit in a printed case, without motors. Forge checks that the boards fit and can be reached. Ask early which boards
  the user has, and for their dimensions if no drawing gives them. If they have
  no board yet, Forge can make one from the circuit.
- `mechanical`: only 3D parts, such as a watch, a bracket or a hand-cranked gearbox. No electronics, motors or motion simulation.
  Instead, Forge measures the 3D model. Tag every requirement about a size, hole, gap or mass `geometry`, and give it a target in
  units of length or mass; at least one is needed. Joints that are moved by hand are allowed.
- `full` (the default): a circuit, a motor and moving 3D parts.

Tell the user which requirements Forge can't check, such as water resistance, strength, heat or the rate of a watch, and what test or
supplier data would prove them. Don't change or drop a requirement to make it checkable. The approval card lists them as well.

Forge can't yet check motors without a circuit. If that is what the user wants, tell them so before you start. Adding something to a smaller project later means that the user reopens G1.

## Gate G1

Needs at least 2 options and a recommended one. Create it with `proposal_create`, including your assumptions and
the ids of the calculation runs, then submit it with `workflow_request_approval`.

If it's rejected, the decision carries the user's feedback. If the feedback changes a requirement, update the
requirements first.
