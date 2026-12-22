# Outputs

Produce what the user needs to build the approved design. There is no gate after this stage, and the design itself is
closed: if you find a design error now, tell the user which gate has to be reopened.

1. `outputs_generate_bom` for the bill of materials. Point out every `unverified` part and every missing price.
2. `cad_export` for the printable and machinable parts, and `kicad_export` for the schematic.
3. `outputs_generate_guide` for the assembly guide.
4. `outputs_bundle` to pack everything together.

Finish with a short message to the user:

- What's in the bundle.
- What was verified and how, for example "SPICE transient, 0-2 s" or "rigid-body simulation, friction assumed 0.3".
- What was not verified: strength, heat, electrical noise, firmware.
- What to test first when they build it, with the motor unloaded and the supply current limited.
