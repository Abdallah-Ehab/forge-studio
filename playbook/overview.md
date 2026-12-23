# Forge process

Forge takes a hardware idea to a build pack in stages. This page is the map; each stage has its own page.

| Stage | Produces | Ends at |
|---|---|---|
| Intake, requirements, concept | Measurable requirements, 2-3 concepts | G1 |
| Electronics design and simulation | A circuit that passes its simulated checks | G2 |
| Actuation selection | A motor and mechanism choice with calculations | G3 |
| Mechanical design and simulation | An assembly that passes its simulated checks | G4 |
| Outputs | Bill of materials, CAD, schematic, guide | - |

Smaller projects skip two gates. You propose this at G1 with `kind`, and the user approves it with the concept:

- `circuit`, only electronics: G1, G2, outputs.
- `case`, a circuit in a printed case without motors: G1, G2, G4, outputs.
- `mechanical`, only 3D parts without motors: G1, G4, outputs.

## Rules for every stage

- **Read the status first.** It gives the current stage, the pending gate and any feedback from the user.
- **Calculate, then simulate.** A hand calculation predicts the result; the simulation checks it. If they
  disagree, find out why before going on.
- **Give every physical value a unit.**
- **Use library parts.** If a part isn't in the library, say that it's unverified. Don't invent datasheet values.
- **State assumptions** next to the result that depends on them.
- **Only a person approves a gate**, in the Forge UI. Don't approve on their behalf by any other route, such as
  calling the REST API.
- **A rejection comes with feedback.** Address it, then submit a new proposal that says what changed.
- **Report failures plainly.** Say what failed, by how much, and what you'll change.

## Asking the user

Ask instead of assuming when the answer changes the design and only the user knows it or should decide it, such as
which printer they have. Don't ask what you can work out or read in the project.

- For a choice, use `question_ask`: one question, 2 to 6 options with honest pros and cons, and your recommendation with
  the reason if you have one. The user sees a card in the Forge UI and can also answer in their own words.
- Wait with `question_wait` in the same way as with `decision_wait` below, or go on with work that doesn't depend on it.
- Look in `question_list` first, so that you don't ask twice. If they answer in the chat, use `question_withdraw`.
- An answer never approves a gate.

## Messages from the user

The user can write to you in Forge, and point at a place on a 3D part. If you aren't the built-in agent, these messages
don't reach you by themselves.

- `project_get_status` gives the number of the latest message. If it is higher than the last one you read, call
  `message_list` with the last one you read as `after`. Look at the start of your work, after each stage, and when the user tells you to read their messages.
- If the user wants to work by pointing, wait for the next message with a `timeout`, do what it asks, then wait again.
- A message never approves a gate.

## After requesting approval

1. Tell the user what is waiting for them in the Forge UI, and that you'll go on by yourself once they decide.
2. Call `decision_wait`. It returns when the user decides, or after 50 seconds with `waiting` true. While it's true,
   call it again, without writing a message each time. If you know that your client allows longer tool calls, pass a
   `timeout` of up to 5 minutes, so that you need fewer of them.
3. When the decision arrives, carry on without being asked: start the next stage after an approval, or revise after a
   rejection.
4. If there is no decision after about 30 minutes in total, or you can't keep waiting, stop. Tell the user to decide
   in the Forge UI and then say "continue" here. When they do, read the decision with `decision_get_latest`.
