# Outputs

Produce what the user needs to build the approved design. There is no gate after this stage, and the design itself is
closed: if you find a design error now, tell the user which gate has to be reopened.

1. Call `outputs_export`. It packs everything into one ZIP: STL files for 3D printing, STEP files, the KiCad project,
   the code and a parts list. Pass on what its `notes` say was left out.
2. Read the parts list's facts with `circuit_get` and `assembly_get`. Point out every `unverified` part.
3. Write the assembly steps in your message, in the order that a person would build: printed parts, bearings and motors,
   wiring, first test.

The user doesn't need you for the files: the app's **Download files** button makes the same ZIP at any time. Tell them so.

Finish with a short message to the user:

- What's in the ZIP.
- What was verified and how, for example "SPICE transient, 0-2 s" or "rigid-body simulation, friction assumed 0.3".
- What was not verified: every requirement without a passing check, and strength, heat, electrical noise, firmware.
- What to test first when they build it, with the motor unloaded and the supply current limited.
