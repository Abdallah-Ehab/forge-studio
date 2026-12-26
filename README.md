# Forge

Forge is a design studio where an AI agent designs hardware and you watch and decide. The agent works out the
requirements, draws and simulates the circuit, picks the motors, builds the 3D parts and simulates the motion. At up to
four approval gates it has to stop and show its evidence, and only you can let it continue, in the browser.

It works with the AI you choose: a coding agent you already use, a model provider with your own API key, or a model that
runs on your own computer.

## 1. Install

Forge runs on Linux. It has been tested on Arch only; reports from other distributions are welcome.

| Program | Used for |
|---|---|
| [uv](https://docs.astral.sh/uv/) | Python 3.12 and the Python packages |
| Node.js and [pnpm](https://pnpm.io/) | building the web page |
| ngspice, with its shared library | circuit simulation |
| bubblewrap | running the agent's scripts and code safely |
| [arduino-cli](https://arduino.github.io/arduino-cli) (optional) | checking, running and uploading Arduino code |
| KiCad (optional) | checking schematics and circuit boards, and making the files for a board maker |

On Arch Linux:

```bash
sudo pacman -S uv nodejs pnpm ngspice bubblewrap kicad
```

On other distributions, install the same programs with your package manager or from their websites. Some package the
ngspice library separately, for example as `libngspice0` on Debian and Ubuntu.

To check and run Arduino code, also run `arduino-cli core install arduino:avr` once. It takes about 330 MB on your disk.

Then download Forge and build it:

```bash
git clone https://github.com/Abdallah-Ehab/forge-studio.git
cd forge-studio
uv sync --all-packages
(cd apps/web && pnpm install && pnpm build)
uv run forge doctor      # says what is missing
```

## 2. Start

In the `forge-studio` folder:

```bash
uv run forge serve
```

Open <http://127.0.0.1:8765>. Stop Forge with `Ctrl+C`. The first start can take about 15 seconds.

If another program uses port 8765, choose a different one, such as `uv run forge serve --port 8770`, and use that number
in the addresses below.

You don't need an AI to begin. If you have never built anything, start with **Learn by building**: nine short lessons, from the first LED to a
program that plays a melody and a box with a lid to print. You build, and Forge measures it after every change and says what is still missing. The start page has ready-made circuits: a first light, a lamp with a knob, a traffic light with code, motors,
a weather station with a display, and nine machines that move in 3D: a drone that you fly with two sticks, a sliding gate, a camera head with a joystick, a garage with a barrier, a robot arm that remembers, one that carries a block, a robot car that drives around boxes, one that follows a line and one that you steer with a joystick. Seven more are only to print: a box with a hinge, gears with a crank, a drawer, a vase, a jar with a screw lid, a phone stand and a wall hook. Each one opens as your own draft with a list of things to try.

## 3. Connect an agent

You need one of these. Leave Forge running while you use it.

### A coding agent that supports MCP

Forge is an MCP server, so any MCP client can use it. Run the command for yours once, in another terminal:

| Client | Command |
|---|---|
| Claude Code | `claude mcp add --scope user --transport http forge http://127.0.0.1:8765/mcp` |
| Gemini CLI | `gemini mcp add --scope user --transport http forge http://127.0.0.1:8765/mcp` |
| Codex CLI | add the lines below to `~/.codex/config.toml` |

```toml
[mcp_servers.forge]
url = "http://127.0.0.1:8765/mcp"
tool_timeout_sec = 600
```

For another client, give it the address `http://127.0.0.1:8765/mcp` (streamable HTTP). If it can only start programs itself,
use the command `uv --directory /path/to/forge-studio run --no-sync forge mcp`.

Then describe what you want to build:

> Read the overview page with Forge's playbook_read tool, then design a pan-tilt mount for a 300 g camera, 60 deg/s, 12 V,
> with an ESP32.

Your project appears in the browser, and you see each step as it happens. When the agent asks for approval, read the card on
the left and click **Approve** or **Request changes**. If the agent has stopped waiting, tell it to continue.

### The built-in agent

With this, you chat in the browser itself. A provider charges you for its use; a local model is free.

1. Create `~/.config/forge/models.yaml` and name a model that your provider offers:

   ```yaml
   default: main
   models:
     main: {provider: openai, model: your-model-name}
   ```

   The provider can be `anthropic`, `openai`, `gemini` or `openai_compatible`. The last one is for local models and other
   services, and also needs their address:

   ```yaml
   default: local
   models:
     local: {provider: openai_compatible, model: your-model-name, base_url: "http://localhost:11434/v1"}
   ```

2. Store the key in your system's keyring. The command asks for it, so it doesn't end up in a file or your shell history:

   ```bash
   uv run keyring set forge OPENAI_API_KEY     # or ANTHROPIC_API_KEY, GEMINI_API_KEY
   ```

   An environment variable with the same name works too. Never put a key in the project folder.

3. Restart `forge serve`, open a project and write a message.

The built-in agent has been tested with scripted answers, but not yet with real models. The model must support tool calls,
and stronger models make better designs.

## Smaller projects

**Only a circuit.** A project doesn't need moving parts. Ask for "only a circuit", and the agent proposes that with the concept. The card says so before
you approve it. The project then has two approvals instead of four, and no 3D tabs.

**A circuit in a case.** Forge builds a printed box with a lid around your boards, and checks that everything fits, that you can reach
every connector, switch and knob, and that the lid closes. The lid is held by screws, or by hooks that
snap into slots in the walls. It needs the real dimensions of your boards, so the agent may ask you to measure them. If Forge made the
circuit board, it knows where its holes and connectors are, but you still have to measure how high the parts are. Heat and strength
aren't checked.

**Only 3D parts**, such as a watch, a bracket or something you turn by hand. There is no circuit and no motor, so Forge measures the 3D
model instead: sizes, holes, gaps and mass, and whether parts overlap when you move them. The card lists the requirements that
Forge can't check, such as water resistance or strength.

**Joining parts.** You choose how: screws, screws with inserts or nuts, rivets, glue, or snap-fits. For a snap-fit, Forge makes the hooks
and slots, and refuses hooks that would bend too far for your material. It can't tell you how much force they hold, and hooks that are
printed standing up break easily, so print one as a test first.

To change the kind of project later, reopen **Concept** at the top.

## What you see

| Tab | Shows |
|---|---|
| Requirements | what the design has to achieve, and what has been proven |
| Circuit | the circuit, to change and to try: add parts and ground, drag from pin to pin to connect them, cut wires, press switches, turn knobs, and see at once what happens. Your changes are a draft until you choose **Use as the design**. **Recordings** replays simulations that were kept, by you or by the agent. **Breadboard** shows how to build it without soldering, hole by hole. **Board** makes a circuit board from it |
| Code | the program of each microcontroller, to read and change, with a list of its connected pins. It saves by itself. For the Arduino Uno and Nano, **Check code** finds mistakes and **Run code** runs it together with your circuit, and **Upload** puts it on a real board on a USB cable and shows what the board prints, with a graph of its numbers, if you installed `arduino-cli`. Other boards only have the editor |
| Mechanism | the motor and drive options compared |
| 3D model | the parts and the assembly, with overlaps in red. Click a part to see and change its dimensions, or point at a place and ask for a change. **Share** saves the model as one web page that anybody can open, turn around and move, without Forge or the internet |
| Print | the parts to 3D print, checked against your printer and material |
| Build guide | what to buy and print, every assembly step with a picture, and every wire |
| Motion sim | the recorded movement, the torque needed and available, and two runs side by side. **Live** runs the whole machine: code, circuit and moving parts |

To see signals move in the Circuit tab, there are three ways:

- **Press a switch.** Forge simulates a short run around that moment and plays it slowly. The bar under the circuit pauses it, plays
  it again or changes the speed, and **Length of each run** sets how much time it covers.
- **Run** switches the power on, so you see voltages rise, capacitors charge and motors start.
- **Live** keeps time going while you press switches and move sliders, for up to a minute. With PWM it goes in slow motion.
- **What if** tries a part or a slider with many values at once and draws what changes. It also tries the worst cases with real parts,
  which are never exact, and says which part matters most.

**How long will BT1 last?** appears beside a circuit with a battery. Forge takes the current that the battery gives now, or in a recording,
adds what an Arduino itself draws, and looks up how much the battery can give at that current. Add a sleeping phase to see what sleeping
saves. The answer is a range or an "up to", says what it assumes, and names what uses the most.

**Ask the AI to assess** gets you an opinion on your draft: what is good, wrong or dangerous, and what to change. The built-in agent
answers in the chat. For an agent in another program, Forge gives you a text to paste there. Your draft stays as it is.

**Save as recording** keeps the last run. It is marked as yours and never counts as proof for an approval, because it is a run of
your draft.

In the 3D model, you can change a part's dimensions yourself. Forge makes the part again and tells you if the sizes can't work. Parts
that you buy can't be changed. The agent can also offer two or three versions of a part, such as light or stiff: look at each in 3D
and pick one. That changes the part, but approves nothing.

For any other change, press **Point and ask**, click the place you mean, such as a wall or a hole, and write what should change. Forge
measures what is there and sends it with your message. The built-in agent answers by itself. Tell an agent in another program: "Read
my messages in Forge."

You can also build 3D parts yourself, without any agent. In an empty project, open the 3D model tab and choose **Start by hand**. Then **Add a
part…** offers ready-made shapes: boxes, balls, plates, brackets, trays, wheels, knobs, handles, hooks, name plates, gears, shafts, bearings, screws and motors. Move a part with the arrow keys, turn
it, or click a flat face with **Point and ask** and drill a hole there, or put in a screw: Forge finds the part underneath and a length that fits. Or write a name there, engraved or raised. **Measure** tells how far two places are apart. **Put it on…** places a part on top of another one or beside it. **Hollow** leaves only the walls of a part, and **Mirror…** makes a left one for a right one. **Undo** takes back your last changes. Parts made by hand can be tested, printed and joined like all others.

**A file of your own**, also under **Add a part…**, makes a part from a STEP model, such as makers offer for their motors, or from an SVG
drawing: a badge, a stamp or a cookie cutter. Its size can be changed afterwards. Or choose **Draw a shape**: click points on squared paper, and the outline
becomes a plate, or is spun around like on a potter's wheel into a bowl, a vase or a knob.

**Repeat** places a part again in a row, a grid or a circle, such as four legs or eight spokes, and Combine
can then cut out or join all of them at once.

**Combine** in the panel of a part makes one part out of two: cut one out of the other, join them, or keep only what they share. So a box and a
cylinder become a pen holder, and a motor gets a pocket that fits. The sizes of both shapes can still be changed, and **Take it apart** undoes it. **Edges** rounds or bevels the edges of a part.

**Movement** lets a part turn or slide on another one, such as a lid on its hinge. Choose where the axis goes and how far it may move, try it
with a slider, and let Forge check whether it bumps into anything on the way.
For a gear, **Add a gear that meshes** makes a second one with the teeth that you want, in the right place, and both turn together.

**Test strength** shows whether a part is strong enough. Click where it's held, click where something pushes on it, and type how hard.
Forge bends the part, colours it by how much of its strength is used, marks the weakest place, and says how many times that load it holds.
Choose **It falls onto the part** to see what happens when something is dropped on it.
It knows that prints are weaker between their layers, and tells you if another print position would be stronger. It's an estimate: it
doesn't check heat or loads that last for months, and a fall is only a rough guess, so never rely on it where somebody could get hurt.

On the start page, the **⋯** menu of a project makes a copy to try something else, or saves the project as one `.forge` file, for a backup
or another computer. **Open a project file…** opens it there. Both hold the whole design and your own parts that it uses, but no approvals, chat
or recordings: you approve the design again. Forge checks a file before it opens it, and runs nothing in it.

A part that Forge doesn't know can be added with **Add your own part…** in the Circuit tab: either like a part that it knows with other
numbers, such as a blue LED, or as a module with its pins and what it draws. Own parts are kept in your settings, for all your projects.

**Live with code** in the Circuit tab runs your Arduino program and the circuit side by side, for as long as you like. Press buttons, turn
knobs, change what a sensor measures, watch displays, and send text to the program while it runs. Fast signals such as `analogWrite` with a
motor go slower than real time, and Forge shows how much. It needs `arduino-cli`, and works for the Arduino Uno and Nano.

**Live** in the Motion sim tab goes one step further and runs the whole machine. The Arduino program switches the motor driver, the current
in the motor turns the shaft, and the 3D model moves. A part that arrives at the end presses its end switch, and the program reacts. You
press the buttons, and watch positions, currents and Serial beside the model. Under **Pressed by the machine** you say which joint
presses which switch, turns which knob or moves which angle sensor. Without code, or without `arduino-cli`, set the controller's pins by hand.

While something runs live, here or in the Circuit tab, the keyboard operates it too. A joystick or two knobs get the arrow keys, buttons
get 1, 2, 3, and so on. The keys are written beside the names; click one to choose another.

A machine with wheels drives over a floor. **Put it on a floor** guesses which joints are its wheels, and **Edit the floor** shows the floor
from above: draw a track or walls with clicks, place boxes, and drag the machine to its start. **Keep the boxes here** saves boxes that you
dragged while it ran.

What moves is calculated, never drawn from a script: gearmotors, hobby servos and steppers follow from their current, their library data
and the weight of your parts. If Forge can't simulate a motor, it says which one and why, and that joint stands still. Parts don't bump
into each other; only the limits of a joint stop it. Forge shows how fast it runs. Fast signals such as `analogWrite` with a motor
often reach only 10 to 20 % of real time.

New parts and wires draw themselves while the agent works, and a 3D model that is new to you comes together once. A click
skips it. The menu at the top sets how much moves on the screen: full, few or no effects.

Drag the borders between panes to resize them. In a graph, **Signals** chooses what it shows, and dragging or the mouse
wheel zooms.

**Replay session** steps through everything that happened.

## Build it on a breadboard

A breadboard holds parts and wires without soldering. Open the **Circuit** tab, choose **Breadboard** and press **Plan the breadboard**.
Forge draws where each part goes and lists every leg and every wire with its hole, such as `e12`, in the order of building and with
the power last. It draws the colour rings of your resistors too.

- Point at a step to see its holes, or click a hole to see what it is connected with. **One step at a time** adds one thing after the other.
- Tick off what you've done, or download the plan as a page to print. The **Build guide** shows it too, if the circuit is in the design.
- Most parts of a starter kit push in, also sensors, buzzers and a 7-segment display. Motors, supplies, an Arduino Uno, LCDs and
  chips without long legs stay beside the breadboard. Forge says why, and which wires go to them.

Forge compares each plan with your circuit, by the metal strips of a real breadboard, before it shows it. It can't see what you build, so
compare the wires once more before you switch on. A breadboard takes about 1 A. Forge warns you about more than that and about more than
30 V, and makes no plan for more than 60 V or mains voltage.

## Make a circuit board

Open the **Circuit** tab and choose **Board**. Forge puts every part of your circuit on a board: connectors at the edge, small parts next to
the chip they belong to. Motors, supplies and other parts outside the board get a terminal for their wires.

1. Drag the parts where you want them, or use the arrow keys, and set the size. Yellow lines show what still has to be connected.
2. **Route** draws the copper tracks on both sides. Tracks that carry more current get wider. Forge says which connections it couldn't make;
   a larger board often helps.
3. **Check** follows the finished copper and compares it with your circuit. If KiCad is installed, it also runs KiCad's design rules check.
4. **Download** gives you a ZIP to upload to a board maker (this needs KiCad), or drawings to print at real size if you etch the board
   yourself. You can also open the board in KiCad: it is in the KiCad project of **Download files**.

If you change the circuit later, the board tells you and takes over what is new.

Every footprint comes with a link to the drawing it was taken from. Generic parts, such as capacitors, have typical sizes, so compare them
with the parts you have. Forge doesn't check noise, heat or radio interference. Let somebody who knows circuit boards look at your board
before you order it. Forge makes no boards for more than 60 V, and never for mains voltage.

## Print the parts

Open the **Print** tab when the project has 3D parts. First choose your printer and material: Forge never assumes them. If yours isn't
in the list, add it with its size. Your own printers and materials are kept for all your projects.

Forge then checks every printed part: does it fit the bed, is a wall too thin, what needs support, and is the surface closed. It also
suggests which side to lay on the bed, and why. These are estimates from the shape, so still look at the preview in your slicer. If Forge
guessed wrong what is printed and what is bought, correct it there. Tick the parts you want and download them as STL files.

If a part is too large for your printer, **Split it into pieces** shows where Forge would cut it. The pieces are glued,
and pins line them up. If you change the part later, its pieces change too. You can also put it back together.

**Arrange the ticked parts** turns them the suggested way and places them next to each other on your printer's bed, as often as you need
each. You get one 3MF file for each print, to open in your slicer.

The numbers of the presets come with links to their sources, or are marked "unverified".

When the agent needs to know something only you can decide, a card with its question appears on the left. Choose an option or answer in
your own words. An answer never approves a stage.

## Build it

The **Build guide** tab shows how to make the real thing: what to buy, what to print and how to lay it, the assembly step by step with a
picture for each step, every wire with its two ends (or hole by hole on a breadboard, if you planned one), which code goes on which board, and what to check before you switch it on. Tick off
what you've done. The same guide comes as one page to print. At the end it says what Forge checked and what you still have to test.

## Get your files

Click **Download files** at the top. Forge makes these itself, so it doesn't matter which AI you use:

| Choice | You get |
|---|---|
| 3D printing | one STL file for each printed part, in millimetres |
| CAD | STEP files of every part, and the whole assembly as GLB |
| Circuit | a KiCad project with the schematic, and the board if you made one |
| Circuit board | Gerber and drill files for a board maker, and drawings to print |
| Code | an Arduino sketch for each microcontroller |
| Parts list | a spreadsheet of what to buy and what to make |
| Build guide | the guide as one page to print, and your breadboard plan |

Everything is also in the project's folder, in `~/ForgeProjects`. To use another place, set `FORGE_PROJECTS_DIR` before you
start Forge. To back up a project, copy its folder.

## If something goes wrong

| Problem | What to do |
|---|---|
| "The web UI isn't built" | `cd apps/web && pnpm install && pnpm build`, then restart Forge |
| The port is already in use | start with another `--port`, and use the same number everywhere |
| A program is missing | `uv run forge doctor` names it |
| "installed but can't create a sandbox" | your system forbids user namespaces, which bubblewrap needs; allow them for `bwrap` |
| "No built-in agent is running" | connect an MCP client, or set up a model as above |
| Your agent doesn't see Forge | check that `forge serve` is running and that the port is the same |

## Good to know

- **Simulations are simplified.** Each run lists what it assumes and what it didn't check. Read that list, and check a
  design yourself before you build it or connect it to power.
- **Parts marked "unverified"** have data that nobody has confirmed against a datasheet.
- **Print checks are estimates.** They look only at the shape of a part, not at strength, warping or your slicer's settings. A part that
  is too large for your printer is reported, and you can split it in the 3D model tab.
- **Air, friction and heat** are estimates. The air slows every moving part as if it were a box, joints without a friction of their own
  count as dry plastic, and motors warm up in a room of 25 °C.
- **A machine can push, hold and lift loose things**: blocks, balls and cans that you put beside it. They are hard and never dent. The parts
  of the machine itself still pass through each other there, and it doesn't work yet for a machine that drives.
- **Drones can fly in the simulator.** "Will it fly?" compares the weight with what the maker measured for the propellers and the motors. So far the
  library has one motor, one propeller, one speed controller and one battery for that. The motion sensor has no noise there, and the air near the floor
  and gusts aren't calculated. A real drone needs its numbers tuned again: first without propellers, then tied down and outside.
- **Joints between parts** get matching holes and the right length of screw, but Forge doesn't check how strong they are.
- **Code runs only for the Arduino Uno and Nano**, up to 20 seconds at a time. You can send text to Serial, and about twenty kinds of
  modules answer the code: displays with dots, digits or letters, colour LEDs, buzzers, a keypad, a remote control, and sensors for distance,
  temperature, humidity, light, motion and more. They are imitated by their datasheets, without noise and without contacts that bounce.
  Forge never downloads Arduino libraries. If your code needs one, Forge tells you the command that installs it, and its playbook has code
  for each module that needs none.
- **Not every kind of project works yet.** See [Smaller projects](#smaller-projects).
- **Forge only listens on your own computer.** The gates stop an agent's mistakes and shortcuts. An agent that can also run
  shell commands on your computer could go around them, so review the commands it asks to run.

## For developers

```bash
uv run pytest packages/core                  # one package; the full suite takes several minutes
uv run ruff check . && uv run pyright
cd apps/web && pnpm test && pnpm exec playwright test
```

Every ability is one tool in `packages/tools`, and the browser, MCP clients and the built-in agent all use the same ones.
`packages/core` holds the data models, the event log and the gates. The files in `playbook/` are the instructions that
agents read while they work.
