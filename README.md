# Smart HVAC Registers

A three-room model house where every room controls its own airflow. Each room measures its temperature, counts the people inside, and opens or closes a motorized register to match. Everything can be checked and controlled from a phone through Discord.

Built for ECE 3332 (Microcontroller Project Lab) at Texas Tech University, Fall 2026. **Scored 100/100 at ECE Demo Day.**

[![Finished prototype, click to watch the demo](images/prototype.jpg)](https://youtu.be/XxirgVl-T6I)

**[Try the interactive 3D simulation](https://glitchedabdul.github.io/smart-hvac-registers/)** | **[Watch the demo video](https://youtu.be/XxirgVl-T6I)**

## Why

Most homes run every room on one thermostat, so empty rooms and rooms that are already comfortable still get the same airflow. This project shows room-by-room control at model scale.

## How it works

![System block diagram](images/system-diagram.png)

- **Room nodes (Raspberry Pi Pico 2, one per room):** each reads a DS18B20 temperature sensor, counts people with two PIR sensors, and turns a butterfly register with an SG90 servo. The control loop runs on the Pico itself.
- **Central controller (Raspberry Pi 4):** checks every room over USB serial every 5 seconds and runs the Discord bot. It does not make the control decisions, so rooms keep regulating if it goes offline.
- **Air supply:** a fan blowing through an ice-pack enclosure provides cooling, and a hair dryer provides heating. Both feed one shared, 3D printed duct.

| Register opening and closing | Inside the rooms |
|---|---|
| ![Register demo](images/register-demo.gif) | ![Rooms from above](images/rooms-inside.jpg) |

## Interactive simulation

[![Interactive 3D simulation](images/simulation.png)](https://glitchedabdul.github.io/smart-hvac-registers/)

The [simulation](https://glitchedabdul.github.io/smart-hvac-registers/) runs in the browser and shows the airflow, which is hard to see in the real prototype. You can switch between heating and cooling, add people, change targets, or unplug the Pi 4 and watch the rooms keep working. It uses the same register rules as the firmware. Temperatures and airflow are illustrative, not measured data.

## Control logic

1. **Temperature error sets the base angle:** 15° of register opening per °C away from the target, up to 90°. Within ±0.5 °C the register holds still.
2. **Occupancy scales it:** an empty room gets 30% of the base angle. Each person inside raises the response, up to 150%.
3. **Air mode decides the direction:** the firmware watches whether the room warms or cools while the register is open, so it knows if the duct carries hot or cold air. If that air would push the room away from its target, the register closes.

Example: a room 3 °C too warm, with cooling air in the duct, opens about 13° when empty and about 49° with three people inside.

People are counted by the order in which the two PIR sensors trigger. Outside then inside is an entry, and inside then outside is an exit. If the second sensor does not trigger within 5 seconds, the event is ignored.

## Power design

![Power architecture](images/power-diagram.png)

The room electronics and the Pi 4 run on separate 12 V battery packs, each with its own 5 V buck converter. A normal USB cable would also feed the Pi 4's 5 V into each Pico and tie the two supplies together, so every link uses a data-only USB adapter that passes data and ground but blocks 5 V.

The full system ran on battery for about 3 hours, through testing and the final demo, with no resets or brownouts.

| Power platform | Room board |
|---|---|
| ![Power platform](images/power-platform.jpg) | ![Pico 2 room board](images/room-board.jpg) |

## Mechanical design

- 10 in x 10 in house with styrene walls on a four-piece interlocking floor
- U-shaped duct with a 40 mm x 40 mm interior, curved bends, and slide gates that close off the unused air source
- More than 50 printed parts, made on a Bambu Lab P1S in PLA and in PETG for parts exposed to heated air
- Fits were tuned with small test prints. For example, a 1.15 mm slot gave a firm press fit on the 1.02 mm wall sheet.

| Air path from above | Cooling enclosure open |
|---|---|
| ![Air path](images/air-path-top-view.jpg) | ![Cooling side](images/cooling-side-open.jpg) |

| Registers, servos, and room boards | Duct assembly | Printed floor and furniture |
|---|---|---|
| ![Registers and boards](images/registers-and-boards.jpg) | ![Duct assembly](images/duct-assembly.jpg) | ![Floor and furniture](images/floor-and-furniture.jpg) |

STL files and print notes are in [`cad`](cad). Dimensioned renders of the printed parts are in [`images/parts`](images/parts).

## Wiring (each room)

| Part | Pico 2 connection | Power |
|---|---|---|
| DS18B20 data | GP22, with a 4.7 kΩ pull-up to 3.3 V | 3.3 V from the Pico |
| PIR 1 (outside) | GP20 | 5 V rail |
| PIR 2 (inside) | GP21 | 5 V rail |
| SG90 signal | GP0 | 5 V rail |

## Running it

**Room nodes**

1. Install MicroPython on each Pico 2.
2. In `firmware/main.py`, set `NODE_ID` to `room1`, `room2`, or `room3`.
3. Copy it to the Pico as `main.py`.

**Raspberry Pi 4**

```bash
cd controller
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # then add your Discord bot token
python3 discord_bot.py
```

Check that the serial ports in `ROOM_MAP` (`hvac_controller.py`) match your Picos. To test without Discord, run `python3 hvac_controller.py`.

**Discord commands**

| Command | What it does |
|---|---|
| `/status` | Shows every room |
| `/temperature`, `/occupancy` | Shows one room |
| `/set_target` | Sets a target in °F and returns the room to automatic |
| `/set_register` | Opens a register 0 to 100% and switches the room to manual |
| `/mode` | Switches a room between automatic and manual |
| `/nodes`, `/reconnect` | Checks or restores a room's connection |

## Limitations and next steps

- All three registers can close at the same time. A full-size system would need a minimum opening or a bypass damper, plus duct pressure sensing.
- Airflow, energy savings, and people-counting accuracy were not measured.
- The temperature sensors were not compared with a calibrated thermometer.

## Repository layout

```text
firmware/      MicroPython code for the room nodes
controller/    Raspberry Pi 4 controller and Discord bot
cad/           STL files and print notes
images/        Photos, diagrams, and renders of the printed parts
docs/          Final project report
index.html     Interactive simulation (hosted with GitHub Pages)
lib/           three.js, used by the simulation (MIT license)
```

## Team

- **Abdullah Bin Sharif:** mechanical design, 3D printing, and assembly of the house and air path; power system and soldering
- **Sean Marchelli:** Pico firmware, control algorithm, Raspberry Pi 4 controller, and Discord bot
- **Saurav Paudel:** register concept and servo linkages, sensor selection, and hardware testing

## Credits

- The butterfly register is adapted from [SG90 Servo Controlled Chamber Vent](https://www.thingiverse.com/thing:5868271) by teamwittholz on Thingiverse, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We modified it to fit this prototype.
- The scale furniture is from [Architecture Furniture 1:20](https://makerworld.com/en/models/2321924-architecture-furniture-1-20) by jonathan.lnd on MakerWorld.

The full write-up is in the [final report](docs/final-report.pdf).
