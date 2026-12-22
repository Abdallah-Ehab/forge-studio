# Forge process

Forge takes a hardware idea to a build pack in stages. This page is the map; each stage has its own page.

| Stage | Produces | Ends at |
|---|---|---|
| Intake, requirements, concept | Measurable requirements, 2-3 concepts | G1 |
| Electronics design and simulation | A circuit that passes its simulated checks | G2 |
| Actuation selection | A motor and mechanism choice with calculations | G3 |
| Mechanical design and simulation | An assembly that passes its simulated checks | G4 |
| Outputs | Bill of materials, CAD, schematic, guide | - |

## Rules for every stage

- **Read the status first.** It gives the current stage, the pending gate and any feedback from the user.
- **Calculate, then simulate.** A hand calculation predicts the result; the simulation checks it. If they
  disagree, find out why before going on.
- **Give every physical value a unit.**
- **Use library parts.** If a part isn't in the library, say that it's unverified. Don't invent datasheet values.
- **State assumptions** next to the result that depends on them.
- **Only a person approves a gate**, in the Forge UI. After requesting approval, tell the user what is waiting
  for them and stop. Don't approve on their behalf by any other route, such as calling the REST API.
- **A rejection comes with feedback.** Address it, then submit a new proposal that says what changed.
- **Report failures plainly.** Say what failed, by how much, and what you'll change.
