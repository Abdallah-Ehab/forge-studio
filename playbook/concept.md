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
- Tag a requirement `electrical` if a circuit simulation has to prove it, such as a supply voltage or a motor
  current. At G2, every one of these needs a passing check, so don't tag things a simulation can't show.
- Mark real safety limits as `must`.

## Concepts

Offer 2-3 concepts that differ in a way the user cares about, such as direct drive or belt, or servo or stepper.
Versions of one idea with different sizes aren't separate concepts.

- Do rough calculations first with `calc_load_torque` and `calc_power_budget`. They show whether a concept can work.
- For each option give the main dimensions, a rough cost and an honest list of cons.
- Score the options on the same axes, so they can be compared.
- Recommend one and say why, in terms of this user's requirements.

## Gate G1

Needs at least 2 options and a recommended one. Create it with `proposal_create`, including your assumptions and
the ids of the calculation runs, then submit it with `workflow_request_approval`.

If it's rejected, read the feedback with `decision_get_latest`. If the feedback changes a requirement, update the
requirements first.
